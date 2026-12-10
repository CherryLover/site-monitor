# ============================================================================
#  sync —— 把上游数据落到本地；本文件只是作业外壳与注册表
#
#    gsc          gsc.py     每天：重拉最近 5 天；首次 16 个月
#    inspections  google.py  每周：sitemap 里每个 URL 的收录状态
#    pagespeed    google.py  每周：首页 + 展示最多的 3 个页面 × 手机/桌面
#    umami        umami.py   每天：按 UTC 日的站点总量 / 维度 / 事件属性；首次回填全部历史
#    report       report.py  每次运行的结构化记录：形状 + 公用拼装（每个同步函数都返回它）
#
#  每次运行记录到 jobs 表：detail 是一行摘要，report 是结构化记录（见 report.py），
#  trigger 区分 auto（调度器）与 manual（手动触发）。失败不抛出，页面和 API 通过 jobs 看到原因。
#  jobs 只保留 90 天：每次开跑前顺手删掉更早的记录。
# ============================================================================
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from app.core.clients import Clients, NotConfigured
from app.core.sync import google, gsc, report, umami
from app.db import DB, now_iso
from app.upstream import UpstreamError

JOBS = {
    "gsc": gsc.sync_gsc,
    "inspections": google.sync_inspections,
    "pagespeed": google.sync_pagespeed,
    "umami": umami.sync_umami,
}
KEEP_DAYS = 90


async def run_job(db: DB, clients: Clients, kind: str, site: dict, trigger: str = "auto") -> dict:
    prune_jobs(db)
    job_id = db.run(
        "INSERT INTO jobs (site_id, kind, started_at, trigger) VALUES (?, ?, ?, ?)",
        site["id"],
        kind,
        now_iso(),
        trigger,
    )
    plan: dict = {}  # 同步函数开工前写入 scope / range，失败记录用得上
    try:
        rep = await JOBS[kind](db, clients, site, plan)
    except NotConfigured as e:
        _finish(db, job_id, str(e), report.failure(str(e), plan))
        raise
    except UpstreamError as e:
        rep = report.failure(e.message, plan)
    except Exception as e:  # noqa: BLE001 —— 作业失败要记录下来，而不是让调度器崩掉
        rep = report.failure(f"{e.__class__.__name__}: {e}", plan)
    ok = "error" not in rep
    _finish(db, job_id, rep["summary"] if ok else rep["error"], rep)
    return {"kind": kind, "ok": ok, "detail": rep["summary"], "report": rep}


def _finish(db: DB, job_id: int, detail: str, rep: report.Report) -> None:
    """失败时 detail 存原始错误（页面自己会加「失败：」），report.summary 带前缀。"""
    db.run(
        "UPDATE jobs SET finished_at = ?, ok = ?, detail = ?, report = ? WHERE id = ?",
        now_iso(),
        int("error" not in rep),
        detail,
        json.dumps(rep, ensure_ascii=False),
        job_id,
    )


def prune_jobs(db: DB) -> None:
    cutoff = (datetime.now(UTC) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.run("DELETE FROM jobs WHERE started_at < ?", cutoff)


def last_ok(db: DB, site_id: int, kind: str) -> str | None:
    row = db.one(
        "SELECT MAX(finished_at) AS t FROM jobs WHERE site_id = ? AND kind = ? AND ok = 1", site_id, kind
    )
    return row["t"] if row else None
