# ============================================================================
#  test_umami_sync —— Umami 按 UTC 日落库：回填、刷新、幂等、属性类型、截断、清理
# ============================================================================
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from app.core.sync import umami as umami_sync
from app.core.sync.report import span
from tests.fakes import upstream as F

S = f"/api/v1/sites/{F.DOMAIN}"
TABLES = umami_sync.TABLES
DIM_ROWS_PER_DAY = sum(len(F.UMAMI_DIMS[d]) for d in umami_sync.DIMS)
PROP_ROWS_PER_DAY = 6  # error_code 2 + format 2 + is_retry 2；size_kb 是数字不存


def utc_days_ago(n: int) -> str:
    return str(datetime.now(UTC).date() - timedelta(days=n))


def site_row(client, domain: str = F.DOMAIN) -> dict:
    return client.app.state.db.one("SELECT * FROM sites WHERE domain = ?", domain)


def run_umami(client, domain: str = F.DOMAIN) -> dict:
    app = client.app
    return client.portal.call(app.state.scheduler.run, site_row(client, domain), "umami")


def drain(client) -> None:
    app = client.app

    async def wait():
        while app.state.tasks:
            await asyncio.gather(*list(app.state.tasks))

    client.portal.call(wait)


def count(db, table: str) -> int:
    return db.one(f"SELECT COUNT(*) AS n FROM {table}")["n"]


# ---------------------------------------------------------------- 回填
def test_first_sync_backfills_from_daterange(ready):
    db = ready.app.state.db
    days = [r["date"] for r in db.all("SELECT date FROM umami_daily ORDER BY date")]
    assert days == [utc_days_ago(n) for n in range(F.UMAMI_BACKFILL_DAYS, -1, -1)]
    n = len(days)
    assert count(db, "umami_dim") == n * DIM_ROWS_PER_DAY
    assert count(db, "umami_event_prop") == n * PROP_ROWS_PER_DAY
    job = next(j for j in ready.get(f"{S}/jobs").json() if j["kind"] == "umami")
    assert job["ok"] and job["detail"] == (
        f"{span(days[0], days[-1])} · {n} 天 · {n * DIM_ROWS_PER_DAY} 行维度 · {n * PROP_ROWS_PER_DAY} 行事件属性"
    )


def test_numbers_are_ints_and_page_dims_have_no_engagement(ready):
    db, today = ready.app.state.db, utc_days_ago(0)
    daily = db.one("SELECT * FROM umami_daily WHERE date = ?", today)
    assert {k: daily[k] for k in F.UMAMI_DAY} == F.UMAMI_DAY
    q = "SELECT * FROM umami_dim WHERE date = ? AND dim = ? AND value = ?"
    home = db.one(q, today, "path", "/")
    assert (home["pageviews"], home["bounces"], home["totaltime"]) == (60, 0, 0)  # 上游给的是字符串
    us = db.one(q, today, "country", "US")
    assert (us["visits"], us["bounces"], us["totaltime"]) == (35, 17, 2100)
    # AI 来源数据在库里，增长层才找得到
    assert db.one(q, today, "referrer", "chatgpt.com")["visits"] == 5
    assert db.one(q, today, "query", "utm_source=chatgpt.com")["visits"] == 4


def test_string_and_bool_props_stored_numeric_skipped(ready):
    db, today = ready.app.state.db, utc_days_ago(0)
    rows = db.all("SELECT event, prop, value, total FROM umami_event_prop WHERE date = ?", today)
    got = {(r["event"], r["prop"], r["value"]): r["total"] for r in rows}
    assert got == {
        ("convert_fail", "error_code", "unknown"): 7,
        ("convert_fail", "error_code", "1007"): 2,
        ("upload", "format", "docx"): 20,  # 两种 dataType 各列一次，只取一次值，不翻倍
        ("upload", "format", "pdf"): 8,
        ("download", "is_retry", "true"): 4,
        ("download", "is_retry", "false"): 16,
    }


# ---------------------------------------------------------------- 刷新
def test_refresh_pulls_last_three_days_and_is_idempotent(ready):
    db = ready.app.state.db
    before = {t: count(db, t) for t in TABLES}
    db.run("UPDATE umami_daily SET pageviews = -1")
    r = run_umami(ready)
    assert r["ok"] and r["detail"].startswith(f"{span(utc_days_ago(2), utc_days_ago(0))} · 3 天")
    assert {t: count(db, t) for t in TABLES} == before
    pv = {r["date"]: r["pageviews"] for r in db.all("SELECT date, pageviews FROM umami_daily")}
    assert [d for d, v in pv.items() if v == -1] == [utc_days_ago(4), utc_days_ago(3)]


def test_refresh_resumes_after_gap(ready):
    db = ready.app.state.db
    db.run("DELETE FROM umami_daily WHERE date > ?", utc_days_ago(4))  # 像是停机了几天
    r = run_umami(ready)
    assert r["ok"] and r["detail"].startswith(f"{span(utc_days_ago(4), utc_days_ago(0))} · 5 天")
    assert db.one("SELECT COUNT(*) AS n FROM umami_daily")["n"] == 5


def test_truncation_noted(ready, monkeypatch):
    monkeypatch.setattr(umami_sync, "LIMIT", 3)
    r = run_umami(ready)
    assert r["ok"] and r["detail"].endswith("处截断")
    assert any(w.startswith(f"path 在 {utc_days_ago(2)[5:]}") for w in r["report"]["warnings"])
    n = ready.app.state.db.one(
        "SELECT COUNT(*) AS n FROM umami_dim WHERE date = ? AND dim = 'path'", utc_days_ago(0)
    )["n"]
    assert n == 3


# ---------------------------------------------------------------- 边界
def test_site_without_umami_is_skipped(ready):
    assert ready.post("/api/v1/sites", json={"domain": "c.acme.test"}).status_code == 201
    drain(ready)
    job = next(j for j in ready.get("/api/v1/sites/c.acme.test/jobs").json() if j["kind"] == "umami")
    assert job["ok"] and job["detail"] == "未关联 Umami 网站，跳过"
    sid = site_row(ready, "c.acme.test")["id"]
    assert not ready.app.state.db.one("SELECT 1 AS x FROM umami_daily WHERE site_id = ?", sid)


def test_delete_site_clears_umami_tables(ready):
    db = ready.app.state.db
    assert all(count(db, t) for t in TABLES)
    assert ready.delete(S).status_code == 204
    assert [count(db, t) for t in TABLES] == [0, 0, 0]


def test_manual_sync_accepts_umami(ready):
    r = ready.post(f"{S}/sync?kind=umami")
    assert r.status_code == 202 and r.json() == {"started": ["umami"]}
    drain(ready)
    assert "umami" in ready.get(S).json()["jobs"]
    bad = ready.post(f"{S}/sync?kind=nope")
    assert bad.status_code == 422 and "umami" in bad.json()["detail"]
