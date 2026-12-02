# ============================================================================
#  sync.umami —— Umami 按 UTC 日聚合落库（契约见 docs/umami-growth-plan.md）
#
#    每天    stats            → umami_daily       站点总量
#            expanded × DIMS  → umami_dim         每维度每个值的五个数
#            event_props
#              → values       → umami_event_prop  只要字符串 / 布尔属性
#
#  首次从 daterange.startDate 回填到今天；之后从「库里最后一天」与「今天-2」中较早者
#  重拉到今天——正常就是最近 3 天，中途失败或停机多日则自动接着补，不留空洞。
#  一天一个事务：先删当天三张表，再插。所有调用带 hostname，同一天内并发 ≤ 4。
# ============================================================================
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import partial

from app.core.clients import Clients
from app.core.sync.google import retrying
from app.db import DB
from app.db import UMAMI_DIMS as DIMS
from app.upstream.umami import Umami, day_ms

NUMS = ("pageviews", "visitors", "visits", "bounces", "totaltime")
TABLES = ("umami_daily", "umami_dim", "umami_event_prop")
LIMIT = 500  # 每个维度每天最多取多少个值；取满即视为被截断
REFRESH_DAYS = 3
CONCURRENCY = 4
TEXT_TYPES = (1, 3)  # event-data 的 dataType：1 字符串、3 布尔；2 数字、4 日期不存


# ---------------------------------------------------------------- 取数口
class _Source:
    """一个站点的 Umami：统一补 website id 与 hostname，限流 + 重试。"""

    def __init__(self, umami: Umami, wid: str, host: str):
        self.u, self.wid, self.host = umami, wid, host
        self.gate = asyncio.Semaphore(CONCURRENCY)

    async def get(self, method: str, *args):
        fn = partial(getattr(self.u, method), self.wid, hostname=self.host)
        async with self.gate:
            return await retrying(fn, *args)


@dataclass
class _Day:
    totals: tuple[int, ...]
    dims: list[tuple] = field(default_factory=list)  # (dim, value, *NUMS)
    props: list[tuple] = field(default_factory=list)  # (event, prop, value, total)
    cut: list[str] = field(default_factory=list)  # 取满 LIMIT 的维度


# ---------------------------------------------------------------- 入口
async def sync_umami(db: DB, clients: Clients, site: dict) -> str:
    if not site["umami_website_id"]:
        return "未关联 Umami 网站，跳过"
    src = _Source(clients.umami(), site["umami_website_id"], site["hostname"])
    days = await _days_to_pull(db, src, site["id"])
    if not days:
        return "Umami 网站暂无数据，跳过"
    n_dims = n_props = 0
    cut: list[str] = []
    for day in days:  # 从旧到新：中途失败时，下次从库里最后一天接着补
        data = await _fetch_day(src, day)
        _store_day(db, site["id"], day, data)
        n_dims, n_props, cut = n_dims + len(data.dims), n_props + len(data.props), cut + data.cut
    return _detail(days, n_dims, n_props, cut)


def _detail(days: list[str], n_dims: int, n_props: int, cut: list[str]) -> str:
    text = f"{days[0]} ~ {days[-1]}：{len(days)} 天，{n_dims} 行维度，{n_props} 行事件属性"
    if cut:
        text += "，被截断：" + "、".join(cut[:5]) + ("…" if len(cut) > 5 else "")
    return text


# ---------------------------------------------------------------- 拉哪些天
async def _days_to_pull(db: DB, src: _Source, sid: int) -> list[str]:
    today = datetime.now(UTC).date()
    last = db.one("SELECT MAX(date) AS d FROM umami_daily WHERE site_id = ?", sid)["d"]
    if last:
        first = min(date.fromisoformat(last), today - timedelta(days=REFRESH_DAYS - 1))
    else:
        start = (await retrying(src.u.daterange, src.wid)).get("startDate")
        if not start:
            return []
        first = _utc_day(start)
    return [str(first + timedelta(days=i)) for i in range((today - first).days + 1)]


def _utc_day(iso: str) -> date:
    t = datetime.fromisoformat(iso)
    return (t if t.tzinfo else t.replace(tzinfo=UTC)).astimezone(UTC).date()


# ---------------------------------------------------------------- 取一天
async def _fetch_day(src: _Source, day: str) -> _Day:
    win = day_ms(day)
    stats, dims, props = await asyncio.gather(
        src.get("stats", *win),
        asyncio.gather(*(src.get("expanded", dim, *win, LIMIT) for dim in DIMS)),
        _fetch_props(src, win),
    )
    data = _Day(totals=tuple(_int(stats.get(k)) for k in NUMS), props=props)
    for dim, rows in zip(DIMS, dims, strict=True):
        data.dims += [(dim, _text(r.get("name")), *(_int(r.get(k)) for k in NUMS)) for r in rows]
        if len(rows) >= LIMIT:
            data.cut.append(f"{dim}@{day}")
    data.dims = _merge(data.dims, 2)
    return data


async def _fetch_props(src: _Source, win: tuple[int, int]) -> list[tuple]:
    listed = await src.get("event_props", *win)
    wanted = (p for p in listed if int(p.get("dataType") or 0) in TEXT_TYPES)
    pairs = list(
        dict.fromkeys((p["eventName"], p["propertyName"]) for p in wanted)
    )  # 同一属性可能多种 dataType
    values = await asyncio.gather(*(src.get("event_values", ev, prop, *win) for ev, prop in pairs))
    rows = [
        (ev, prop, _text(v.get("value")), _int(v.get("total")))
        for (ev, prop), vs in zip(pairs, values, strict=True)
        for v in vs
    ]
    return _merge(rows, 3)


# ---------------------------------------------------------------- 落一天
def _store_day(db: DB, sid: int, day: str, data: _Day) -> None:
    with db.conn() as c:
        for table in TABLES:
            c.execute(f"DELETE FROM {table} WHERE site_id = ? AND date = ?", (sid, day))
        c.execute("INSERT INTO umami_daily VALUES (?, ?, ?, ?, ?, ?, ?)", (sid, day, *data.totals))
        c.executemany(
            "INSERT INTO umami_dim VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [(sid, day, *r) for r in data.dims]
        )
        c.executemany(
            "INSERT INTO umami_event_prop VALUES (?, ?, ?, ?, ?, ?)", [(sid, day, *r) for r in data.props]
        )


# ---------------------------------------------------------------- 清洗
def _int(x) -> int:
    """上游数字可能是字符串（"123" / "1.0"）或 null。"""
    return int(float(x)) if x not in (None, "") else 0


def _text(x) -> str:
    """值统一成字符串：布尔存 "true"/"false"，null 存空串。"""
    if isinstance(x, bool):
        return "true" if x else "false"
    return "" if x is None else str(x)


def _merge(rows: list[tuple], width: int) -> list[tuple]:
    """前 width 列相同的行（如 null 与 "" 都成了 ""）数字相加，避免撞主键。"""
    out: dict[tuple, list[int]] = {}
    for r in rows:
        acc = out.get(r[:width], [0] * (len(r) - width))
        out[r[:width]] = [a + b for a, b in zip(acc, r[width:], strict=True)]
    return [(*k, *v) for k, v in out.items()]
