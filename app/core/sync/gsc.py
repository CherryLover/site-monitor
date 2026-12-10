# ============================================================================
#  sync.gsc —— Search Analytics 落库（GSC 数据会在 2–3 天内修正，所以每次重拉最近 5 天）
# ============================================================================
from __future__ import annotations

from datetime import date, timedelta

from app.core.clients import Clients
from app.core.sync import report as R
from app.db import DB

FIRST_SYNC_DAYS = 480
REFRESH_DAYS = 5


def _synced_before(db: DB, site_id: int) -> bool:
    # 先看库里有没有数据：jobs 只保留 90 天，不能单靠它判断「回填过」
    if db.one("SELECT 1 AS x FROM gsc_daily WHERE site_id = ? LIMIT 1", site_id):
        return True
    return bool(db.one("SELECT 1 AS x FROM jobs WHERE site_id = ? AND kind = 'gsc' AND ok = 1", site_id))


async def sync_gsc(db: DB, clients: Clients, site: dict, plan: dict) -> R.Report:
    if not site["gsc_property"]:
        return R.skip("未关联 Search Console 属性，跳过")
    sid = site["id"]
    days = REFRESH_DAYS if _synced_before(db, sid) else FIRST_SYNC_DAYS
    # 国家维度是后加的：库里还没有时单独回填完整历史
    has_country = db.one("SELECT 1 AS x FROM gsc_country WHERE site_id = ? LIMIT 1", sid)
    country_days = REFRESH_DAYS if has_country else FIRST_SYNC_DAYS
    end = date.today()
    lo, clo = str(end - timedelta(days=days)), str(end - timedelta(days=country_days))
    plan.update(scope=_scope(days, country_days, lo, str(end)), range=R.date_range(lo, str(end)))
    gsc = R.Counted(clients.gsc())
    daily, rows, by_country = await _fetch(gsc, site["gsc_property"], end, days, country_days)
    _store(db, sid, (lo, clo), daily, rows, by_country)
    mode = "incremental" if days == REFRESH_DAYS else "backfill"
    return _report(plan, mode, gsc.calls, daily, rows, by_country)


async def _fetch(gsc, prop: str, end: date, days: int, country_days: int) -> tuple[list, list, list]:
    def window(n: int) -> dict:
        lo = end - timedelta(days=n)
        return {"startDate": str(lo), "endDate": str(end), "rowLimit": 25000, "dataState": "all"}

    daily = await gsc.query(prop, {**window(days), "dimensions": ["date"]})
    rows = await _paged(gsc, prop, {**window(days), "dimensions": ["date", "query", "page"]})
    by_country = await _paged(gsc, prop, {**window(country_days), "dimensions": ["date", "query", "country"]})
    return daily, rows, by_country


def _store(db: DB, sid: int, since: tuple[str, str], daily: list, rows: list, by_country: list) -> None:
    lo, clo = since
    with db.conn() as c:
        c.execute("DELETE FROM gsc_daily WHERE site_id = ? AND date >= ?", (sid, lo))
        c.execute("DELETE FROM gsc_rows WHERE site_id = ? AND date >= ?", (sid, lo))
        c.execute("DELETE FROM gsc_country WHERE site_id = ? AND date >= ?", (sid, clo))
        c.executemany(
            "INSERT INTO gsc_daily VALUES (?, ?, ?, ?, ?)",
            [(sid, r["keys"][0], r["clicks"], r["impressions"], r["position"]) for r in daily],
        )
        c.executemany(
            "INSERT INTO gsc_rows VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(sid, *r["keys"], r["clicks"], r["impressions"], r["position"]) for r in rows],
        )
        c.executemany(
            "INSERT INTO gsc_country VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(sid, *r["keys"], r["clicks"], r["impressions"], r["position"]) for r in by_country],
        )


# ---------------------------------------------------------------- 记录
def _scope(days: int, country_days: int, lo: str, hi: str) -> str:
    revise = f"GSC 数据 2–3 天内还会修正，所以每次重拉最近 {REFRESH_DAYS} 天"
    text = (
        f"增量：{revise}（{R.span(lo, hi)}），先删再写入，覆盖旧数据。"
        if days == REFRESH_DAYS
        else f"首次同步：回填 {FIRST_SYNC_DAYS} 天（约 16 个月，{R.span(lo, hi)}），表格按月汇总；之后{revise}。"
    )
    extra = f"国家维度库里还没有，单独回填 {FIRST_SYNC_DAYS} 天。" if country_days != days else ""
    return text + extra


def _report(plan: dict, mode: str, calls: int, daily: list, rows: list, by_country: list) -> R.Report:
    per_day = {r["keys"][0]: [r["clicks"], r["impressions"], 0, 0] for r in daily}
    for col, src in ((2, rows), (3, by_country)):
        for r in src:
            per_day.setdefault(r["keys"][0], [0, 0, 0, 0])[col] += 1
    span = R.span(plan["range"]["from"], plan["range"]["to"])
    summary = f"{span} · {len(daily)} 天 · {len(rows)} 行明细 · {len(by_country)} 行国家明细"
    stats = [
        ("日期", len(daily)),
        ("搜索词×页面", len(rows)),
        ("搜索词×国家", len(by_country)),
        ("调用 GSC", calls),
    ]
    columns = ["日期", "点击", "展示", "搜索词×页面", "搜索词×国家"]
    table = R.day_table(columns, [[d, *v] for d, v in sorted(per_day.items())])
    empty = [] if daily else ["Search Console 这段时间没有返回任何数据：属性刚添加，或站点还没有搜索展示。"]
    return R.build(summary, mode, plan, stats=stats, warnings=empty, tables=[table])


async def _paged(gsc, prop: str, body: dict) -> list[dict]:
    out, start = [], 0
    while True:
        page = await gsc.query(prop, {**body, "startRow": start})
        out += page
        if len(page) < body["rowLimit"]:
            return out
        start += len(page)
