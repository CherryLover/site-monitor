# 首页总览（core/report/overview.py + core/rules/growth.py）：每种站点状态、每条增长规则各一个站点，逐项核对
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from app.core.report.overview import status
from app.db import now_iso
from tests.fakes import upstream as F

URL = "/api/v1/overview"
END = datetime.now(UTC).date() - timedelta(days=1)  # 总览窗口的 through = 昨天（UTC）


def day(n: int) -> str:
    return str(END - timedelta(days=n))


def span(lo: int, hi: int, visits: int, bounces: int = 0) -> list[tuple]:
    """n 天前 lo..hi（含）每天同样的访问：(date, pageviews, visitors, visits, bounces, totaltime)。"""
    return [(day(n), visits, visits, visits, bounces, visits * 30) for n in range(lo, hi - 1, -1)]


# ---------------------------------------------------------------- 种子：每个站点一种剧情
#  28 天窗口：current = 0..27 天前，previous = 28..55 天前
SITES = {
    "acme.test": span(55, 28, 10, 3) + span(27, 0, 12, 3),  # +20% → 稳步增长
    "new.test": span(9, 0, 5),  # 上一窗口没有数据 → 新站
    "launch.test": span(20, 14, 20) + span(13, 7, 5) + span(6, 0, 2),  # 首周 140 → 近 7 天 14 → 断崖
    "falling.test": span(55, 28, 10) + span(27, 7, 10) + span(6, 0, 3),  # 环比 -17.5%，但近 7 天腰斩
    "leaky.test": span(55, 28, 1, 1) + span(27, 0, 2, 2),  # 跳出率 100%（压过 +100%）
    "rising.test": span(55, 0, 10),  # 访问持平，GSC 展示翻倍
    "flat.test": span(55, 0, 10),  # 什么都没发生
}
EVENTS = [  # acme 的事件 (名字, n 天前, 次数)：两条突增、一条未达标、一条盖过 bug 规则
    ("upload_rejected", 0, 15),  # 新出现 → 突然出现
    ("convert_error", 30, 10),
    ("convert_error", 0, 16),  # 10 → 16 = +60%
    ("export_failed", 30, 10),
    ("export_failed", 0, 12),  # +20%，不触发
    ("convert_fail", 0, 6),  # 新出现 → surge 取代实时规则的 bug:convert_fail
]


def add_site(db, domain: str) -> int:
    return db.run(
        "INSERT INTO sites (domain, hostname, position, created_at) "
        "VALUES (?, ?, (SELECT MAX(position) + 1 FROM sites), ?)",
        domain,
        domain,
        now_iso(),
    )


def seed_watch(db, sid: int, key: str, verdict: str, fixed: int) -> None:
    db.run(
        "INSERT INTO watches (site_id, key, type, target, evidence, history, fixed_at, verdict, summary, "
        "created_at) VALUES (?, ?, 'rank', ?, '-', '[]', ?, ?, ?, ?)",
        sid,
        key,
        f"目标 {key}",
        day(fixed),
        verdict,
        f"摘要 {verdict}",
        now_iso(),
    )


@pytest.fixture
def fleet(ready):
    db = ready.app.state.db
    ids = {F.DOMAIN: db.one("SELECT id FROM sites WHERE domain = ?", F.DOMAIN)["id"]}
    ids |= {d: add_site(db, d) for d in SITES if d != F.DOMAIN}
    for t in ("umami_daily", "umami_dim"):
        db.run(f"DELETE FROM {t} WHERE site_id = ?", ids[F.DOMAIN])
    for d, rows in SITES.items():
        db.many("INSERT INTO umami_daily VALUES (?,?,?,?,?,?,?)", [(ids[d], *r) for r in rows])
    events = [(ids[F.DOMAIN], day(n), "event", e, c, c, c, 0, 0) for e, n, c in EVENTS]
    ai = [(ids["launch.test"], day(15), "referrer", "chatgpt.com", 4, 4, 4, 0, 0)]
    ai += [(ids[F.DOMAIN], day(1), "query", "utm_source=perplexity", 9, 9, 9, 0, 0)]
    db.many("INSERT INTO umami_dim VALUES (?,?,?,?,?,?,?,?,?)", events + ai)
    gsc = [(ids["rising.test"], day(n), 1, 10 if n >= 28 else 20, 9.0) for n in range(56)]
    db.many("INSERT INTO gsc_daily VALUES (?,?,?,?,?)", gsc)
    seed_watch(db, ids["flat.test"], "rank:q:a", "waiting", 3)
    seed_watch(db, ids["flat.test"], "rank:q:b", "regressed", 40)
    return ready


def sites_by_domain(body: dict) -> dict:
    return {s["domain"]: s for s in body["sites"]}


# ---------------------------------------------------------------- 状态
def test_status_table_precedence():
    base = dict(visits_pct=0.0, previous=100, collapsed=False, leaking=False, impressions_pct=0.0)
    case = lambda **kw: status({**base, **kw})["key"]  # noqa: E731
    assert case() == "flat"
    assert case(visits_pct=-20.0) == "declining"
    assert case(visits_pct=-19.9) == "flat"
    assert case(collapsed=True, leaking=True) == "declining"  # 问题里先报访问回落
    assert case(leaking=True, visits_pct=137.0) == "leaking"  # 坏消息压过好消息
    assert case(previous=0, visits_pct=None, impressions_pct=80.0) == "new"
    assert case(impressions_pct=50.0, visits_pct=30.0) == "search_rising"
    assert case(visits_pct=10.0) == "growing"
    assert case(visits_pct=None, impressions_pct=None) == "flat"


def test_every_site_status(fleet):
    body = fleet.get(f"{URL}?range=28d").json()
    got = {d: (s["status"]["key"], s["status"]["label"]) for d, s in sites_by_domain(body).items()}
    assert got == {
        "acme.test": ("growing", "稳步增长"),
        "new.test": ("new", "新站"),
        "launch.test": ("declining", "访问回落"),
        "falling.test": ("declining", "访问回落"),
        "leaky.test": ("leaking", "留不住人"),
        "rising.test": ("search_rising", "搜索起量"),
        "flat.test": ("flat", "平稳"),
    }


def test_site_card_numbers(fleet):
    body = fleet.get(URL).json()
    assert body["range"] == "28d" and body["through"] == str(END)
    assert [s["number"] for s in body["sites"]] == list(range(1, 8))  # 设置顺序
    acme = sites_by_domain(body)["acme.test"]
    assert acme["visits"] == {"current": 336, "previous": 280, "delta": 56, "change_pct": 20.0}
    assert acme["daily"] == [12] * 28 and acme["bounce_rate"] == 0.25
    assert acme["search_clicks"]["current"] > 0  # 假 GSC 每天一样 → 展示环比 0
    rising = sites_by_domain(body)["rising.test"]
    assert rising["search_impressions"] == {"current": 560, "previous": 280, "change_pct": 100.0}
    assert rising["search_clicks"] == {"current": 28, "previous": 28}
    new = sites_by_domain(body)["new.test"]
    assert new["first_date"] == day(9) and new["visits"]["change_pct"] is None
    assert sum(new["daily"]) == 50 and len(new["daily"]) == 28


def test_range_changes_window(fleet):
    acme = sites_by_domain(fleet.get(f"{URL}?range=7d").json())["acme.test"]
    assert acme["visits"] == {"current": 84, "previous": 84, "delta": 0, "change_pct": 0.0}
    assert len(acme["daily"]) == 7
    assert fleet.get(f"{URL}?range=1y").status_code == 422


# ---------------------------------------------------------------- 待办
def todos_of(body: dict, domain: str) -> dict:
    return {t["key"]: t for t in body["todos"] if t["domain"] == domain}


def test_failure_event_surge(fleet):
    acme = todos_of(fleet.get(URL).json(), "acme.test")
    new = acme["surge:upload_rejected"]
    assert new["title"] == "upload_rejected 突然出现"
    assert new["evidence"].startswith("15 次 · ") and new["evidence"].endswith("首次上报")
    assert "才加的埋点" in new["action"]  # 上期为 0 也可能只是以前没埋
    assert (new["priority"], new["priority_label"], new["kind_label"]) == (0, "先处理", "新问题")
    grew = acme["surge:convert_error"]
    assert grew["title"] == "convert_error 比上期多了 60%" and grew["evidence"] == "16 次 · 上期 10"
    assert "埋点" not in grew["action"]
    assert "surge:export_failed" not in acme  # +20% 不算突增
    assert "surge:convert_fail" in acme and "bug:convert_fail" not in acme  # 一件事只说一遍


def test_traffic_collapse(fleet):
    body = fleet.get(URL).json()
    launch = todos_of(body, "launch.test")["drop:visits"]
    assert launch["title"] == "上线首周后访问掉了九成" and launch["evidence"] == "日均 20 → 2"
    assert (launch["priority"], launch["kind_label"]) == (0, "流量")
    falling = todos_of(body, "falling.test")["drop:visits"]
    assert falling["title"] == "近 7 天访问掉了七成" and falling["evidence"] == "日均 10 → 3"
    assert "drop:visits" not in todos_of(body, "new.test")  # 站太新，两段重叠不判


def test_leaking_site(fleet):
    leak = todos_of(fleet.get(URL).json(), "leaky.test")["leak:site"]
    assert leak["title"] == "跳出率 100.0%" and leak["evidence"] == "56 次访问走了 56 次"
    assert (leak["priority"], leak["priority_label"], leak["kind_label"]) == (1, "这周", "体验")


def test_todos_sorted_counted_and_respect_ignore(fleet):
    body = fleet.get(URL).json()
    order = [t["priority"] for t in body["todos"]]
    assert order == sorted(order) and order[0] == 0
    assert all(t["status"] == "open" and t["action"] for t in body["todos"])
    for s in body["sites"]:
        assert s["todo_count"] == len(todos_of(body, s["domain"]))
    r = fleet.patch("/api/v1/sites/leaky.test/opportunities", json={"key": "leak:site", "status": "ignored"})
    assert r.status_code == 200
    after = fleet.get(URL).json()
    assert "leak:site" not in todos_of(after, "leaky.test")
    assert sites_by_domain(after)["leaky.test"]["todo_count"] == 0


def test_site_opportunities_carry_priority(fleet):
    opps = fleet.get(f"/api/v1/sites/{F.DOMAIN}/opportunities").json()
    by_type = {o["type"]: o for o in opps}
    assert by_type["index"]["priority"] == 0 and by_type["index"]["kind_label"] == "收录"
    assert by_type["gap"]["priority_label"] == "有空再看"
    assert by_type["surge"]["kind_label"] == "新问题" and "bug" not in by_type  # 单站与总览同一份


# ---------------------------------------------------------------- 增长规则进观察期
def watch(client, domain: str, key: str, fixed: int) -> dict:
    r = client.post(
        f"/api/v1/sites/{domain}/watches", json={"key": key, "note": "处理", "fixed_at": day(fixed)}
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_drop_watch_measures_daily_visits(fleet):
    w = watch(fleet, "launch.test", "drop:visits", 3)
    # 修复前 7 天：4 天×5 + 3 天×2 = 26 → 日均 3.7；观察期 4 天×2 → 2.0
    assert w["summary"] == "日均访问 3.7（修复前 7 天）→ 2.0（观察期 4 天，目标 ≥ 翻倍）"
    assert w["verdict"] == "waiting"  # 观察不满 7 天
    assert todos_of(fleet.get(URL).json(), "launch.test") == {}  # 进了观察期就不再是待办


def test_leak_watch_measures_bounce_rate(fleet):
    w = watch(fleet, "leaky.test", "leak:site", 10)
    assert w["summary"] == "跳出率 100.0% → 100.0%（目标 ≤ 70%）· 观察期 22 次访问"
    assert w["verdict"] == "waiting"  # 观察期访问不到 30 次


def test_surge_watch_uses_failure_rate(fleet):
    w = watch(fleet, F.DOMAIN, "surge:upload_rejected", 5)
    assert "失败率" in w["summary"]


# ---------------------------------------------------------------- 观察 / AI / 新鲜度
def test_watches_ai_and_sources(fleet):
    body = fleet.get(URL).json()
    assert [(w["domain"], w["verdict"]) for w in body["watches"]] == [
        ("flat.test", "regressed"),
        ("flat.test", "waiting"),
    ]
    first = body["watches"][0]
    assert (
        first["verdict_label"] == "复发"
        and first["days"] == (date.today() - END).days + 40
        and first["summary"] == "摘要 regressed"
    )
    assert body["ai"][:2] == [{"domain": "acme.test", "visits": 9}, {"domain": "launch.test", "visits": 4}]
    assert len(body["ai"]) == 7
    src = body["sources"]
    assert src["umami_through"] == str(END) and src["gsc_through"] and src["inspections_at"]


def test_requires_auth(anon):
    assert anon.get(URL).status_code == 401


# ---------------------------------------------------------------- 单站降级
def test_one_broken_upstream_degrades_only_that_site(ready):
    db = ready.app.state.db
    sid = add_site(db, "broken.test")
    db.run("UPDATE sites SET umami_website_id = ? WHERE id = ?", F.UMAMI_BROKEN_WEBSITE, sid)
    db.many("INSERT INTO umami_daily VALUES (?,?,?,?,?,?,?)", [(sid, *r) for r in span(55, 0, 10)])
    r = ready.get(URL)
    assert r.status_code == 200, r.text
    body = r.json()
    broken, acme = sites_by_domain(body)["broken.test"], sites_by_domain(body)[F.DOMAIN]
    assert broken["error"].startswith("待办暂时算不出来") and "HTTP 500" in broken["error"]
    assert broken["todo_count"] == 0 and broken["visits"]["current"] == 280  # 卡片照样来自本地库
    assert broken["status"]["key"] == "flat"
    assert not todos_of(body, "broken.test")
    assert acme["error"] is None and acme["todo_count"] == len(todos_of(body, F.DOMAIN)) > 0
