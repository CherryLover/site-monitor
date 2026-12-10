# ============================================================================
#  overview —— 首页「总览」：一个人看四个小站，先看该做什么，再看数据
#
#  一次返回：每站一张卡（访问环比 + 逐日 + 搜索 + 跳出 + 状态 + 待办数）、
#  跨站待办（机会清单 open 项 + 增长规则，按优先级 → 影响排序）、观察中、AI 来源、数据新鲜度。
#  只读本地库；机会清单里的 Umami 实时规则沿用 opportunities 的 60 秒缓存。
#  页面不算任何数：状态、标签、优先级文案全部在这里定好。
# ============================================================================
from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple

from app.core import growth_rules, opportunities, watch
from app.core.clients import NotConfigured
from app.core.report import RANGES, growth, gsc_window, pct
from app.core.watch.metrics import LABELS
from app.db import DB
from app.upstream import UpstreamError

WATCHES_SHOWN = 8
TODO_FIELDS = (
    "priority",
    "priority_label",
    "kind_label",
    "evidence",
    "action",
    "key",
    "type",
    "status",
    "impact",
)
# 观察里最值得看的在前：复发 / 没效果要再动手，已验证给信心，等待数据最没信息量
WATCH_ORDER = {"regressed": 0, "no_change": 1, "verified": 2, "improving": 3, "waiting": 4}


# ---------------------------------------------------------------- 站点状态
#  自上而下第一条命中即是：先报问题，再报好消息。
#    declining     访问环比 ≤ -20%，或最近 7 天 ≤ 基线 7 天的一半（growth_rules.traffic_drop）
#    leaking       跳出率 ≥ 90% 且访问 ≥ 30（growth_rules.is_leaking）
#    new           上一窗口没有访问
#    search_rising GSC 展示环比 ≥ +50%
#    growing       访问环比 ≥ +10%
#    flat          以上都不是
def _at_least(x: float | None, t: float) -> bool:
    return x is not None and x >= t


def _at_most(x: float | None, t: float) -> bool:
    return x is not None and x <= t


STATUS = (
    ("declining", "访问回落", lambda f: _at_most(f["visits_pct"], -20) or f["collapsed"]),
    ("leaking", "留不住人", lambda f: f["leaking"]),
    ("new", "新站", lambda f: f["previous"] == 0),
    ("search_rising", "搜索起量", lambda f: _at_least(f["impressions_pct"], 50)),
    ("growing", "稳步增长", lambda f: _at_least(f["visits_pct"], 10)),
    ("flat", "平稳", lambda f: True),
)


def status(facts: dict) -> dict:
    key, label = next((k, label) for k, label, hit in STATUS if hit(facts))
    return {"key": key, "label": label}


# ---------------------------------------------------------------- 站点卡片
def gsc_totals(db: DB, site_id: int, span: tuple[str, str]) -> dict:
    return db.one(
        "SELECT COALESCE(SUM(clicks), 0) clicks, COALESCE(SUM(impressions), 0) impressions "
        "FROM gsc_daily WHERE site_id = ? AND date BETWEEN ? AND ?",
        site_id,
        *span,
    )


def search_block(db: DB, site_id: int, days: int) -> tuple[dict, dict]:
    cur = gsc_totals(db, site_id, gsc_window(db, site_id, days))
    prev = gsc_totals(db, site_id, gsc_window(db, site_id, days, days))
    clicks = {"current": cur["clicks"], "previous": prev["clicks"]}
    impressions = {
        "current": cur["impressions"],
        "previous": prev["impressions"],
        "change_pct": pct(cur["impressions"], prev["impressions"]),
    }
    return clicks, impressions


def visits_block(db: DB, site_id: int, w: growth.Window) -> tuple[dict, float | None]:
    cur = growth.with_rates(growth.daily_sum(db, site_id, w.cur))
    prev = growth.daily_sum(db, site_id, w.prev)["visits"]
    c = cur["visits"]
    return {"current": c, "previous": prev, "delta": c - prev, "change_pct": pct(c, prev)}, cur["bounce_rate"]


def site_card(db: DB, site: dict, number: int, w: growth.Window, todos: Todos) -> dict:
    sid = site["id"]
    visits, bounce = visits_block(db, sid, w)
    clicks, impressions = search_block(db, sid, RANGES[w.range])
    facts = {
        "visits_pct": visits["change_pct"],
        "previous": visits["previous"],
        "collapsed": growth_rules.traffic_drop(db, sid, w.through) is not None,
        "leaking": growth_rules.is_leaking(visits["current"], bounce),
        "impressions_pct": impressions["change_pct"],
    }
    return {
        "domain": site["domain"],
        "number": number,
        "visits": visits,
        "daily": [d["visits"] for d in growth.daily(db, sid, w.cur)],
        "search_clicks": clicks,
        "search_impressions": impressions,
        "bounce_rate": bounce,
        "status": status(facts),
        "first_date": growth_rules.first_day(db, sid),
        "todo_count": len(todos.items),
        "error": todos.error,
    }


# ---------------------------------------------------------------- 待办
#  单站降级：某站的规则要打上游（Umami 实时），上游坏了或凭证没配，
#  这个站的待办留空并带上中文原因，卡片照样用本地库的数——首页不因一个站 502。
class Todos(NamedTuple):
    items: list[dict]
    error: str | None = None


async def site_todos(db: DB, clients, site: dict) -> Todos:
    """机会清单 + 增长规则，同一套忽略/观察状态；只留 open。"""
    try:
        found = await opportunities.signals(db, clients, site)
    except (UpstreamError, NotConfigured) as e:
        return Todos([], f"待办暂时算不出来：{e}")
    items = opportunities.classify(db, site, growth_rules.supersede(found + growth_rules.rules(db, site)))
    return Todos([todo(site, it) for it in items if it["status"] == "open"])


def todo(site: dict, it: dict) -> dict:
    return {
        "domain": site["domain"],
        "title": it["target"],
        "watchable": it["type"] not in growth_rules.TYPES,  # 能否标记处理、进入观察期
        **{k: it[k] for k in TODO_FIELDS},
    }


def triage_order(todos: list[dict], numbers: dict[str, int]) -> list[dict]:
    rank = lambda t: (t["priority"], opportunities.IMPACT_RANK[t["impact"]], numbers[t["domain"]])  # noqa: E731
    return sorted(todos, key=rank)


# ---------------------------------------------------------------- 观察中 / AI / 新鲜度
def watches(db: DB, sites: list[dict]) -> list[dict]:
    """读每日评估落下的判定，不在这里重新量（量要打上游）。"""
    today = date.today()
    out = [
        {
            "domain": s["domain"],
            "target": w["target"],
            "verdict": w["verdict"],
            "verdict_label": LABELS[w["verdict"]],
            "days": (today - date.fromisoformat(w["fixed_at"])).days,
            "summary": w["summary"],
        }
        for s in sites
        for w in watch.rows(db, s["id"])
    ]
    out.sort(key=lambda w: (WATCH_ORDER[w["verdict"]], -w["days"]))
    return out[:WATCHES_SHOWN]


def ai(db: DB, sites: list[dict], windows: list[growth.Window]) -> list[dict]:
    rows = [
        {"domain": s["domain"], "visits": sum(growth.ai_visits(db, s["id"], w.cur).values())}
        for s, w in zip(sites, windows, strict=True)
    ]
    return sorted(rows, key=lambda r: -r["visits"])  # 稳定排序：同数时保持设置顺序


def sources(db: DB) -> dict:
    return {
        "gsc_through": db.one("SELECT MAX(date) d FROM gsc_daily")["d"],
        "umami_through": db.one("SELECT MAX(date) d FROM umami_daily")["d"],
        "inspections_at": db.one("SELECT MAX(checked_at) d FROM inspections")["d"],
    }


# ---------------------------------------------------------------- 汇总
async def build(db: DB, clients, rng: str) -> dict:
    sites = db.all("SELECT * FROM sites ORDER BY position, id")
    windows = [growth.window(db, s["id"], rng) for s in sites]
    per_site = await asyncio.gather(*(site_todos(db, clients, s) for s in sites))
    numbers = {s["domain"]: i + 1 for i, s in enumerate(sites)}
    yesterday = str(datetime.now(UTC).date() - timedelta(days=1))
    return {
        "range": rng,
        "through": max((w.through for w in windows), default=yesterday),
        "sites": [
            site_card(db, s, numbers[s["domain"]], w, t)
            for s, w, t in zip(sites, windows, per_site, strict=True)
        ],
        "todos": triage_order([t for ts in per_site for t in ts.items], numbers),
        "watches": watches(db, sites),
        "ai": ai(db, sites, windows),
        "sources": sources(db),
    }
