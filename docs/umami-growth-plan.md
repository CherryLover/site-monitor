# Umami 增长数据：同步 + 口径 + API

目标：不克隆 Umami，而是按「增长问题」把需要的 Umami 数据按 UTC 日聚合落库，
和 GSC 放进同一个 SQLite，网页与 AI 只读 `/api/v1`。

## 已实测的上游事实（Umami v3，stats.flyooo.uk，2026-12-02）

- `GET /api/websites/{id}/metrics/expanded?type=&startAt=&endAt=&limit=&hostname=`
  → `[{name, pageviews, visitors, visits, bounces, totaltime}]`，**数字可能是字符串**，要转 int。
- 页面类维度（path / entry / exit / title / referrer / query / hostname）的 `bounces`、`totaltime` 恒为 0；
  会话类维度（channel / country / language / device / browser / os / screen）有真实值。
- `region` / `city` 为空（实例没装城市库）——不同步。
- `GET /api/websites/{id}/stats` → `{pageviews, visitors, visits, bounces, totaltime, comparison:{…}}`。
- `GET /api/websites/{id}/daterange` → `{startDate, endDate}`（ISO，可能为 null）。
- `GET /api/websites/{id}/event-data/events` → `[{eventName, propertyName, dataType, total}]`，
  dataType 1=字符串 2=数字 3=布尔 4=日期；同一属性可能以多个 dataType 各出现一次。
- `GET /api/websites/{id}/event-data/values?event=&propertyName=` → `[{value, total}]`。
- channel 取值：direct / organicSearch / referral / organicSocial / paidSearch / paidSocial / email / …
- query 维度的值形如 `utm_source=chatgpt.com`。
- 原始 `/events`、`/sessions` 不带事件属性——不走原始明细路线。

## 存储（app/db.py，已建）

| 表 | 主键 | 内容 |
|---|---|---|
| `umami_daily` | site_id, date | 站点级 pageviews / visitors / visits / bounces / totaltime |
| `umami_dim` | site_id, date, dim, value | 同上五个数；dim ∈ `DIMS` |
| `umami_event_prop` | site_id, date, event, prop, value | total；只存 dataType 1（字符串）和 3（布尔，存 "true"/"false"） |

- `date` 一律 UTC 日 `YYYY-MM-DD`。所有调用带 `hostname=站点主机名`。
- 维度清单只在 `app/db.py` 的 `UMAMI_DIMS` 定义一次：`("path", "entry", "referrer", "channel", "query", "country", "language", "device", "browser", "os", "event")`；`dim=event` 行的 pageviews 即事件次数（已与 Umami 原生数核对）。
- 页面展示：时间点按浏览器本地时区；日线标注「UTC 日」。

## 同步作业 `umami`（app/core/sync/umami.py）

- 未关联 `umami_website_id` → 返回「未关联 Umami 网站，跳过」。
- 首次（该站 `umami_daily` 无数据）：从 `daterange.startDate` 的 UTC 日回填到今天；之后从「库里最后一天」与「今天-2」中较早者重拉到今天——正常 3 天，断档自动续补。
- 每天：stats → `umami_daily`；每个 dim 一次 expanded（limit=500）→ `umami_dim`；
  event_props → 对字符串/布尔属性逐个 values → `umami_event_prop`。一天一个事务：先删当天再插。
- 并发温和（同一天内信号量 4），可重试的错误用 `sync.google.retrying`。
- 某维度返回行数 == limit 时，detail 里标注「被截断」。
- detail 形如 `2026-09-23 ~ 2026-12-02：71 天，4321 行维度，210 行事件属性`。
- 调度周期 20 小时；`site_routes.KINDS` 从 `sync.JOBS` 推出；删站点时一并清三张新表。

## 口径（app/core/report/growth.py）与 API（app/api/growth_routes.py）

窗口：`through` = 该站 `umami_daily` 最大日期与昨天（UTC）中较早者——今天没过完，不进环比；range ∈ 7d / 28d / 8w / 90d；previous 为紧邻的等长窗口。
AI 来源：referrer 或 query 命中 `chatgpt|openai|perplexity|claude|gemini|copilot|deepseek|kimi|doubao|poe` 的访问，
单独汇总为 `ai`（与 channel 不互斥，仅作额外视角）；同一来源 referrer 与 utm 取较大者，避免重复计数。
`visitors` 是逐日去重后相加（跨天同一访客重复计）——页面上叫「日访客累计」，不要当独立访客展示。
比率（bounce_rate / ctr / click_to_visit / share_of_growth）是 0–1 小数；`avg_time` 单位秒；`click_to_visit` 可 > 1。

```
GET /api/v1/sites/{site}/growth/overview?range=28d
{ range, through, tz: "UTC",
  totals: { current:{pageviews,visitors,visits,bounces,totaltime,bounce_rate,avg_time},
            previous:{…同上}, change_pct:{pageviews,visitors,visits} },
  daily: [{date, pageviews, visitors, visits, bounces}],            # current 窗口逐日
  attribution: [{channel, current, previous, delta, share_of_growth}], # 按 visits；share = delta / 总 delta
  ai: { current, previous, sources:[{name, visits}] },
  events: [{event, current, previous, change_pct}] }

GET /api/v1/sites/{site}/growth/dims/{dim}?range=28d&limit=50
{ dim, range, through, engagement: bool,      # 会话类维度才有跳出/时长
  rows: [{value, current:{pageviews,visitors,visits,bounces,totaltime}, previous:{…}, delta, change_pct}],
  movers: { up:[{value, delta}], down:[{value, delta}] } }   # 按 visits 的 delta 各取前 5

GET /api/v1/sites/{site}/growth/funnel?range=28d
{ range, through,
  pages: [{path, impressions, clicks, ctr, entry_visits, click_to_visit}],  # GSC page → path 对齐 Umami entry
  site:  { impressions, clicks, visits, events:{name: count} } }           # events 取 funnel_events，空则取全部

GET /api/v1/sites/{site}/growth/markets?range=28d
{ range, through,
  countries: [{country, visitors, visits, impressions, clicks}],  # Umami alpha-2 ↔ GSC alpha-3 对齐
  languages: [{language, visitors, visits}] }

GET /api/v1/sites/{site}/growth/events/{event}?range=28d
{ event, range, through, daily:[{date, count}],
  props: { prop: [{value, current, previous}] } }
```

所有 change_pct：previous 为 0 时为 null。数字全是 int / float，不返回字符串。

## 分阶段

P1 同步落库 · P2 口径 + API（AI 可用）· P3 Claude Design 面板设计 · P4 前端 + 新机会规则
（新渠道起量 / 落地页留不住人 / 数据质量）。实时 Umami 查询（report.umami_*）在 P4 后迁到读库。
