# ============================================================================
#  sync —— 把上游数据落到本地；本文件只是作业外壳与注册表
#
#    gsc          gsc.py     每天：重拉最近 5 天；首次 16 个月
#    inspections  google.py  每周：sitemap 里每个 URL 的收录状态
#    pagespeed    google.py  每周：首页 + 展示最多的 3 个页面 × 手机/桌面
#    umami        umami.py   每天：按 UTC 日的站点总量 / 维度 / 事件属性；首次回填全部历史
#
#  每次运行记录到 jobs 表，失败不抛出，页面和 API 通过 jobs 看到原因。
# ============================================================================
from __future__ import annotations

from app.core.clients import Clients, NotConfigured
from app.core.sync import google, gsc, umami
from app.db import DB, now_iso
from app.upstream import UpstreamError

JOBS = {
    "gsc": gsc.sync_gsc,
    "inspections": google.sync_inspections,
    "pagespeed": google.sync_pagespeed,
    "umami": umami.sync_umami,
}


async def run_job(db: DB, clients: Clients, kind: str, site: dict) -> dict:
    job_id = db.run(
        "INSERT INTO jobs (site_id, kind, started_at) VALUES (?, ?, ?)", site["id"], kind, now_iso()
    )
    try:
        detail = await JOBS[kind](db, clients, site)
        ok = True
    except NotConfigured as e:
        db.run("UPDATE jobs SET finished_at = ?, ok = 0, detail = ? WHERE id = ?", now_iso(), str(e), job_id)
        raise
    except UpstreamError as e:
        detail, ok = e.message, False
    except Exception as e:  # noqa: BLE001 —— 作业失败要记录下来，而不是让调度器崩掉
        detail, ok = f"{e.__class__.__name__}: {e}", False
    db.run(
        "UPDATE jobs SET finished_at = ?, ok = ?, detail = ? WHERE id = ?",
        now_iso(),
        int(ok),
        str(detail),
        job_id,
    )
    return {"kind": kind, "ok": ok, "detail": detail}


def last_ok(db: DB, site_id: int, kind: str) -> str | None:
    row = db.one(
        "SELECT MAX(finished_at) AS t FROM jobs WHERE site_id = ? AND kind = ? AND ok = 1", site_id, kind
    )
    return row["t"] if row else None
