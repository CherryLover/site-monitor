# ============================================================================
#  rules —— 数据 → 「下一步该做什么」
#
#    opportunities.py  机会清单：信号汇总、分诊（类型 → 优先级 / 类别）、忽略与观察状态
#    growth.py         增长规则（只读 Umami 落库）：失败事件突增、流量断崖、留不住人
#    markets.py        市场缺口：某语言有需求、站点却没有该语言版本
#
#  每条规则产出同一个形状的条目，由本文件的 item() 构造。
# ============================================================================
from __future__ import annotations


def item(key, kind, target, evidence, action, impact, scope=None) -> dict:
    out = {
        "key": key,
        "type": kind,
        "target": target,
        "evidence": evidence,
        "action": action,
        "impact": impact,
    }
    if scope is not None:
        out["scope"] = scope  # 观察的对象范围（例如未收录的那几个 URL），建观察时一并快照
    return out
