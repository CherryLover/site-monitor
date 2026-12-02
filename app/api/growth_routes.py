# ============================================================================
#  growth_routes —— 增长数据接口（浏览器会话或 Bearer Token）
#
#  只读本地库，不碰上游：Umami 数据由 sync.umami 每天落库。
#  形状契约见 docs/umami-growth-plan.md；口径全部在 core/report/growth.py。
# ============================================================================
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.api.site_routes import get_site
from app.auth.deps import require_principal
from app.core.report import RANGES, growth
from app.db import UMAMI_DIMS

router = APIRouter(prefix="/api/v1/sites/{domain}/growth", dependencies=[Depends(require_principal)])
RangeQ = Query("28d", pattern=f"^({'|'.join(RANGES)})$")


def ctx(request: Request, domain: str):
    db = request.app.state.db
    return db, get_site(db, domain)


@router.get("/overview")
async def overview(domain: str, request: Request, range: str = RangeQ):
    """总量环比、逐日、渠道归因、AI 来源、事件环比。"""
    return growth.overview(*ctx(request, domain), range)


@router.get("/dims/{dim}")
async def dims(
    domain: str, dim: str, request: Request, range: str = RangeQ, limit: int = Query(50, ge=1, le=500)
):
    """单个维度的排行 + 涨跌榜。dim ∈ UMAMI_DIMS。"""
    if dim not in UMAMI_DIMS:
        raise HTTPException(422, f"未知维度 {dim}，可选：{' / '.join(UMAMI_DIMS)}")
    return growth.dims(*ctx(request, domain), dim, range, limit)


@router.get("/funnel")
async def funnel(domain: str, request: Request, range: str = RangeQ, limit: int = Query(50, ge=1, le=500)):
    """GSC 展示/点击 → Umami 入口访问 → 漏斗事件，按 URL 路径对齐。"""
    return growth.funnel(*ctx(request, domain), range, limit)


@router.get("/markets")
async def markets(domain: str, request: Request, range: str = RangeQ):
    """国家（Umami alpha-2 ↔ GSC alpha-3 合并为 alpha-2）与语言。"""
    return growth.markets(*ctx(request, domain), range)


@router.get("/events/{event}")
async def event(domain: str, event: str, request: Request, range: str = RangeQ):
    """单个事件的逐日次数与字符串/布尔属性分布（current vs previous）。"""
    return growth.event_detail(*ctx(request, domain), event, range)
