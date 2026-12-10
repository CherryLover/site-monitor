# ============================================================================
#  growth —— 增长口径：只读本地库（umami_daily / umami_dim / umami_event_prop + GSC 表）
#
#  窗口：through = 该站 umami_daily 的最大 UTC 日与昨天（UTC）中较早者——今天没过完不参与比较；
#        current = [through - days + 1, through]，previous = 紧邻其前的等长窗口。
#  契约见 docs/umami-growth-plan.md「口径」一节；页面和 AI 看到的是同一份数。
#
#  注意：visitors 是逐日去重后相加，跨天的同一访客会被重复计数——这是按日聚合的代价，
#        环比两边口径一致，趋势判断不受影响。
# ============================================================================
from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple

from app.core.report import FAIL_EVENT, RANGES, pct, url_path
from app.core.report.countries import alpha2
from app.db import DB

METRICS = ("pageviews", "visitors", "visits", "bounces", "totaltime")
# 会话类维度上游有真实的 bounces / totaltime；其余（页面类 + event）恒为 0，页面不该展示跳出/时长
SESSION_DIMS = frozenset({"channel", "country", "language", "device", "browser", "os"})
AI_SOURCE = re.compile(r"chatgpt|openai|perplexity|claude|gemini|copilot|deepseek|kimi|doubao|poe", re.I)
MOVERS = 5
_SUMS = ", ".join(f"COALESCE(SUM({m}), 0) AS {m}" for m in METRICS)


# ---------------------------------------------------------------- 窗口
class Window(NamedTuple):
    range: str
    through: str
    cur: tuple[str, str]
    prev: tuple[str, str]

    def head(self) -> dict:
        return {"range": self.range, "through": self.through}


def window(db: DB, site_id: int, rng: str) -> Window:
    row = db.one("SELECT MAX(date) AS d FROM umami_daily WHERE site_id = ?", site_id)
    yesterday = datetime.now(UTC).date() - timedelta(days=1)  # 今天还没过完，不进环比
    end = min(date.fromisoformat(row["d"]), yesterday) if row and row["d"] else yesterday
    days = RANGES[rng]
    lo = end - timedelta(days=days - 1)
    prev_hi = lo - timedelta(days=1)
    prev = (str(prev_hi - timedelta(days=days - 1)), str(prev_hi))
    return Window(rng, str(end), (str(lo), str(end)), prev)


def dates(lo: str, hi: str) -> list[str]:
    start, n = date.fromisoformat(lo), (date.fromisoformat(hi) - date.fromisoformat(lo)).days
    return [str(start + timedelta(days=i)) for i in range(n + 1)]


# ---------------------------------------------------------------- 小算术
def ratio(num: float, den: float, digits: int = 4) -> float | None:
    return round(num / den, digits) if den else None


def zero() -> dict:
    return dict.fromkeys(METRICS, 0)


def with_rates(t: dict) -> dict:
    """跳出率 = bounces / visits；平均时长（秒）= totaltime / visits。"""
    return {
        **t,
        "bounce_rate": ratio(t["bounces"], t["visits"]),
        "avg_time": ratio(t["totaltime"], t["visits"], 1),
    }


# ---------------------------------------------------------------- 读库
def daily_sum(db: DB, site_id: int, span: tuple[str, str]) -> dict:
    sql = f"SELECT {_SUMS} FROM umami_daily WHERE site_id = ? AND date BETWEEN ? AND ?"
    return db.one(sql, site_id, *span)


def dim_sum(db: DB, site_id: int, dim: str, span: tuple[str, str]) -> dict[str, dict]:
    """{value: {pageviews, visitors, visits, bounces, totaltime}}，窗口内逐日相加。"""
    rows = db.all(
        f"SELECT value, {_SUMS} FROM umami_dim WHERE site_id = ? AND dim = ? AND date BETWEEN ? AND ? "
        "GROUP BY value",
        site_id,
        dim,
        *span,
    )
    return {r.pop("value"): r for r in rows}


def event_counts(db: DB, site_id: int, span: tuple[str, str]) -> dict[str, int]:
    """事件次数 = event 维度的 pageviews 列（Umami expanded 对事件把次数放在这一列）。"""
    return {k: v["pageviews"] for k, v in dim_sum(db, site_id, "event", span).items()}


# ---------------------------------------------------------------- overview
def overview(db: DB, site: dict, rng: str) -> dict:
    w = window(db, site["id"], rng)
    cur, prev = daily_sum(db, site["id"], w.cur), daily_sum(db, site["id"], w.prev)
    change = {m: pct(cur[m], prev[m]) for m in ("pageviews", "visitors", "visits")}
    return {
        **w.head(),
        "tz": "UTC",
        "totals": {"current": with_rates(cur), "previous": with_rates(prev), "change_pct": change},
        "daily": daily(db, site["id"], w.cur),
        "attribution": attribution(db, site["id"], w),
        "ai": ai_sources(db, site["id"], w),
        "events": events_compare(db, site["id"], w),
    }


def daily(db: DB, site_id: int, span: tuple[str, str]) -> list[dict]:
    """逐日，缺数据的日子补 0，图表横轴连续。"""
    rows = db.all(
        "SELECT date, pageviews, visitors, visits, bounces FROM umami_daily "
        "WHERE site_id = ? AND date BETWEEN ? AND ?",
        site_id,
        *span,
    )
    by_day = {r["date"]: r for r in rows}
    blank = {"pageviews": 0, "visitors": 0, "visits": 0, "bounces": 0}
    return [by_day.get(d, {"date": d, **blank}) for d in dates(*span)]


def attribution(db: DB, site_id: int, w: Window) -> list[dict]:
    """按 channel 的 visits 拆增长：share_of_growth = 本渠道 delta / 全部渠道 delta 之和。"""
    cur, prev = dim_sum(db, site_id, "channel", w.cur), dim_sum(db, site_id, "channel", w.prev)
    rows = [_delta_row("channel", k, cur, prev) for k in cur.keys() | prev.keys()]
    total = sum(r["delta"] for r in rows)
    for r in rows:
        r["share_of_growth"] = ratio(r["delta"], total, 3)
    return sorted(rows, key=lambda r: (-abs(r["delta"]), -r["current"]))


def _delta_row(key: str, value: str, cur: dict, prev: dict) -> dict:
    c, p = cur.get(value, zero())["visits"], prev.get(value, zero())["visits"]
    return {key: value, "current": c, "previous": p, "delta": c - p}


def events_compare(db: DB, site_id: int, w: Window) -> list[dict]:
    cur, prev = event_counts(db, site_id, w.cur), event_counts(db, site_id, w.prev)
    rows = [
        {
            "event": e,
            "current": cur.get(e, 0),
            "previous": prev.get(e, 0),
            "change_pct": pct(cur.get(e, 0), prev.get(e, 0)),
            "failure": bool(FAIL_EVENT.search(e)),  # 失败类事件：涨是坏事，页面据此着色
        }
        for e in cur.keys() | prev.keys()
    ]
    return sorted(rows, key=lambda r: (-r["current"], r["event"]))


# ---------------------------------------------------------------- AI 来源
#  referrer 与 query 两个维度各自命中关键词；同一次访问常常两边都有
#  （chatgpt.com 引荐 + utm_source=chatgpt.com），所以每个来源取两边的较大值，而不是相加。
def ai_visits(db: DB, site_id: int, span: tuple[str, str]) -> dict[str, int]:
    best: dict[str, int] = {}
    for dim in ("referrer", "query"):
        per_dim: dict[str, int] = {}
        for value, m in dim_sum(db, site_id, dim, span).items():
            hit = AI_SOURCE.search(value)
            if hit:
                name = hit.group(0).lower()
                per_dim[name] = per_dim.get(name, 0) + m["visits"]
        for name, v in per_dim.items():
            best[name] = max(best.get(name, 0), v)
    return best


def ai_sources(db: DB, site_id: int, w: Window) -> dict:
    cur, prev = ai_visits(db, site_id, w.cur), ai_visits(db, site_id, w.prev)
    sources = sorted(({"name": k, "visits": v} for k, v in cur.items()), key=lambda s: -s["visits"])
    return {"current": sum(cur.values()), "previous": sum(prev.values()), "sources": sources}


# ---------------------------------------------------------------- 维度排行
def dims(db: DB, site: dict, dim: str, rng: str, limit: int = 50) -> dict:
    w = window(db, site["id"], rng)
    cur, prev = dim_sum(db, site["id"], dim, w.cur), dim_sum(db, site["id"], dim, w.prev)
    rows = [_dim_row(v, cur, prev) for v in cur.keys() | prev.keys()]
    rows.sort(key=lambda r: (-r["current"]["visits"], -r["previous"]["visits"], r["value"]))
    return {
        "dim": dim,
        **w.head(),
        "engagement": dim in SESSION_DIMS,
        "rows": rows[:limit],
        "movers": movers(rows),
    }


def _dim_row(value: str, cur: dict, prev: dict) -> dict:
    c, p = cur.get(value, zero()), prev.get(value, zero())
    return {
        "value": value,
        "current": c,
        "previous": p,
        "delta": c["visits"] - p["visits"],
        "change_pct": pct(c["visits"], p["visits"]),
    }


def movers(rows: list[dict]) -> dict:
    """按 visits 的 delta：涨最多 / 跌最多各取前 MOVERS 个（delta 为 0 的不算）。"""
    up = sorted((r for r in rows if r["delta"] > 0), key=lambda r: -r["delta"])
    down = sorted((r for r in rows if r["delta"] < 0), key=lambda r: r["delta"])
    pick = lambda rs: [{"value": r["value"], "delta": r["delta"]} for r in rs[:MOVERS]]  # noqa: E731
    return {"up": pick(up), "down": pick(down)}


# ---------------------------------------------------------------- 搜索 → 落地漏斗
def gsc_pages(db: DB, site_id: int, span: tuple[str, str]) -> dict[str, dict]:
    rows = db.all(
        "SELECT page, SUM(impressions) i, SUM(clicks) c FROM gsc_rows "
        "WHERE site_id = ? AND date BETWEEN ? AND ? GROUP BY page",
        site_id,
        *span,
    )
    out: dict[str, dict] = {}
    for r in rows:  # http/https、www 等多个 URL 可能落到同一路径，合并
        t = out.setdefault(url_path(r["page"]), {"impressions": 0, "clicks": 0})
        t["impressions"] += r["i"]
        t["clicks"] += r["c"]
    return out


def funnel(db: DB, site: dict, rng: str, limit: int = 50) -> dict:
    w = window(db, site["id"], rng)
    entry = dim_sum(db, site["id"], "entry", w.cur)
    pages = [_funnel_row(p, g, entry) for p, g in gsc_pages(db, site["id"], w.cur).items()]
    pages.sort(key=lambda r: (-r["impressions"], r["path"]))
    return {**w.head(), "pages": pages[:limit], "site": funnel_site(db, site, w.cur)}


def _funnel_row(path: str, g: dict, entry: dict) -> dict:
    visits = entry.get(path, zero())["visits"]
    return {
        "path": path,
        "impressions": g["impressions"],
        "clicks": g["clicks"],
        "ctr": ratio(g["clicks"], g["impressions"]),
        "entry_visits": visits,
        "click_to_visit": ratio(visits, g["clicks"], 3),
    }


def funnel_site(db: DB, site: dict, span: tuple[str, str]) -> dict:
    """站点级：GSC 总量（gsc_daily，含匿名长尾）→ Umami visits → 漏斗事件（未配置则全部事件）。"""
    gsc = db.one(
        "SELECT COALESCE(SUM(impressions), 0) i, COALESCE(SUM(clicks), 0) c FROM gsc_daily "
        "WHERE site_id = ? AND date BETWEEN ? AND ?",
        site["id"],
        *span,
    )
    counts = event_counts(db, site["id"], span)
    names = json.loads(site["funnel_events"]) or sorted(counts, key=lambda e: -counts[e])
    return {
        "impressions": gsc["i"],
        "clicks": gsc["c"],
        "visits": daily_sum(db, site["id"], span)["visits"],
        "events": {e: counts.get(e, 0) for e in names},
    }


# ---------------------------------------------------------------- 市场
def gsc_countries(db: DB, site_id: int, span: tuple[str, str]) -> dict[str, dict]:
    rows = db.all(
        "SELECT country, SUM(impressions) i, SUM(clicks) c FROM gsc_country "
        "WHERE site_id = ? AND date BETWEEN ? AND ? GROUP BY country",
        site_id,
        *span,
    )
    out: dict[str, dict] = {}
    for r in rows:
        t = out.setdefault(alpha2(r["country"]), {"impressions": 0, "clicks": 0})
        t["impressions"] += r["i"]
        t["clicks"] += r["c"]
    return out


def markets(db: DB, site: dict, rng: str) -> dict:
    w = window(db, site["id"], rng)
    um = {alpha2(k): v for k, v in dim_sum(db, site["id"], "country", w.cur).items()}
    gsc = gsc_countries(db, site["id"], w.cur)
    blank_u, blank_g = {"visitors": 0, "visits": 0}, {"impressions": 0, "clicks": 0}
    countries = [
        {"country": c, **_pick(um.get(c, blank_u), blank_u), **gsc.get(c, blank_g)}
        for c in um.keys() | gsc.keys()
    ]
    countries.sort(key=lambda r: (-r["visits"], -r["impressions"], r["country"]))
    langs = dim_sum(db, site["id"], "language", w.cur)
    languages = [{"language": k, **_pick(v, blank_u)} for k, v in langs.items()]
    languages.sort(key=lambda r: (-r["visits"], r["language"]))
    return {**w.head(), "countries": countries, "languages": languages}


def _pick(m: dict, keys: dict) -> dict:
    return {k: m[k] for k in keys}


# ---------------------------------------------------------------- 单个事件
def event_detail(db: DB, site: dict, event: str, rng: str) -> dict:
    w = window(db, site["id"], rng)
    rows = db.all(
        "SELECT date, pageviews FROM umami_dim WHERE site_id = ? AND dim = 'event' AND value = ? "
        "AND date BETWEEN ? AND ?",
        site["id"],
        event,
        *w.cur,
    )
    by_day = {r["date"]: r["pageviews"] for r in rows}
    return {
        "event": event,
        **w.head(),
        "daily": [{"date": d, "count": by_day.get(d, 0)} for d in dates(*w.cur)],
        "props": event_props(db, site["id"], event, w),
    }


def event_props(db: DB, site_id: int, event: str, w: Window) -> dict[str, list[dict]]:
    """{prop: [{value, current, previous}]}，每个属性按 current 降序。"""
    rows = db.all(
        "SELECT prop, value, "
        "SUM(CASE WHEN date BETWEEN ? AND ? THEN total ELSE 0 END) cur, "
        "SUM(CASE WHEN date BETWEEN ? AND ? THEN total ELSE 0 END) prev "
        "FROM umami_event_prop WHERE site_id = ? AND event = ? AND date BETWEEN ? AND ? "
        "GROUP BY prop, value ORDER BY prop, cur DESC, prev DESC, value",
        *w.cur,
        *w.prev,
        site_id,
        event,
        w.prev[0],
        w.cur[1],
    )
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(r["prop"], []).append(
            {"value": r["value"], "current": r["cur"], "previous": r["prev"]}
        )
    return out
