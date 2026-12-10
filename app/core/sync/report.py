# ============================================================================
#  sync.report —— 每次同步的结构化记录（jobs.report，JSON）
#
#    summary   一行中文，等同 jobs.detail
#    mode      backfill / incremental / skip；失败为 None
#    scope     一句人话：这次拉了什么、为什么
#    range     {"from", "to"} 或 None
#    stats     3–4 个大数字 [{"label", "value"}]
#    warnings  截断、部分失败、没有事件、sitemap 太少……
#    tables    [{"title", "columns", "rows"}]，第一列是行名
#
#  各同步函数在开工前把计划写进 plan（scope / range），失败时 run_job 用它拼失败记录。
# ============================================================================
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

Report = dict[str, Any]
MONTHLY_AFTER_DAYS = 62  # 超过两个月的逐日表改为按月汇总，避免回填时一张表上千行


# ---------------------------------------------------------------- 组装
def build(summary: str, mode: str | None, plan: dict, **parts) -> Report:
    """plan 提供 scope / range；parts 只接受 stats / warnings / tables。"""
    return {
        "summary": summary,
        "mode": mode,
        "scope": plan.get("scope", ""),
        "range": plan.get("range"),
        "stats": [{"label": k, "value": v} for k, v in parts.get("stats", [])],
        "warnings": list(parts.get("warnings", [])),
        "tables": list(parts.get("tables", [])),
    }


def skip(summary: str) -> Report:
    return build(summary, "skip", {"scope": summary})


def failure(message: str, plan: dict) -> Report:
    scope = (plan.get("scope", "") + "没有跑完，下一次同步会重试。").strip()
    return {**build(f"失败：{message}", None, {**plan, "scope": scope}), "error": message}


def table(title: str, columns: list[str], rows: list[list]) -> dict:
    return {"title": title, "columns": columns, "rows": rows}


def day_table(columns: list[str], rows: list[list]) -> dict:
    """首列是 YYYY-MM-DD 的逐日表；天数太多时按月求和。"""
    if len(rows) <= MONTHLY_AFTER_DAYS:
        return table("每一天", columns, rows)
    months: dict[str, list] = {}
    for day, *nums in rows:
        acc = months.setdefault(day[:7], [0] * len(nums))
        months[day[:7]] = [a + b for a, b in zip(acc, nums, strict=True)]
    return table("每个月", ["月份", *columns[1:]], [[m, *v] for m, v in months.items()])


# ---------------------------------------------------------------- 文案
def span(lo: str, hi: str) -> str:
    """'12-07 ~ 12-09'；跨年或不在今年时保留年份。"""
    year = str(datetime.now(UTC).year)
    same = lo[:4] == hi[:4] == year
    return f"{lo[5:]} ~ {hi[5:]}" if same else f"{lo} ~ {hi}"


def date_range(lo: str, hi: str) -> dict:
    return {"from": lo, "to": hi}


# ---------------------------------------------------------------- 计数
class Counted:
    """包一层上游客户端，数一共发了几次请求（含重试）。"""

    def __init__(self, target):
        self.target, self.calls = target, 0

    def __getattr__(self, name: str):
        fn = getattr(self.target, name)

        async def call(*args, **kw):
            self.calls += 1
            return await fn(*args, **kw)

        return call
