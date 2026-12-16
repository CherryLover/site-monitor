# ============================================================================
#  test_sync_log —— 同步记录：每类作业的 report 形状、列表过滤与翻页、详情、
#                   旧记录兜底、auto / manual、失败记录、90 天清理、上游概况
# ============================================================================
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.core.sync import google as google_sync
from app.core.sync import umami as umami_sync
from app.upstream import UpstreamError
from tests.fakes import upstream as F
from tests.unit.sync.test_umami_sync import (
    DIM_ROWS_PER_DAY,
    PROP_ROWS_PER_DAY,
    drain,
    run_umami,
    utc_days_ago,
)

RUNS = "/api/v1/sync/runs"
REPORT_KEYS = {"summary", "mode", "scope", "range", "stats", "warnings", "tables"}


def runs(client, query: str = "") -> list[dict]:
    return client.get(f"{RUNS}?{query}").json()["runs"]


def latest(client, kind: str) -> dict:
    run = runs(client, f"kind={kind}&limit=1")[0]
    return client.get(f"{RUNS}/{run['id']}").json()


def stats(rep: dict) -> dict:
    return {s["label"]: s["value"] for s in rep["stats"]}


def iso_days_ago(n: int) -> str:
    return (datetime.now(UTC) - timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- 每类作业的 report
def test_umami_first_run_is_backfill_with_three_tables(ready):
    run = latest(ready, "umami")
    rep, n = run["report"], F.UMAMI_BACKFILL_DAYS + 1
    assert run["ok"] and run["trigger"] == "auto" and run["site"] == F.DOMAIN
    assert set(rep) >= REPORT_KEYS and rep["mode"] == "backfill" and rep["scope"].startswith("首次回填")
    assert rep["range"] == {"from": utc_days_ago(n - 1), "to": utc_days_ago(0)}
    assert stats(rep)["UTC 日"] == n and stats(rep)["维度行"] == n * DIM_ROWS_PER_DAY
    assert stats(rep)["调用 Umami"] > n
    day, dims, props = rep["tables"]
    assert day["title"] == "每一天" and day["columns"] == ["UTC 日", "浏览", "访问", "维度行", "事件属性行"]
    assert day["rows"][-1] == [utc_days_ago(0), 120, 60, DIM_ROWS_PER_DAY, PROP_ROWS_PER_DAY]
    assert dims["title"] == f"每个维度（{n} 天合计）"
    assert ["path", 4 * n, "否"] in dims["rows"]
    assert props["rows"] == [
        ["convert_fail", "error_code", 2],
        ["download", "is_retry", 2],
        ["upload", "format", 2],
    ]
    assert rep["warnings"] == []


def test_umami_refresh_is_incremental_and_flags_truncation(ready, monkeypatch):
    monkeypatch.setattr(umami_sync, "LIMIT", 3)
    rep = run_umami(ready)["report"]
    assert rep["mode"] == "incremental" and rep["scope"].startswith("增量：重拉最近 3 个 UTC 日")
    dims = {r[0]: r[2] for r in rep["tables"][1]["rows"]}
    assert dims["path"] == "是（3 天）" and dims["query"] == "否"  # 只有 2 个值，没取满
    assert any(w.startswith("path 在") and "可能被截断" in w for w in rep["warnings"])


def test_umami_without_events_warns(ready, monkeypatch):
    monkeypatch.setitem(F.UMAMI_DIMS, "event", [])
    monkeypatch.setattr(F, "UMAMI_EVENT_PROPS", [])
    rep = run_umami(ready)["report"]
    assert "没有任何自定义事件" in rep["warnings"][-1]
    assert [t["title"] for t in rep["tables"]] == ["每一天", "每个维度（3 天合计）"]


def test_gsc_first_sync_by_month_then_daily(ready):
    first = latest(ready, "gsc")["report"]
    assert first["mode"] == "backfill" and "2–3 天" in first["scope"]
    month = first["tables"][0]
    assert month["title"] == "每个月" and month["columns"][0] == "月份" and len(month["rows"]) >= 15
    assert first["summary"].endswith("行国家明细")
    ready.post(f"/api/v1/sites/{F.DOMAIN}/sync?kind=gsc")
    drain(ready)
    rep = latest(ready, "gsc")["report"]
    assert rep["mode"] == "incremental" and "最近 5 天" in rep["scope"]
    day = rep["tables"][0]
    assert day["title"] == "每一天" and day["columns"] == [
        "日期",
        "点击",
        "展示",
        "搜索词×页面",
        "搜索词×国家",
    ]
    clicks, impr = sum(q[4] for q in F.QUERIES), sum(q[2] for q in F.QUERIES) + 3
    assert day["rows"][-1][1:] == [clicks, impr, len(F.QUERIES), len(F.QUERIES)]
    assert stats(rep)["日期"] == len(day["rows"]) and stats(rep)["调用 GSC"] == 3


def test_inspections_report_lists_every_url_including_failures(ready):
    rep = latest(ready, "inspections")["report"]
    assert stats(rep) == {"URL 数": 8, "已收录": 5, "未收录": 2, "失败": 1}
    rows = {r[0]: r for r in rep["tables"][0]["rows"]}
    assert rows["/new/"][1:3] == ["URL is unknown to Google", "2026-11-01"]
    assert rows["/flaky/"][1] == "失败" and "503" in rows["/flaky/"][3]
    assert rep["warnings"] == [f"/flaky/ 巡检失败（{rows['/flaky/'][3]}），旧记录保留"]


def test_inspections_follow_sitemap_index(ready, monkeypatch):
    """GSC 登记的是索引文件：要读到下一级的页面，且清掉以前误当页面的 sitemap 记录。"""
    db = ready.app.state.db
    child = db.one("SELECT url FROM inspections LIMIT 1")["url"]  # 借一条真实记录的 site_id
    site = db.one("SELECT site_id FROM inspections WHERE url = ?", child)["site_id"]
    files = []
    real = google_sync.sitemap_urls

    async def spy(clients, s):
        urls, got = await real(clients, s)
        files.extend(got)
        for f in got:
            db.run(
                "INSERT INTO inspections (site_id, url, coverage, checked_at) VALUES (?, ?, 'x', 'x')",
                site,
                f,
            )
        return urls, got

    monkeypatch.setattr(google_sync, "sitemap_urls", spy)
    monkeypatch.setattr(F, "SITEMAP", "sitemap-index.xml")
    ready.post(f"/api/v1/sites/{F.DOMAIN}/sync?kind=inspections")
    drain(ready)
    assert stats(latest(ready, "inspections")["report"])["URL 数"] == len(F.INSPECT)
    assert [f.rsplit("/", 1)[1] for f in files] == ["sitemap-index.xml", "sitemap.xml"]
    assert not db.all("SELECT url FROM inspections WHERE url LIKE '%.xml'")


def test_inspections_warns_when_sitemap_is_tiny(ready, monkeypatch):
    monkeypatch.setattr(F, "INSPECT", {"/": "Submitted and indexed"})
    ready.post(f"/api/v1/sites/{F.DOMAIN}/sync?kind=inspections")
    drain(ready)
    assert "sitemap 里只读到 1 个 URL" in latest(ready, "inspections")["report"]["warnings"][0]


def test_pagespeed_report_rows(ready):
    rep = latest(ready, "pagespeed")["report"]
    table = rep["tables"][0]
    assert table["columns"] == ["页面", "设备", "性能", "LCP", "CLS", "TBT"]
    assert table["rows"][:2] == [
        ["/", "手机", 91, "2.7s", "0.00", "90ms"],
        ["/", "桌面", 99, "0.9s", "0.00", "90ms"],
    ]
    assert stats(rep)["页面"] == 4 and stats(rep)["测试"] == 8 and stats(rep)["最慢 LCP"] == "2.7s"


# ---------------------------------------------------------------- 列表与详情
def test_list_filters_and_pagination(ready):
    assert ready.post("/api/v1/sites", json={"domain": "c.acme.test"}).status_code == 201
    drain(ready)
    every = runs(ready)
    assert len(every) == 8 and [r["id"] for r in every] == sorted((r["id"] for r in every), reverse=True)
    assert {r["site"] for r in runs(ready, f"site={F.DOMAIN}")} == {F.DOMAIN}
    assert {r["kind"] for r in runs(ready, "kind=umami")} == {"umami"}
    assert len(runs(ready, "status=ok")) == 8 and runs(ready, "status=fail") == []
    page = ready.get(f"{RUNS}?limit=3").json()
    assert len(page["runs"]) == 3 and page["next_before"] == page["runs"][-1]["id"]
    rest = ready.get(f"{RUNS}?limit=50&before={page['next_before']}").json()
    assert len(rest["runs"]) == 5 and rest["next_before"] is None
    run = every[0]
    assert set(run) == {
        "id",
        "site",
        "kind",
        "started_at",
        "finished_at",
        "duration_s",
        "ok",
        "trigger",
        "summary",
    }
    assert run["duration_s"] >= 0 and run["started_at"].endswith("Z")


def test_list_rejects_bad_filters(ready):
    assert ready.get(f"{RUNS}?site=nope.test").status_code == 404
    assert ready.get(f"{RUNS}?kind=nope").status_code == 422
    assert ready.get(f"{RUNS}?status=maybe").status_code == 422
    assert ready.get(f"{RUNS}?limit=201").status_code == 422
    assert ready.get(f"{RUNS}/999999").status_code == 404


def test_requires_login(anon):
    assert anon.get(RUNS).status_code == 401


def test_legacy_row_without_report(ready):
    db = ready.app.state.db
    sid = db.one("SELECT id FROM sites")["id"]
    old = db.run(
        "INSERT INTO jobs (site_id, kind, started_at, finished_at, ok, detail) VALUES (?, 'gsc', ?, ?, 0, ?)",
        sid,
        iso_days_ago(1),
        iso_days_ago(1),
        "配额已用完",
    )
    assert runs(ready, "limit=1")[0]["summary"] == "配额已用完"
    run = ready.get(f"{RUNS}/{old}").json()
    assert run["ok"] is False and run["trigger"] == "auto"
    assert run["report"] == {
        "summary": "配额已用完",
        "mode": None,
        "scope": "",
        "range": None,
        "stats": [],
        "warnings": [],
        "tables": [],
        "error": "配额已用完",
    }


# ---------------------------------------------------------------- 触发方式、失败、清理
def test_manual_trigger_vs_auto(ready):
    assert {r["trigger"] for r in runs(ready)} == {"auto"}  # 新增站点后的首次同步
    ready.post(f"/api/v1/sites/{F.DOMAIN}/sync?kind=umami")
    drain(ready)
    assert runs(ready, "limit=1")[0]["trigger"] == "manual"
    run_umami(ready)  # 调度器路径
    assert runs(ready, "limit=1")[0]["trigger"] == "auto"


def test_failure_report_keeps_plan(ready, monkeypatch):
    async def boom(src, day):
        raise UpstreamError("umami", "Umami 返回 500")

    monkeypatch.setattr(umami_sync, "_fetch_day", boom)
    r = run_umami(ready)
    assert r["ok"] is False
    run = latest(ready, "umami")
    rep = run["report"]
    assert run["ok"] is False and run["summary"] == "失败：Umami 返回 500"
    assert rep["error"] == "Umami 返回 500" and rep["mode"] is None and rep["tables"] == []
    assert rep["range"] == {"from": utc_days_ago(2), "to": utc_days_ago(0)}
    assert rep["scope"].startswith("增量") and rep["scope"].endswith("下一次同步会重试。")
    assert ready.get(f"/api/v1/sites/{F.DOMAIN}/jobs").json()[0]["detail"] == "Umami 返回 500"
    assert runs(ready, "status=fail")[0]["id"] == run["id"]


def test_jobs_older_than_90_days_are_pruned(ready):
    db = ready.app.state.db
    sid = db.one("SELECT id FROM sites")["id"]
    insert = "INSERT INTO jobs (site_id, kind, started_at, ok, detail) VALUES (?, 'gsc', ?, 1, 'x')"
    stale, kept = db.run(insert, sid, iso_days_ago(91)), db.run(insert, sid, iso_days_ago(89))
    run_umami(ready)
    ids = {r["id"] for r in db.all("SELECT id FROM jobs")}
    assert stale not in ids and kept in ids


# ---------------------------------------------------------------- 上游概况
def test_sources(ready, fake):
    umami, google = ready.get("/api/v1/sync/sources").json()
    assert umami == {
        "source": "umami",
        "label": "Umami",
        "host": "127.0.0.1",
        "last_ok": umami["last_ok"],
        "cadence": "每 20 小时",
        "kinds": ["umami"],
    }
    assert umami["last_ok"].endswith("Z")
    assert google["host"] == "Search Console · PageSpeed" and google["kinds"] == [
        "gsc",
        "inspections",
        "pagespeed",
    ]
    assert google["cadence"] == "搜索每 20 小时，巡检、性能每周" and google["last_ok"]
