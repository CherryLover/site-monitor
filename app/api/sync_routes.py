# ============================================================================
#  sync_routes —— 同步记录：每一次从 Umami / Google 拉数据的运行（会话或 Token）
#
#    GET /sync/runs        列表，新的在前；site / kind / status 过滤，before=<id> 翻页
#    GET /sync/runs/{id}   单次运行 + report（结构见 core/sync/report.py；旧记录用 detail 补一份）
#    GET /sync/sources     两个上游：地址、最近一次成功、周期（由调度器 PERIODS 推出）
#
#  时间一律 UTC ISO，页面自己换成本地时区。
# ============================================================================
from __future__ import annotations

import json
from datetime import datetime, timedelta
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.api.site_routes import KINDS, get_site
from app.auth.deps import require_principal
from app.core import secrets as S
from app.core.scheduler import PERIODS
from app.db import DB

router = APIRouter(prefix="/api/v1/sync", dependencies=[Depends(require_principal)])
STATUS = {"ok": 1, "fail": 0}
KIND_LABELS = {"gsc": "搜索", "inspections": "巡检", "pagespeed": "性能", "umami": "Umami"}
SOURCES = (  # (source, label, 该上游负责的作业)
    ("umami", "Umami", ("umami",)),
    ("google", "Google", ("gsc", "inspections", "pagespeed")),
)
RUN_COLUMNS = (
    "SELECT j.id, s.domain AS site, j.kind, j.started_at, j.finished_at, j.ok, j.trigger, "
    "COALESCE(json_extract(j.report, '$.summary'), j.detail) AS summary, j.detail, j.report "
    "FROM jobs j LEFT JOIN sites s ON s.id = j.site_id"
)


# ---------------------------------------------------------------- 行 → JSON
def _seconds(start: str, end: str | None) -> int | None:
    parse = lambda t: datetime.fromisoformat(t.replace("Z", "+00:00"))  # noqa: E731
    return int((parse(end) - parse(start)).total_seconds()) if end else None


def _run(row: dict) -> dict:
    keep = ("id", "site", "kind", "started_at", "finished_at", "trigger", "summary")
    return {
        **{k: row[k] for k in keep},
        "duration_s": _seconds(row["started_at"], row["finished_at"]),
        "ok": None if row["ok"] is None else bool(row["ok"]),
    }


def _report(row: dict) -> dict:
    """新记录直接解析；上线前的旧记录只有 detail，补一份同形状的空壳。"""
    if row["report"]:
        return json.loads(row["report"])
    legacy = {"summary": row["detail"] or "", "mode": None, "scope": "", "range": None}
    failed = {"error": row["detail"]} if row["ok"] == 0 else {}
    return {**legacy, "stats": [], "warnings": [], "tables": [], **failed}


# ---------------------------------------------------------------- 路由
@router.get("/runs")
async def list_runs(
    request: Request,
    site: str | None = None,
    kind: str | None = Query(None, pattern=f"^({'|'.join(KINDS)})$"),
    status: str | None = Query(None, pattern="^(ok|fail)$"),
    before: int | None = None,
    limit: int = Query(50, ge=1, le=200),
):
    db: DB = request.app.state.db
    filters = (
        ("s.domain = ?", get_site(db, site)["domain"] if site else None),
        ("j.kind = ?", kind),
        ("j.ok = ?", STATUS.get(status or "")),
        ("j.id < ?", before),
    )
    active = [(sql, v) for sql, v in filters if v is not None]
    where = " WHERE " + " AND ".join(sql for sql, _ in active) if active else ""
    rows = db.all(f"{RUN_COLUMNS}{where} ORDER BY j.id DESC LIMIT ?", *(v for _, v in active), limit)
    return {"runs": [_run(r) for r in rows], "next_before": rows[-1]["id"] if len(rows) == limit else None}


@router.get("/runs/{run_id}")
async def run_detail(run_id: int, request: Request):
    row = request.app.state.db.one(f"{RUN_COLUMNS} WHERE j.id = ?", run_id)
    if not row:
        raise HTTPException(404, f"没有同步记录 {run_id}")
    return {**_run(row), "report": _report(row)}


@router.get("/sources")
async def sources(request: Request):
    db: DB = request.app.state.db
    hosts = {"umami": urlparse(request.app.state.secrets.get(S.UMAMI_URL) or "").hostname}
    hosts["google"] = "Search Console · PageSpeed"
    return [
        {
            "source": src,
            "label": label,
            "host": hosts[src],
            "last_ok": _last_ok(db, kinds),
            "cadence": cadence(kinds),
            "kinds": list(kinds),
        }
        for src, label, kinds in SOURCES
    ]


# ---------------------------------------------------------------- 上游概况
def _last_ok(db: DB, kinds: tuple[str, ...]) -> str | None:
    marks = ", ".join("?" * len(kinds))
    row = db.one(f"SELECT MAX(finished_at) AS t FROM jobs WHERE ok = 1 AND kind IN ({marks})", *kinds)
    return row["t"] if row else None


def every(period: timedelta) -> str:
    """调度周期 → 人话：每 20 小时 / 每天 / 每周 / 每 3 天。"""
    hours = int(period.total_seconds() // 3600)
    named = {24: "每天", 168: "每周"}
    return named.get(hours) or (f"每 {hours} 小时" if hours < 24 else f"每 {hours // 24} 天")


def cadence(kinds: tuple[str, ...]) -> str:
    """单个作业直接给周期；多个作业按周期分组：「搜索每 20 小时，巡检、性能每周」。"""
    if len(kinds) == 1:
        return every(PERIODS[kinds[0]])
    groups: dict[str, list[str]] = {}
    for k in kinds:
        groups.setdefault(every(PERIODS[k]), []).append(KIND_LABELS[k])
    return "，".join(f"{'、'.join(names)}{when}" for when, names in groups.items())
