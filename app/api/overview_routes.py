# ============================================================================
#  overview_routes —— 首页「总览」：所有站点一次取齐（浏览器会话或 Bearer Token）
#
#  口径全部在 core/report/overview.py；这里只做鉴权与参数校验。
# ============================================================================
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from app.auth.deps import require_principal
from app.core.report import RANGES, overview

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_principal)])
RangeQ = Query("28d", pattern=f"^({'|'.join(RANGES)})$")


@router.get("/overview")
async def get_overview(request: Request, range: str = RangeQ):
    """每站卡片 + 跨站待办（按优先级）+ 观察中 + AI 来源 + 数据新鲜度。"""
    st = request.app.state
    return await overview.build(st.db, st.clients, range)
