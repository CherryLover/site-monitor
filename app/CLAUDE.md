# app/

依赖方向单向：`api → core → upstream`，`auth` 只被 `api` 和 `main` 使用，`web` 只通过 HTTP 访问 `api`。

## auth/
- `oidc.py`   Pocket ID 授权码 + PKCE；从非 SM_BASE_URL 主机进来时先跳转，保证 state cookie 对得上。
- `tokens.py` Bearer Token：`smk_` 前缀，库里只存 SHA-256，明文只在创建时返回一次。
- `deps.py`   `require_user`（只认会话：凭证、Token 管理）与 `require_principal`（会话或 Token：数据接口）。

## upstream/
- `__init__.py` `UpstreamError` + 把 HTTP 状态翻译成给人看的中文原因。
- `umami.py`    Umami REST（Bearer key）。`_get` 的路径参数是位置参数，因为 `path` 也是 Umami 的过滤参数名。
- `google.py`   Service Account → access token（只申请 readonly）、Search Analytics、Sitemaps、URL Inspection、PageSpeed、CrUX。

## core/
- `secrets.py`       凭证 Fernet 加密存储 + 每类凭证最近一次校验结果。
- `clients.py`       按当前已保存凭证组装上游客户端；未配置抛 `NotConfigured`（→ HTTP 409）。
- `setup.py`         引导四步的校验、进度、Umami 网站 × GSC 资源按域名配对。
- `sync/`            落库作业，结果写 jobs 表：
  - `__init__.py`   作业外壳 run_job + 注册表 JOBS（site_routes.KINDS 由它推出）；jobs 写 detail（摘要）+ report（JSON）+ trigger（auto/manual），只留 90 天。
  - `report.py`     同步记录的形状（summary/mode/scope/range/stats/warnings/tables）与公用拼装；每个同步函数返回它，开工前把计划写进 plan 供失败记录用。
  - `gsc.py`        每天：重拉最近 5 天，首次 16 个月。
  - `google.py`     每周：URL Inspection 巡检、PageSpeed；`retrying` 处理 429/5xx。
  - `umami.py`      每天：按 UTC 日落 umami_daily / umami_dim / umami_event_prop；首次回填全部历史，之后从「库里最后一天」与「今天-2」中较早者重拉到今天（断档自动续补）。
- `scheduler.py`     进程内调度，每 10 分钟检查一次到期作业；同一 (站点, 作业) 同时只跑一份。
- `report/`          所有口径（页面与 AI 看到同一份数）：
  - `__init__.py`   GSC：品牌/非品牌/匿名拆分、按周趋势、搜索词、落地页；Umami 实时概览（待迁到读库）。
  - `countries.py`  ISO alpha-2 ↔ alpha-3（Umami 国家 ↔ GSC 国家）。
  - `growth.py`     增长口径，只读本地库：总量环比、渠道归因、AI 来源、维度排行、搜索→落地漏斗、市场、事件属性。
  - `overview.py`   首页总览：每站卡片 + 状态表（问题优先）、跨站待办（按优先级 → 影响）、观察中（读已落判定）、AI、新鲜度。
- `rules/`           数据 → 「下一步该做什么」，每条规则产出同形条目（`__init__.item()`）：
  - `opportunities.py` 信号 → 动作的规则表；signals（触发，含 growth / markets）/ classify（状态 + 分诊 TRIAGE：类型 → 优先级、类别）；「忽略」按稳定 key 存 opp_state，被观察的机会标 watching。
  - `growth.py`       增长规则（只读 Umami 落库）：失败事件突增 surge、流量断崖 drop、留不住人 leak；阈值也供总览状态复用；surge 与 bug 同一事件只留一条（bug 在观察期时留 bug）。
  - `markets.py`      市场缺口：国家 → 语言汇总非品牌长尾，对比 sitemap 里已有的语言目录。
- `watch/`           已处理 ≠ 关闭，而是进入观察期（表 watches + watch_points）：
  - `__init__.py`   标记 / 再次处理（追加处理记录、观察期重算、同步写变更日志）、每日评估落点、复发判定。
  - `metrics.py`    每类机会的同口径度量（修复前 28 天 vs 修复后）与统一判定 judge()：
                    等待数据 / 见效中 / 已验证 / 未见改善；「复发」= 验证过又不达标，由上层推出。
                    surge 用失败率（同 bug）；drop 看日均访问是否回到断崖底部的 2 倍；leak 看跳出率 ≤ 70%（读本地 umami_daily）。

## api/
- `setup_routes.py` `/api/v1/me`、`/setup/*`、`/tokens`（只认会话）。
- `site_routes.py`  站点增删改、手动同步（trigger=manual）、作业记录。
- `sync_routes.py`  `/sync/runs`（过滤 + before 翻页）、`/sync/runs/{id}`（含 report，旧记录用 detail 兜底）、`/sync/sources`（周期由 scheduler.PERIODS 推出）。
- `data_routes.py`  summary / trend / opportunities / watches / queries / pages / index-status / health / events / changelog。
- `growth_routes.py` `/growth/overview|dims/{dim}|funnel|markets|events/{event}`（会话或 Token），契约见 docs/umami-growth-plan.md。
- `overview_routes.py` `/api/v1/overview?range=`（会话或 Token），首页一次取齐，口径在 core/report/overview.py。

## web/
静态资源按内容哈希版本化（`main.py`）：HTML 不缓存并把 `/static/` 引用改写为 `/static/<版本>/`（永久缓存），
JS 之间的 `import "/static/…"` 由页面里的 import map 映射到同一版本。改前端文件后无需手动改版本号。
设计稿 v2「珊瑚橘 + 等宽数字」：正文 Noto Sans SC，数字 JetBrains Mono（Google Fonts 非阻塞加载，失败退回系统字体）。
- `index.html` 应用外壳（顶栏：品牌 · 总览 · 每站一个标签 | 同步状态点 · 设置 · 用户）；`login.html` 登录页（左产品说明 + 右登录卡）。
- `style.css` 设计令牌（:root）+ 全部通用组件；`pages.css` 总览 / 增长 / 同步记录的专属布局。
- `ui.js`   请求、转义、格式化、图表、`siteTabs(domain, active)` 站点子导航、`shortName` / `localDay`、范围切换与正负号、`pageBlocks(root, loaders)`（区块页：骨架一次、区块各自取数重绘、离开即丢弃迟到响应）；所有数据字符串必须经 `esc()`。
- `app.js`  启动 + 外壳 + 路由（正则 → 视图名，动态 import）：`/` home · `/site/<d>` growth · `/site/<d>/search|watch` dashboard ·
            `/sync` sync · `/setup` · `/settings/*`；换页先 stop() 上一个视图；`/?site=x` 改写为 `/site/x`；未完成引导强制 /setup。
- `views/`  `home.js`（总览：/api/v1/overview 一次取齐；待办「去处理」= 建观察）、`growth.js`（单站增长页）、`sync.js`（同步记录：列表 + 单次 report 的通用表格，?run= 可分享）、`setup.js`（引导 + 可复用的凭证表单）、`dashboard.js`（单站搜索 / 观察两个切面：骨架只搭一次，区块按 JSON 局部刷新，同步时轮询作业状态只重绘受影响的区块）、`watch.js`（机会清单的「观察中」卡片与标记表单）、`settings.js`（二级菜单：数据源 / 站点多维表格 + 拖拽排序 / Token 表格）。
