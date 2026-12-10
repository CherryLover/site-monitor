// ============================================================================
//  app —— 启动 + 外壳 + 路由
//
//  启动顺序：拿当前用户 → 拿引导进度 → 没配完就强制进 /setup → 渲染当前路由。
//  路由表是「路径正则 → 视图模块名」，视图按需动态加载（import map 同样生效）：
//
//    /                       home       总览：所有站点
//    /site/<domain>          growth     单站增长
//    /site/<domain>/search   dashboard  单站搜索（GSC 指标、机会清单、漏斗、收录、健康）
//    /site/<domain>/watch    dashboard  同一模块的「观察」切面：只有机会清单（默认观察中）+ 变更日志
//    /sync                   sync       同步记录
//    /setup                  setup      首次引导
//    /settings[/<section>]   settings   设置
//
//  每个视图导出 render(root)，可选 stop()；换页前一律先 stop() 上一个视图（停轮询、解绑）。
//  旧地址 /?site=x 永久兼容：原地改写成 /site/x。
// ============================================================================
import { api, esc, shortName } from "/static/ui.js";

const ROUTES = [
  [/^\/$/, "home"],
  [/^\/site\/[^/]+$/, "growth"],
  [/^\/site\/[^/]+\/(search|watch)$/, "dashboard"],
  [/^\/sync$/, "sync"],
  [/^\/setup$/, "setup"],
  [/^\/settings(\/[^/]+)?$/, "settings"],
];
const root = document.getElementById("root");
let activeView = null;
let renderSeq = 0;

export const state = { me: null, status: null, sites: [] };

export function go(url) {
  history.pushState(null, "", url);
  render();
}

export async function refreshStatus() {
  state.status = await api("/api/v1/setup/status");
  state.sites = state.status.complete ? await api("/api/v1/sites") : [];
  return state.status;
}

// ---------------------------------------------------------------- 地址 → 站点
const pathname = () => location.pathname.replace(/(.)\/+$/, "$1");

export function siteFromPath() {
  const m = pathname().match(/^\/site\/([^/]+)/);
  return m ? decodeURIComponent(m[1]) : null;
}

export function currentSite() {
  const want = siteFromPath();
  return state.sites.find((s) => s.domain === want) || null;
}

function viewName() {
  const hit = ROUTES.find(([re]) => re.test(pathname()));
  return hit ? hit[1] : "home";
}

// ---------------------------------------------------------------- 外壳：顶栏
const BRAND = `<a class="brand" href="/">
  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12h4l3-7 4 14 3-7h4"/></svg>
  site-monitor</a>`;

//  同步状态 = 所有站点每类作业「最近一次」的结果：有失败红、在跑闪、全部成功绿、从没跑过灰
function syncState() {
  const jobs = state.sites.flatMap((s) => Object.values(s.jobs || {}));
  if (jobs.some((j) => j.running)) return ["run", "同步中"];
  if (jobs.some((j) => j.ok === false)) return ["err", "有同步失败"];
  return jobs.some((j) => j.ok) ? ["ok", "同步正常"] : ["off", "尚未同步"];
}

const navLink = (href, label, here) =>
  `<a href="${href}" ${href === here ? 'aria-current="page"' : ""}>${label}</a>`;

function userBox() {
  if (!state.me) return "";
  return `<span class="user"><span class="user-name">${esc(state.me.name || state.me.email)}</span>
    <form method="post" action="/auth/logout"><button class="btn sm ghost" type="submit">退出</button></form></span>`;
}

function setupChrome() {
  const done = state.status?.steps.filter((s) => s.ok).length ?? 0;
  const total = state.status?.steps.length ?? 4;
  document.getElementById("main-nav").innerHTML = `${BRAND}<span class="brand-sub">· 首次配置</span>`;
  document.getElementById("top-right").innerHTML =
    `<span class="mono muted small">已完成 ${done} / ${total}</span>${userBox()}`;
}

export function chrome() {
  if (state.status && !state.status.complete) return setupChrome();
  const p = pathname();
  const site = siteFromPath();
  const here = site ? `/site/${encodeURIComponent(site)}` : p.startsWith("/settings") ? "/settings" : p;
  // 站点顺序来自设置里的拖拽排序
  const tabs = state.sites.map((s) => navLink(`/site/${encodeURIComponent(s.domain)}`, esc(shortName(s.domain)), here));
  const [cls, label] = syncState();
  const sync = `<span id="sync-dot" class="dot ${cls}" aria-hidden="true" title="${label}"></span>同步<span class="sr-only" id="sync-label">：${label}</span>`;
  document.getElementById("main-nav").innerHTML = `${BRAND}${navLink("/", "总览", here)}${tabs.join("")}`;
  document.getElementById("top-right").innerHTML = `
    ${navLink("/sync", sync, here)}
    ${navLink("/settings", "设置", here)}${userBox()}`;
}

//  只重绘同步状态点（轮询中的视图用它，不打断顶栏的键盘焦点）
export function paintSyncDot() {
  const dot = document.getElementById("sync-dot");
  if (!dot) return;
  const [cls, label] = syncState();
  dot.className = `dot ${cls}`;
  dot.title = label;
  document.getElementById("sync-label").textContent = `：${label}`;
}

// ---------------------------------------------------------------- 路由
function legacyRedirect() {
  const q = new URLSearchParams(location.search);
  const site = q.get("site");
  if (pathname() !== "/" || !site) return;
  q.delete("site");
  const rest = q.toString();
  history.replaceState(null, "", `/site/${encodeURIComponent(site)}${rest ? `?${rest}` : ""}`);
}

const fail = (title, e) => `<section class="card"><h2>${title}</h2><p class="bad">${esc(e.message)}</p>
  <p class="muted small">如果是上游服务的问题，可以去「设置」里重新检测凭证。</p></section>`;

async function render() {
  const seq = ++renderSeq;
  legacyRedirect();
  if (state.status && !state.status.complete && pathname() !== "/setup") history.replaceState(null, "", "/setup");
  chrome();
  activeView?.stop?.();
  activeView = null;
  let view;
  try {
    view = await import(`/static/views/${viewName()}.js`);
  } catch (e) {
    root.innerHTML = fail("页面模块加载失败", e);
    return;
  }
  if (seq !== renderSeq) return; // 加载期间又换了页
  activeView = view;
  try {
    await view.render(root);
  } catch (e) {
    root.innerHTML = fail("出错了", e);
  }
}

document.addEventListener("click", (e) => {
  const a = e.target.closest("a[href^='/']");
  if (!a || a.target || e.metaKey || e.ctrlKey || e.shiftKey) return;
  const href = a.getAttribute("href");
  if (href.startsWith("/auth") || href.startsWith("/api")) return;
  e.preventDefault();
  go(href);
});
window.addEventListener("popstate", render);

(async () => {
  state.me = await api("/api/v1/me");
  await refreshStatus();
  await render();
})();
