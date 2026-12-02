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
  - `__init__.py`   作业外壳 run_job + 注册表 JOBS（site_routes.KINDS 由它推出）。
  - `gsc.py`        每天：重拉最近 5 天，首次 16 个月。
  - `google.py`     每周：URL Inspection 巡检、PageSpeed；`retrying` 处理 429/5xx。
  - `umami.py`      每天：按 UTC 日落 umami_daily / umami_dim / umami_event_prop；首次回填全部历史，之后从「库里最后一天」与「今天-2」中较早者重拉到今天（断档自动续补）。
- `scheduler.py`     进程内调度，每 10 分钟检查一次到期作业；同一 (站点, 作业) 同时只跑一份。
- `report/`          所有口径（页面与 AI 看到同一份数）：
  - `__init__.py`   GSC：品牌/非品牌/匿名拆分、按周趋势、搜索词、落地页；Umami 实时概览（待迁到读库）。
  - `countries.py`  ISO alpha-2 ↔ alpha-3（Umami 国家 ↔ GSC 国家）。
  - `growth.py`     增长口径，只读本地库：总量环比、渠道归因、AI 来源、维度排行、搜索→落地漏斗、市场、事件属性。
- `opportunities.py` 信号 → 动作的规则表；「忽略」按稳定 key 存 opp_state，被观察的机会标 watching。
- `watch/`           已处理 ≠ 关闭，而是进入观察期（表 watches + watch_points）：
  - `__init__.py`   标记 / 再次处理（追加处理记录、观察期重算、同步写变更日志）、每日评估落点、复发判定。
  - `metrics.py`    每类机会的同口径度量（修复前 28 天 vs 修复后）与统一判定 judge()：
                    等待数据 / 见效中 / 已验证 / 未见改善；「复发」= 验证过又不达标，由上层推出。
- `markets.py`       市场缺口：国家 → 语言汇总非品牌长尾，对比 sitemap 里已有的语言目录。

## api/
- `setup_routes.py` `/api/v1/me`、`/setup/*`、`/tokens`（只认会话）。
- `site_routes.py`  站点增删改、手动同步、作业记录。
- `data_routes.py`  summary / trend / opportunities / watches / queries / pages / index-status / health / events / changelog。
- `growth_routes.py` `/growth/overview|dims/{dim}|funnel|markets|events/{event}`（会话或 Token），契约见 docs/umami-growth-plan.md。

## web/
静态资源按内容哈希版本化（`main.py`）：HTML 不缓存并把 `/static/` 引用改写为 `/static/<版本>/`（永久缓存），
JS 之间的 `import "/static/…"` 由页面里的 import map 映射到同一版本。改前端文件后无需手动改版本号。
- `index.html` 应用外壳，`login.html` 登录页（未登录只展示它，用户点按钮才跳 Pocket ID）；`style.css` 设计令牌与组件。
- `ui.js`   请求、转义、格式化、图表；所有数据字符串必须经 `esc()`。
- `app.js`  启动与路由：未完成引导时强制进入 /setup。
- `views/`  `setup.js`（引导 + 可复用的凭证表单）、`dashboard.js`（概览：骨架只搭一次，区块按 JSON 局部刷新，同步时轮询作业状态只重绘受影响的区块）、`watch.js`（机会清单的「观察中」卡片与标记表单）、`settings.js`（二级菜单：数据源 / 站点多维表格 + 拖拽排序 / Token 表格）。
