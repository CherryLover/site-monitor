# ============================================================================
#  sync.google —— 每周作业：URL Inspection 收录巡检 + PageSpeed
# ============================================================================
from __future__ import annotations

import asyncio
import re
from datetime import date, timedelta

from app.core.clients import Clients
from app.core.report import NOT_INDEXED_OK, url_path
from app.core.sync import report as R
from app.db import DB, now_iso
from app.upstream import UpstreamError

MAX_INSPECT_URLS = 300
MAX_SITEMAPS = 50  # 含各级索引文件；防止索引互相引用读不完
RETRY_DELAYS = (3, 10)  # 第 1、2 次重试前的等待秒数
DEVICES = {"mobile": "手机", "desktop": "桌面"}
BROWSER_UA = "Mozilla/5.0 (compatible; site-monitor/1.0; +https://github.com/CherryLover/site-monitor)"


async def retrying(fn, *args):
    """网络错误 / 429 / 5xx 重试；凭证类 4xx 立即抛出（重试也没用）。"""
    for delay in (*RETRY_DELAYS, None):
        try:
            return await fn(*args)
        except UpstreamError as e:
            transient = e.status is None or e.status == 429 or e.status >= 500
            if not transient or delay is None:
                raise
            await asyncio.sleep(delay)


# ---------------------------------------------------------------- 收录巡检
async def sitemap_urls(clients: Clients, site: dict) -> tuple[list[str], list[str]]:
    """返回 (页面 URL, 读过的 sitemap 文件)。索引文件里的 <loc> 是下一级 sitemap，继续往下读，不当页面。"""
    maps = await clients.gsc().sitemaps(site["gsc_property"])
    files = [m["path"] for m in maps] or [f"https://{site['domain']}/sitemap.xml"]
    urls: list[str] = []
    for f in files:  # 边读边追加：索引 → 子 sitemap
        r = await clients.http.get(f, headers={"User-Agent": BROWSER_UA}, timeout=30, follow_redirects=True)
        locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text) if r.is_success else []
        if "<sitemapindex" in r.text:
            files += [u for u in dict.fromkeys(locs) if u not in files][: MAX_SITEMAPS - len(files)]
        else:
            urls += locs
    return list(dict.fromkeys(urls))[:MAX_INSPECT_URLS], files


async def sync_inspections(db: DB, clients: Clients, site: dict, plan: dict) -> R.Report:
    if not site["gsc_property"]:
        return R.skip("未关联 Search Console 属性，跳过")
    plan["scope"] = f"读取 sitemap 里的全部 URL（最多 {MAX_INSPECT_URLS} 个），逐个调用 URL Inspection。"
    gsc, (urls, files) = clients.gsc(), await sitemap_urls(clients, site)
    # sitemap 文件不是页面：清掉以前误当页面巡检留下的记录
    for f in files:
        db.run("DELETE FROM inspections WHERE site_id = ? AND url = ?", site["id"], f)
    results = [await _inspect_one(db, gsc, site, url) for url in urls]
    failed = [r for r in results if r[3]]
    if urls and len(failed) == len(urls):
        raise UpstreamError("gsc", f"全部 {len(urls)} 个 URL 巡检失败，例如 {failed[0][0]}（{failed[0][3]}）")
    return _inspections_report(plan, results)


async def _inspect_one(db: DB, gsc, site: dict, url: str) -> list:
    """返回表格一行 [路径, 状态, 上次抓取, 错误]；单个 URL 失败不影响其余 URL，旧记录保留。"""
    try:
        r = await retrying(gsc.inspect, site["gsc_property"], url)
    except UpstreamError as e:
        if e.status in (401, 403):
            raise
        return [url_path(url), "失败", "—", e.message]
    db.run(
        "INSERT INTO inspections VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(site_id, url) DO UPDATE SET "
        "coverage = excluded.coverage, last_crawl = excluded.last_crawl, "
        "google_canonical = excluded.google_canonical, checked_at = excluded.checked_at",
        site["id"],
        url,
        r.get("coverageState", "未知"),
        r.get("lastCrawlTime"),
        r.get("googleCanonical"),
        now_iso(),
    )
    return [url_path(url), r.get("coverageState", "未知"), (r.get("lastCrawlTime") or "—")[:10], ""]


def _inspections_report(plan: dict, rows: list[list]) -> R.Report:
    failed = [r for r in rows if r[3]]
    indexed = sum(r[1] in NOT_INDEXED_OK for r in rows)
    missing = len(rows) - indexed - len(failed)
    summary = f"巡检 {len(rows)} 个 URL · {indexed} 已收录 · {missing} 未收录 · {len(failed)} 失败"
    stats = [("URL 数", len(rows)), ("已收录", indexed), ("未收录", missing), ("失败", len(failed))]
    warnings = [f"{r[0]} 巡检失败（{r[3]}），旧记录保留" for r in failed]
    if len(rows) <= 1:
        warnings.append(
            f"sitemap 里只读到 {len(rows)} 个 URL，可能读错了 sitemap（例如只读到了索引文件本身）。"
        )
    table = R.table("每个 URL", ["URL", "状态", "上次抓取", "错误"], rows)
    return R.build(summary, "incremental", plan, stats=stats, warnings=warnings, tables=[table])


# ---------------------------------------------------------------- PageSpeed
async def sync_pagespeed(db: DB, clients: Clients, site: dict, plan: dict) -> R.Report:
    ps = R.Counted(clients.pagespeed())
    urls = _pagespeed_urls(db, site)
    plan["scope"] = "首页 + 近 28 天搜索展示最多的 3 个页面，各跑一次手机和桌面。"
    rows = []
    for url in urls:
        for strategy in ("mobile", "desktop"):
            m = await retrying(ps.run, url, strategy)
            _store_psi(db, site["id"], url, strategy, m)
            rows.append(_psi_row(url, strategy, m))
    return _pagespeed_report(plan, rows, ps.calls)


def _pagespeed_urls(db: DB, site: dict) -> list[str]:
    top = db.all(
        "SELECT page, SUM(impressions) AS i FROM gsc_rows WHERE site_id = ? AND date >= ? "
        "GROUP BY page ORDER BY i DESC LIMIT 4",
        site["id"],
        str(date.today() - timedelta(days=28)),
    )
    return list(dict.fromkeys([f"https://{site['domain']}/"] + [r["page"] for r in top]))[:4]


def _store_psi(db: DB, sid: int, url: str, strategy: str, m: dict) -> None:
    db.run(
        "INSERT OR REPLACE INTO psi_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        sid,
        url,
        strategy,
        now_iso(),
        m["performance"],
        m["seo"],
        m["accessibility"],
        m["best_practices"],
        m["lcp_ms"],
        m["cls"],
        m["tbt_ms"],
    )


def _psi_row(url: str, strategy: str, m: dict) -> list:
    """[页面, 设备, 性能, LCP, CLS, TBT]；指标缺失显示 —。"""
    fmt = lambda v, f: "—" if v is None else f(v)  # noqa: E731
    return [
        url_path(url),
        DEVICES[strategy],
        m["performance"],
        fmt(m["lcp_ms"], lambda v: f"{v / 1000:.1f}s"),
        fmt(m["cls"], lambda v: f"{v:.2f}"),
        fmt(m["tbt_ms"], lambda v: f"{v:.0f}ms"),
    ]


def _pagespeed_report(plan: dict, rows: list[list], calls: int) -> R.Report:
    pages = len({r[0] for r in rows})
    lcps = [r[3] for r in rows if r[3] != "—"]
    slowest = max(lcps, key=lambda v: float(v[:-1]), default="—")
    stats = [("页面", pages), ("测试", len(rows)), ("最慢 LCP", slowest), ("调用 PSI", calls)]
    warnings = [] if pages > 1 else ["近 28 天没有搜索展示数据，只测了首页。"]
    columns = ["页面", "设备", "性能", "LCP", "CLS", "TBT"]
    table = R.table("每个页面", columns, rows)
    summary = f"{pages} 个页面 × 手机 / 桌面"
    return R.build(summary, "incremental", plan, stats=stats, warnings=warnings, tables=[table])
