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
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import partial

from app.core.clients import Clients
from app.core.sync import report as R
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
        self.calls = 0  # 含重试，进记录的「调用 Umami」

    async def get(self, method: str, *args):
        fn = partial(getattr(self.u, method), self.wid, hostname=self.host)
        async with self.gate:
            return await retrying(self._counted(fn), *args)

    def _counted(self, fn):
        async def call(*args):
            self.calls += 1
            return await fn(*args)

        return call


@dataclass
class _Day:
    totals: tuple[int, ...]
    dims: list[tuple] = field(default_factory=list)  # (dim, value, *NUMS)
    props: list[tuple] = field(default_factory=list)  # (event, prop, value, total)
    cut: list[str] = field(default_factory=list)  # 当天取满 LIMIT 的维度


@dataclass
class _Tally:
    """整次运行的小账本：只记数，不留明细行（回填几百天也不占内存）。"""

    days: list[list] = field(default_factory=list)  # [日, 浏览, 访问, 维度行, 事件属性行]
    dims: Counter = field(default_factory=Counter)  # 维度 → 行数
    cut: dict[str, list[str]] = field(default_factory=dict)  # 维度 → 被截断的日
    props: dict[tuple, set] = field(default_factory=dict)  # (事件, 属性) → 取值

    def add(self, day: str, data: _Day) -> None:
        pv, _, visits, *_ = data.totals
        self.days.append([day, pv, visits, len(data.dims), len(data.props)])
        self.dims.update(r[0] for r in data.dims)
        for dim in data.cut:
            self.cut.setdefault(dim, []).append(day)
        for ev, prop, value, _ in data.props:
            self.props.setdefault((ev, prop), set()).add(value)


# ---------------------------------------------------------------- 入口
async def sync_umami(db: DB, clients: Clients, site: dict, plan: dict) -> R.Report:
    if not site["umami_website_id"]:
        return R.skip("未关联 Umami 网站，跳过")
    src = _Source(clients.umami(), site["umami_website_id"], site["hostname"])
    days, last = await _days_to_pull(db, src, site["id"])
    if not days:
        return R.skip("Umami 网站暂无数据，跳过")
    plan.update(scope=_scope(days, last), range=R.date_range(days[0], days[-1]))
    tally = _Tally()
    for day in days:  # 从旧到新：中途失败时，下次从库里最后一天接着补
        data = await _fetch_day(src, day)
        _store_day(db, site["id"], day, data)
        tally.add(day, data)
    return _report(plan, tally, src.calls)


# ---------------------------------------------------------------- 记录
def _scope(days: list[str], last: str | None) -> str:
    span, n = R.span(days[0], days[-1]), len(days)
    if not last:
        return f"首次回填：从 Umami 记录的第一天拉到今天，共 {n} 个 UTC 日（{span}），先删当天再写入。"
    if n > REFRESH_DAYS:
        return (
            f"断档续补：库里最后一天是 {last}，从那天重拉到今天，共 {n} 个 UTC 日（{span}），先删当天再写入。"
        )
    listed = "、".join(d[5:] for d in days)
    return f"增量：重拉最近 {n} 个 UTC 日（{listed}），先删当天再写入；今天还没过完，下次会再拉一遍。"


def _report(plan: dict, t: _Tally, calls: int) -> R.Report:
    n_dims, n_props = sum(r[3] for r in t.days), sum(r[4] for r in t.days)
    mode = "incremental" if len(t.days) <= REFRESH_DAYS else "backfill"
    summary = (
        f"{R.span(t.days[0][0], t.days[-1][0])} · {len(t.days)} 天 · {n_dims} 行维度 · {n_props} 行事件属性"
    )
    if t.cut:
        summary += f" · {sum(map(len, t.cut.values()))} 处截断"
    stats = [("UTC 日", len(t.days)), ("维度行", n_dims), ("事件属性行", n_props), ("调用 Umami", calls)]
    return R.build(summary, mode, plan, stats=stats, warnings=_warnings(t), tables=_tables(t))


def _warnings(t: _Tally) -> list[str]:
    cut = [
        f"{dim} 在 {'、'.join(d[5:] for d in days[:5])}{'…' if len(days) > 5 else ''} 取满 {LIMIT} 行，可能被截断。"
        for dim, days in t.cut.items()
    ]
    no_events = [] if t.dims["event"] else ["这个站在 Umami 里没有任何自定义事件，漏斗和事件面板会是空的。"]
    return cut + no_events


def _tables(t: _Tally) -> list[dict]:
    day = R.day_table(["UTC 日", "浏览", "访问", "维度行", "事件属性行"], t.days)
    dims = [[d, t.dims[d], f"是（{len(t.cut[d])} 天）" if d in t.cut else "否"] for d in DIMS]
    props = [[ev, prop, len(vs)] for (ev, prop), vs in sorted(t.props.items())]
    out = [day, R.table(f"每个维度（{len(t.days)} 天合计）", ["维度", "行数", "是否截断"], dims)]
    return out + ([R.table("事件属性", ["事件", "属性", "取值数"], props)] if props else [])


# ---------------------------------------------------------------- 拉哪些天
async def _days_to_pull(db: DB, src: _Source, sid: int) -> tuple[list[str], str | None]:
    """返回 (要拉的日, 库里最后一天)；最后一天为 None 即首次回填。"""
    today = datetime.now(UTC).date()
    last = db.one("SELECT MAX(date) AS d FROM umami_daily WHERE site_id = ?", sid)["d"]
    if last:
        first = min(date.fromisoformat(last), today - timedelta(days=REFRESH_DAYS - 1))
    else:
        src.calls += 1
        start = (await retrying(src.u.daterange, src.wid)).get("startDate")
        if not start:
            return [], None
        first = _utc_day(start)
    return [str(first + timedelta(days=i)) for i in range((today - first).days + 1)], last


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
            data.cut.append(dim)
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
