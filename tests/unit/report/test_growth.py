# 增长口径（core/report/growth.py）与 /growth 接口：库里先清空再塞确定的数，逐项核对算术
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.fakes import upstream as F

G = f"/api/v1/sites/{F.DOMAIN}/growth"
THROUGH = "2026-06-28"
CUR = [f"2026-06-{d}" for d in range(22, 29)]  # 7d 当前窗口
PREV = [f"2026-06-{d}" for d in range(15, 22)]  # 紧邻的上一个 7 天
UMAMI = ("umami_daily", "umami_dim", "umami_event_prop")
GSC = ("gsc_daily", "gsc_rows", "gsc_country")


# ---------------------------------------------------------------- 种子数据
def dim_row(day: str, dim: str, value: str, visits: int, pv: int | None = None) -> tuple:
    return (day, dim, value, pv if pv is not None else visits, visits, visits, 0, 0)


DAILY = [(d, 20, 8, 10, 4, 600) for d in CUR if d != "2026-06-25"]  # 当前窗口缺一天 → 补 0
DAILY += [(d, 10, 4, 5, 1, 300) for d in PREV]
DIMS = [
    dim_row(THROUGH, "channel", "organicSearch", 40),
    dim_row(THROUGH, "channel", "direct", 15),
    dim_row(THROUGH, "channel", "referral", 5),
    dim_row("2026-06-21", "channel", "organicSearch", 20),
    dim_row("2026-06-21", "channel", "direct", 10),
    dim_row("2026-06-21", "channel", "email", 5),
    dim_row(THROUGH, "referrer", "chatgpt.com", 6),
    dim_row(THROUGH, "referrer", "google.com", 30),
    dim_row(THROUGH, "query", "utm_source=chatgpt.com", 4),
    dim_row(THROUGH, "query", "utm_source=perplexity", 3),
    dim_row("2026-06-21", "referrer", "chatgpt.com", 2),
    (THROUGH, "country", "US", 30, 25, 30, 10, 900),
    (THROUGH, "country", "DE", 10, 8, 10, 2, 200),
    dim_row("2026-06-21", "country", "US", 20),
    dim_row(THROUGH, "language", "en-US", 30),
    dim_row(THROUGH, "language", "de-DE", 10),
    dim_row(THROUGH, "entry", "/", 20),
    dim_row(THROUGH, "entry", "/guides/", 5),
    dim_row(THROUGH, "path", "/", 50),
    dim_row(THROUGH, "event", "upload", 9, pv=30),
    dim_row("2026-06-27", "event", "upload", 4, pv=10),
    dim_row(THROUGH, "event", "download", 6, pv=12),
    dim_row("2026-06-21", "event", "upload", 8, pv=20),
    dim_row("2026-06-21", "event", "signup", 3, pv=3),
]
PROPS = [
    (THROUGH, "upload", "format", "pdf", 25),
    (THROUGH, "upload", "format", "docx", 15),
    (THROUGH, "upload", "ok", "true", 38),
    ("2026-06-21", "upload", "format", "pdf", 20),
    ("2026-06-21", "upload", "format", "xlsx", 5),
]
GSC_ROWS = [  # (date, query, page, clicks, impressions)
    (THROUGH, "acme", "https://acme.test/", 20, 100),
    (THROUGH, "acme app", "https://www.acme.test/", 5, 50),  # 另一个主机名 → 同一路径合并
    (THROUGH, "guide", "https://acme.test/guides/", 4, 40),
    (THROUGH, "guide", "https://acme.test/guides", 1, 10),  # 结尾斜杠不动 → 单独一行
    ("2026-06-21", "acme", "https://acme.test/", 99, 999),  # 上一窗口，不进漏斗
]
GSC_COUNTRY = [  # (date, query, country, clicks, impressions)
    (THROUGH, "acme", "usa", 6, 60),
    (THROUGH, "guide", "usa", 4, 40),
    (THROUGH, "guide", "jpn", 2, 50),
]


@pytest.fixture
def seeded(ready):
    db = ready.app.state.db
    sid = db.one("SELECT id FROM sites WHERE domain = ?", F.DOMAIN)["id"]
    for t in UMAMI + GSC:
        db.run(f"DELETE FROM {t} WHERE site_id = ?", sid)
    db.many("INSERT INTO umami_daily VALUES (?,?,?,?,?,?,?)", [(sid, *r) for r in DAILY])
    db.many("INSERT INTO umami_dim VALUES (?,?,?,?,?,?,?,?,?)", [(sid, *r) for r in DIMS])
    db.many("INSERT INTO umami_event_prop VALUES (?,?,?,?,?,?)", [(sid, *r) for r in PROPS])
    db.many("INSERT INTO gsc_rows VALUES (?,?,?,?,?,?,1.0)", [(sid, *r) for r in GSC_ROWS])
    db.many("INSERT INTO gsc_country VALUES (?,?,?,?,?,?,1.0)", [(sid, *r) for r in GSC_COUNTRY])
    db.run("INSERT INTO gsc_daily VALUES (?, ?, 40, 300, 5.0)", sid, THROUGH)
    return ready


def get(client, path: str):
    r = client.get(f"{G}/{path}")
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- overview
def test_overview_totals_and_daily(seeded):
    o = get(seeded, "overview?range=7d")
    assert (o["range"], o["through"], o["tz"]) == ("7d", THROUGH, "UTC")
    cur, prev = o["totals"]["current"], o["totals"]["previous"]
    assert (cur["visits"], cur["pageviews"], cur["bounces"], cur["totaltime"]) == (60, 120, 24, 3600)
    assert (prev["visits"], prev["pageviews"]) == (35, 70)
    assert cur["bounce_rate"] == 0.4 and cur["avg_time"] == 60.0
    assert o["totals"]["change_pct"] == {"pageviews": 71.4, "visitors": 71.4, "visits": 71.4}
    assert [d["date"] for d in o["daily"]] == CUR
    assert next(d for d in o["daily"] if d["date"] == "2026-06-25")["visits"] == 0


def test_overview_previous_zero_is_null(seeded):
    o = get(seeded, "overview?range=90d")  # 上一个 90 天窗口没有任何数据
    assert o["totals"]["change_pct"] == {"pageviews": None, "visitors": None, "visits": None}
    assert o["totals"]["previous"]["bounce_rate"] is None


def test_attribution_share_of_growth(seeded):
    att = {a["channel"]: a for a in get(seeded, "overview?range=7d")["attribution"]}
    assert att["organicSearch"] == {
        "channel": "organicSearch",
        "current": 40,
        "previous": 20,
        "delta": 20,
        "share_of_growth": 0.8,
    }
    assert att["referral"]["share_of_growth"] == 0.2 and att["email"]["share_of_growth"] == -0.2
    assert sum(a["delta"] for a in att.values()) == 25


def test_ai_sources_from_referrer_and_query(seeded):
    ai = get(seeded, "overview?range=7d")["ai"]
    # chatgpt：referrer 6 与 query 4 是同一批访问的两个侧面，取较大值；perplexity 只在 query 里
    assert ai == {
        "current": 9,
        "previous": 2,
        "sources": [{"name": "chatgpt", "visits": 6}, {"name": "perplexity", "visits": 3}],
    }


def test_overview_events_change(seeded):
    ev = {e["event"]: e for e in get(seeded, "overview?range=7d")["events"]}
    assert ev["upload"] == {
        "event": "upload",
        "current": 40,
        "previous": 20,
        "change_pct": 100.0,
        "failure": False,
    }
    assert ev["download"]["change_pct"] is None and ev["signup"]["change_pct"] == -100.0


def test_window_ends_at_last_complete_utc_day(seeded):
    """今天没过完：无数据、或数据已到今天时，through 都是昨天（UTC）。"""
    db = seeded.app.state.db
    sid = db.one("SELECT id FROM sites")["id"]
    yesterday = str(datetime.now(UTC).date() - timedelta(days=1))
    db.run("DELETE FROM umami_daily")
    o = get(seeded, "overview?range=7d")
    assert o["through"] == yesterday and len(o["daily"]) == 7
    assert o["totals"]["current"]["visits"] == 0
    db.run("INSERT INTO umami_daily VALUES (?, ?, 1, 1, 1, 0, 0)", sid, str(datetime.now(UTC).date()))
    assert get(seeded, "overview?range=7d")["through"] == yesterday


# ---------------------------------------------------------------- dims
def test_dims_session_engagement_and_movers(seeded):
    d = get(seeded, "dims/channel?range=7d")
    assert d["dim"] == "channel" and d["engagement"] is True
    assert [r["value"] for r in d["rows"]] == ["organicSearch", "direct", "referral", "email"]
    referral = d["rows"][2]
    assert referral["delta"] == 5 and referral["change_pct"] is None
    assert d["rows"][0]["change_pct"] == 100.0
    assert d["movers"]["up"][0] == {"value": "organicSearch", "delta": 20}
    assert d["movers"]["down"] == [{"value": "email", "delta": -5}]


def test_dims_page_type_has_no_engagement(seeded):
    d = get(seeded, "dims/path?range=7d&limit=1")
    assert d["engagement"] is False and len(d["rows"]) == 1
    assert d["rows"][0]["current"] == {
        "pageviews": 50,
        "visitors": 50,
        "visits": 50,
        "bounces": 0,
        "totaltime": 0,
    }


def test_unknown_dim_is_422(seeded):
    assert seeded.get(f"{G}/dims/city").status_code == 422
    assert seeded.get(f"{G}/dims/path?range=1y").status_code == 422


def test_unknown_site_is_404(seeded):
    assert seeded.get("/api/v1/sites/nope.test/growth/overview").status_code == 404


# ---------------------------------------------------------------- funnel
def test_funnel_joins_gsc_page_path_with_entry(seeded):
    f = get(seeded, "funnel?range=7d")
    pages = {p["path"]: p for p in f["pages"]}
    assert list(pages) == ["/", "/guides/", "/guides"]
    assert pages["/"] == {
        "path": "/",
        "impressions": 150,
        "clicks": 25,
        "ctr": 0.1667,
        "entry_visits": 20,
        "click_to_visit": 0.8,
    }
    assert pages["/guides/"]["entry_visits"] == 5 and pages["/guides"]["entry_visits"] == 0
    assert f["site"] == {
        "impressions": 300,
        "clicks": 40,
        "visits": 60,
        "events": {"upload": 40, "download": 12},
    }


def test_funnel_uses_configured_events(seeded):
    seeded.app.state.db.run(
        "UPDATE sites SET funnel_events = ? WHERE domain = ?", '["download", "nope"]', F.DOMAIN
    )
    assert get(seeded, "funnel?range=7d")["site"]["events"] == {"download": 12, "nope": 0}


# ---------------------------------------------------------------- markets
def test_markets_align_alpha2_and_alpha3(seeded):
    m = get(seeded, "markets?range=7d")
    assert m["countries"] == [
        {"country": "US", "visitors": 25, "visits": 30, "impressions": 100, "clicks": 10},
        {"country": "DE", "visitors": 8, "visits": 10, "impressions": 0, "clicks": 0},
        {"country": "JP", "visitors": 0, "visits": 0, "impressions": 50, "clicks": 2},
    ]
    assert m["languages"] == [
        {"language": "en-US", "visitors": 30, "visits": 30},
        {"language": "de-DE", "visitors": 10, "visits": 10},
    ]


# ---------------------------------------------------------------- events
def test_event_daily_and_props(seeded):
    e = get(seeded, "events/upload?range=7d")
    assert e["event"] == "upload" and [d["date"] for d in e["daily"]] == CUR
    assert {d["date"]: d["count"] for d in e["daily"]}[THROUGH] == 30 and sum(
        d["count"] for d in e["daily"]
    ) == 40
    assert e["props"]["format"] == [
        {"value": "pdf", "current": 25, "previous": 20},
        {"value": "docx", "current": 15, "previous": 0},
        {"value": "xlsx", "current": 0, "previous": 5},
    ]
    assert e["props"]["ok"] == [{"value": "true", "current": 38, "previous": 0}]


# ---------------------------------------------------------------- 鉴权
def test_bearer_token_reads_growth(seeded):
    token = seeded.post("/api/v1/tokens", json={"name": "ai"}).json()["token"]
    seeded.cookies.clear()
    assert seeded.get(f"{G}/overview").status_code == 401
    r = seeded.get(f"{G}/markets?range=7d", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json()["countries"][0]["country"] == "US"
