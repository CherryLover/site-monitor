# ============================================================================
#  rules.growth —— 增长规则（P4）：只读落库的 Umami 日聚合，产出和机会清单同形的条目
#
#    surge  失败类事件（report.FAIL_EVENT：fail / error / reject）新出现，或比上期多 ≥ 50%   → 新问题
#    drop   最近 7 天访问 ≤ 基线 7 天的一半（基线至少 20 次）                    → 流量
#           基线 = 紧邻的前 7 天；上线不满 28 天的新站用「上线首周」，看首发热度是否留住
#    leak   跳出率 ≥ 90% 且访问 ≥ 30 次                                          → 体验
#
#  由 opportunities.signals 汇入机会清单（单站与总览同一份），观察度量见 watch/metrics。
#  阈值在这里定义一次，总览的站点状态（访问回落 / 留不住人）复用同一把尺子。
# ============================================================================
from __future__ import annotations

from datetime import date, timedelta

from app.core.report import FAIL_EVENT, growth, pct
from app.core.rules import item
from app.db import DB

WINDOW = "28d"  # 与机会清单同一个窗口，不随总览的 range 变
MIN_FAILS = 5
SURGE_PCT = 50
DROP_RATIO = 0.5
DROP_MIN_BEFORE = 20
LAUNCH_DAYS = 28
LEAK_BOUNCE = 0.9
LEAK_MIN_VISITS = 30
TENTHS = "零一二三四五六七八九十"  # 「掉了八成」


def rules(db: DB, site: dict) -> list[dict]:
    w = growth.window(db, site["id"], WINDOW)
    return surge_rule(db, site["id"], w) + drop_rule(db, site["id"], w.through) + leak_rule(db, site["id"], w)


def supersede(items: list[dict], watched: set[str]) -> list[dict]:
    """同一个失败事件既「持续出现」(bug) 又「突然变多」(surge) 时只说一遍。

    bug 已在观察期：留 bug（它的失败率判定已经在回答「修好没有」），去掉 surge；
    否则留 surge（更急、更具体），去掉 bug。
    """
    pairs = {it["key"].split(":", 1)[1] for it in items if it["type"] == "surge"}
    drop = {f"surge:{e}" if f"bug:{e}" in watched else f"bug:{e}" for e in pairs}
    return [it for it in items if it["key"] not in drop]


# ---------------------------------------------------------------- 失败事件突增
def is_surge(cur: int, prev: int) -> bool:
    return cur >= MIN_FAILS and cur >= prev * (1 + SURGE_PCT / 100)


def surge_rule(db: DB, site_id: int, w: growth.Window) -> list[dict]:
    cur, prev = growth.event_counts(db, site_id, w.cur), growth.event_counts(db, site_id, w.prev)
    hits = [(e, n, prev.get(e, 0)) for e, n in sorted(cur.items()) if FAIL_EVENT.search(e)]
    seen = {e: first_seen(db, site_id, e) for e, _, _ in hits}
    return [
        surge_item(e, n, p, seen[e] if seen[e] >= w.cur[0] else None) for e, n, p in hits if is_surge(n, p)
    ]


def first_seen(db: DB, site_id: int, event: str) -> str:
    sql = "SELECT MIN(date) d FROM umami_dim WHERE site_id = ? AND dim = 'event' AND value = ?"
    return db.one(sql, site_id, event)["d"]


def surge_item(event: str, n: int, p: int, since: str | None) -> dict:
    """since = 本期内才首次上报的日期：可能是新问题，也可能只是刚加的埋点，数据分不清，两种可能都说出来。"""
    title = f"{event} 比上期多了 {pct(n, p):g}%" if p else f"{event} 突然出现"
    hint = "" if not since else f"如果是 {since[5:]} 前后才加的埋点，之前为 0 不代表没发生。"
    return item(
        f"surge:{event}",
        "surge",
        title,
        f"{n} 次 · {since[5:]} 首次上报" if since else f"{n} 次 · 上期 {p}",
        f"{hint}用事件明细查看 {event} 的属性分布（文件类型、大小、错误码），确认是限制太严还是异常输入。",
        "高" if n >= 20 else "中",
    )


# ---------------------------------------------------------------- 流量断崖
def first_day(db: DB, site_id: int) -> str | None:
    """第一个有访问的 UTC 日 = 上线日。"""
    return db.one("SELECT MIN(date) d FROM umami_daily WHERE site_id = ? AND visits > 0", site_id)["d"]


def traffic_drop(db: DB, site_id: int, through: str) -> dict | None:
    """断崖时返回 {before, after, new}（两段各 7 天的访问），否则 None；两段重叠（站太新）不判。"""
    end, first = date.fromisoformat(through), first_day(db, site_id)
    last_lo = end - timedelta(days=6)
    launch = date.fromisoformat(first) if first else end
    is_new = launch > end - timedelta(days=LAUNCH_DAYS)
    base_lo = launch if is_new else last_lo - timedelta(days=7)
    base_hi = base_lo + timedelta(days=6)
    if base_hi >= last_lo:
        return None
    before = growth.daily_sum(db, site_id, (str(base_lo), str(base_hi)))["visits"]
    after = growth.daily_sum(db, site_id, (str(last_lo), through))["visits"]
    collapsed = before >= DROP_MIN_BEFORE and after <= before * DROP_RATIO
    return {"before": before, "after": after, "new": is_new} if collapsed else None


def drop_rule(db: DB, site_id: int, through: str) -> list[dict]:
    d = traffic_drop(db, site_id, through)
    if d is None:
        return []
    lost = TENTHS[round((1 - d["after"] / d["before"]) * 10)]
    title = f"上线首周后访问掉了{lost}成" if d["new"] else f"近 7 天访问掉了{lost}成"
    action = (
        "首周的访问多半来自发布渠道；需要一个持续的来源（搜索、社区、外链）。"
        if d["new"]
        else "看渠道归因里哪一路掉得最多，先把那一路恢复。"
    )
    evidence = f"日均 {round(d['before'] / 7)} → {round(d['after'] / 7)}"
    return [item("drop:visits", "drop", title, evidence, action, "高")]


# ---------------------------------------------------------------- 留不住人
def is_leaking(visits: int, bounce_rate: float | None) -> bool:
    return visits >= LEAK_MIN_VISITS and (bounce_rate or 0) >= LEAK_BOUNCE


def leak_rule(db: DB, site_id: int, w: growth.Window) -> list[dict]:
    t = growth.with_rates(growth.daily_sum(db, site_id, w.cur))
    if not is_leaking(t["visits"], t["bounce_rate"]):
        return []
    return [
        item(
            "leak:site",
            "leak",
            f"跳出率 {t['bounce_rate'] * 100:.1f}%",
            f"{t['visits']} 次访问走了 {t['bounces']} 次",
            "先看访客落在哪个页面、首屏有没有明确的下一步。",
            "中",
        )
    ]
