# ============================================================================
#  sync.google —— 每周作业：URL Inspection 收录巡检 + PageSpeed
# ============================================================================
from __future__ import annotations

import asyncio
import re
from datetime import date, timedelta

from app.core.clients import Clients
from app.db import DB, now_iso
from app.upstream import UpstreamError

MAX_INSPECT_URLS = 300
RETRY_DELAYS = (3, 10)  # 第 1、2 次重试前的等待秒数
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
async def sitemap_urls(clients: Clients, site: dict) -> list[str]:
    maps = await clients.gsc().sitemaps(site["gsc_property"])
    paths = [m["path"] for m in maps] or [f"https://{site['domain']}/sitemap.xml"]
    urls: list[str] = []
    for p in paths:
        r = await clients.http.get(p, headers={"User-Agent": BROWSER_UA}, timeout=30, follow_redirects=True)
        if r.is_success:
            urls += re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text)
    return list(dict.fromkeys(urls))[:MAX_INSPECT_URLS]


async def sync_inspections(db: DB, clients: Clients, site: dict) -> str:
    if not site["gsc_property"]:
        return "未关联 Search Console 属性，跳过"
    gsc, urls = clients.gsc(), await sitemap_urls(clients, site)
    failed: list[str] = []
    for url in urls:
        try:
            r = await retrying(gsc.inspect, site["gsc_property"], url)
        except UpstreamError as e:
            if e.status in (401, 403):
                raise
            failed.append(f"{url}（{e.message}）")
            continue  # 单个 URL 失败不影响其余 URL，旧记录保留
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
    if urls and len(failed) == len(urls):
        raise UpstreamError("gsc", f"全部 {len(urls)} 个 URL 巡检失败，例如 {failed[0]}")
    tail = f"，{len(failed)} 个失败：{'；'.join(failed[:3])}" if failed else ""
    return f"巡检 {len(urls) - len(failed)} 个 URL{tail}"


# ---------------------------------------------------------------- PageSpeed
async def sync_pagespeed(db: DB, clients: Clients, site: dict) -> str:
    ps = clients.pagespeed()
    home = f"https://{site['domain']}/"
    top = db.all(
        "SELECT page, SUM(impressions) AS i FROM gsc_rows WHERE site_id = ? AND date >= ? "
        "GROUP BY page ORDER BY i DESC LIMIT 4",
        site["id"],
        str(date.today() - timedelta(days=28)),
    )
    urls = list(dict.fromkeys([home] + [r["page"] for r in top]))[:4]
    for url in urls:
        for strategy in ("mobile", "desktop"):
            m = await retrying(ps.run, url, strategy)
            db.run(
                "INSERT OR REPLACE INTO psi_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                site["id"],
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
    return f"测试 {len(urls)} 个页面 × 2 种设备"
