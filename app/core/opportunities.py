# ============================================================================
#  opportunities —— 把数据翻译成「下一步该做什么」
#
#  每条规则 = 一个信号 + 一个固定动作。规则只读数据，不写库；
#  忽略状态按稳定的 key 存在 opp_state；「已处理」不在这里，而是建一条观察（core/watch），
#  被观察的机会照常生成（规则仍在触发说明数据还没追上），只是状态标成 watching。
#  样本门槛统一用 MIN_IMPR：展示太少的信号是噪声，不生成机会。
# ============================================================================
from __future__ import annotations

from app.core import markets, report, watch
from app.db import DB, now_iso

WINDOW_DAYS = 28
MIN_IMPR = 20
FAIL_EVENT = report.FAIL_EVENT
NOT_INDEXED_OK = report.NOT_INDEXED_OK
IMPACT_RANK = {"高": 0, "中": 1, "低": 2}

# ---------------------------------------------------------------- 分诊：类型 → (优先级, 类别)
#  0 先处理 = 影响已经发生（用户在失败、流量在掉、页面不在索引里）；
#  1 这周   = 有把握的机会（差一点上前三/首页、自家页面互抢、整块市场没版本、来了留不住）；
#  2 有空再看 = 值得做但不急（远处的词、只脏了统计不影响口径的域名混入）。
#  surge / drop / leak 来自 core/growth_rules（只读 Umami 落库），与其余规则同进机会清单与观察期。
PRIORITY_LABELS = ("先处理", "这周", "有空再看")
TRIAGE = {
    "surge": (0, "新问题"),
    "drop": (0, "流量"),
    "bug": (0, "体验"),
    "index": (0, "收录"),
    "rank": (1, "搜索"),
    "cannibal": (1, "搜索"),
    "market": (1, "搜索"),
    "leak": (1, "体验"),
    "gap": (2, "搜索"),
    "data": (2, "数据质量"),
}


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


# ---------------------------------------------------------------- 搜索类规则
def search_rules(qs: list[dict], pages: list[dict]) -> list[dict]:
    out = []
    nonbrand = [q for q in qs if not q["brand"]]
    for q in nonbrand:
        top = report.url_path(q["pages"][0]["page"])
        if 3 < q["position"] <= 10 and q["impressions"] >= MIN_IMPR:
            out.append(
                item(
                    f"rank:q:{q['query']}",
                    "rank",
                    f"冲前三：{q['query']} → {top}",
                    f"{q['impressions']} 展示 · 排名 {q['position']} · {q['clicks']} 点击",
                    f"在 {top} 的 title 和 H1 前部放入「{q['query']}」，并从其他页面加内链指向它。",
                    "高" if q["impressions"] >= 100 else "中",
                )
            )
        strong = [p for p in q["pages"] if p["impressions"] >= 3]
        if len(strong) >= 2 and q["impressions"] >= 10:
            ev = " · ".join(
                f"{report.url_path(p['page'])} {p['impressions']} 展示 #{p['position']}" for p in strong[:3]
            )
            best = min(strong, key=lambda p: p["position"])
            out.append(
                item(
                    f"cannibal:{q['query']}",
                    "cannibal",
                    q["query"],
                    ev,
                    f"多个页面在抢同一个词。确定 {report.url_path(best['page'])} 为主页面，其余页面弱化该词并链接过去。",
                    "中",
                )
            )
    weak = [q for q in nonbrand if q["position"] > 30 and q["impressions"] >= 10]
    for q in weak[:5]:
        out.append(
            item(
                f"gap:{q['query']}",
                "gap",
                f"有需求、没竞争力：{q['query']}",
                f"{q['impressions']} 展示 · 排名 {q['position']}",
                "现有页面排在 30 名以后。考虑做一个专门针对这个词的页面，或大幅充实现有页面内容。",
                "中",
            )
        )
    for p in pages:
        if 10 < p["position"] <= 20 and p["impressions"] >= MIN_IMPR and report.url_path(p["page"]) != "/":
            out.append(
                item(
                    f"rank:p:{p['page']}",
                    "rank",
                    f"冲首页：{report.url_path(p['page'])}",
                    f"{p['impressions']} 展示 · 排名 {p['position']} · {p['clicks']} 点击",
                    "页面在第 2 页。补充内容深度（对比表、FAQ），并从高流量页面加内链。",
                    "中",
                )
            )
    return out


# ---------------------------------------------------------------- 收录 / 故障 / 数据质量
def index_rule(db: DB, site_id: int) -> list[dict]:
    bad = [
        r
        for r in db.all("SELECT url, coverage FROM inspections WHERE site_id = ? ORDER BY url", site_id)
        if r["coverage"] not in NOT_INDEXED_OK
    ]
    if not bad:
        return []
    ev = " · ".join(f"{report.url_path(r['url'])}（{r['coverage']}）" for r in bad[:4]) + (
        " …" if len(bad) > 4 else ""
    )
    return [
        item(
            "index:sitemap",
            "index",
            f"{len(bad)} 个 sitemap URL 未收录",
            ev,
            "检查这些页面的内链入口和内容质量，然后在 Search Console 里请求编入索引。",
            "中" if len(bad) > 3 else "低",
            scope=[r["url"] for r in bad],
        )
    ]


def umami_rules(overview: dict) -> list[dict]:
    out = []
    events = overview.get("current", {}).get("events", {})
    for name, n in events.items():
        if FAIL_EVENT.search(name) and n >= 5:
            out.append(
                item(
                    f"bug:{name}",
                    "bug",
                    f"失败事件 {name}",
                    f"近 {WINDOW_DAYS} 天 {n} 次",
                    f"用事件明细接口查看 {name} 的错误属性分布，定位主要失败原因。",
                    "高" if n >= 20 else "中",
                )
            )
    noisy = [h for h in overview.get("other_hostnames", []) if h["pageviews"] >= 10]
    if noisy:
        ev = " · ".join(f"{h['hostname']} {h['pageviews']} PV" for h in noisy[:4])
        out.append(
            item(
                "data:hosts",
                "data",
                "统计里混入了其他域名的流量",
                ev,
                "让统计脚本只在正式域名加载；多余域名做 301 跳转。监控已按主机名过滤，不影响这里的数字。",
                "低",
            )
        )
    return out


# ---------------------------------------------------------------- 汇总
async def signals(db: DB, clients, site: dict) -> list[dict]:
    """所有规则此刻触发的机会，未带状态。"""
    lo, hi = report.gsc_window(db, site["id"], WINDOW_DAYS)
    items = search_rules(report.queries(db, site, lo, hi), report.pages(db, site, lo, hi))
    items += index_rule(db, site["id"])
    items += markets.market_rule(db, site, lo, hi, report.brand_fn(site))
    if site["umami_website_id"]:
        items += umami_rules(await report.umami_overview(clients, site, WINDOW_DAYS))
    from app.core import growth_rules  # 延迟导入：growth_rules 复用本模块的 item()

    items += growth_rules.rules(db, site)
    return growth_rules.supersede(items, watch.watched_keys(db, site["id"]))


def classify(db: DB, site: dict, items: list[dict]) -> list[dict]:
    """贴状态（open / ignored / watching）与分诊，open 在前、影响大的在前。"""
    states = {
        r["key"]: r["status"]
        for r in db.all("SELECT key, status FROM opp_state WHERE site_id = ?", site["id"])
    }
    watched = watch.watched_keys(db, site["id"])
    for it in items:
        it["status"] = "watching" if it["key"] in watched else states.get(it["key"], "open")
        it["priority"], it["kind_label"] = TRIAGE[it["type"]]
        it["priority_label"] = PRIORITY_LABELS[it["priority"]]
    return sorted(items, key=lambda it: (it["status"] != "open", IMPACT_RANK[it["impact"]]))


async def build(db: DB, clients, site: dict) -> list[dict]:
    return classify(db, site, await signals(db, clients, site))


def set_status(db: DB, site_id: int, key: str, status: str) -> None:
    db.run(
        "INSERT INTO opp_state VALUES (?, ?, ?, ?) ON CONFLICT(site_id, key) DO UPDATE SET "
        "status = excluded.status, updated_at = excluded.updated_at",
        site_id,
        key,
        status,
        now_iso(),
    )
