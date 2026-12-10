// ============================================================================
//  sync —— 同步记录：/sync[?run=<id>&site=&kind=&fail=1]
//
//  左边是运行列表（按本地日期分组，「更早的记录」用 before 翻页），右边是选中那次的报告。
//  报告是通用渲染：stats 平铺成小块，tables 逐个画表（首列左对齐，数字右对齐等宽），
//  页面不认识任何一种作业的报告结构——作业新增字段不需要改前端。
//  有作业还在跑（ok === null）就每 5 秒拉一次第一页并按 id 合并；stop() 停掉轮询。
//  选中的运行写进 ?run=，链接可直接分享。
// ============================================================================
import { state } from "/static/app.js";
import { api, esc, localStamp, num, shortName, toast } from "/static/ui.js";

const KIND = { gsc: "搜索数据", inspections: "收录巡检", pagespeed: "性能测试", umami: "Umami" };
const TRIGGER = { auto: "自动", schedule: "自动", scheduled: "自动", scheduler: "自动", manual: "手动", api: "API" };
const MODE = { backfill: "首次回填", incremental: "增量", skip: "跳过" };
const POLL_MS = 5000;
const NUMERIC = /^[−+-]?[\d,.]+\s*(%|s|ms|秒|次|行|天)?$/;

let page = null;

export function stop() {
  if (page) clearTimeout(page.timer);
  page = null;
}

// ---------------------------------------------------------------- 入口
export async function render(root) {
  stop();
  const q = new URLSearchParams(location.search);
  const me = (page = {
    root, site: q.get("site") || "all", kind: q.get("kind") || "all", fail: q.get("fail") === "1",
    runs: [], next: null, sel: q.get("run"), detail: null, timer: null,
  });
  root.innerHTML = skeleton();
  paintFilters(me);
  bindFilters(me);
  loadSources(me);
  await loadRuns(me, false);
  if (page !== me) return;
  if (me.sel) await loadDetail(me);
  else if (me.runs[0]) await select(me, me.runs[0].id, false);
  else paintDetail(me);
}

function skeleton() {
  return `<div class="pg pg-sync">
    <section class="sy-top" aria-label="来源状态">
      <div class="sy-intro"><h1>同步记录</h1>
        <p class="pg-lede">从 Umami 和 Google 拉数据的每一次运行。点开一条，看这次具体拉了哪些日期、写了多少行、哪里被截断或失败。</p></div>
      <div class="sy-sources" id="sy-sources"></div>
    </section>
    <div class="sy-filters" id="sy-filters"></div>
    <div class="sy-split">
      <section class="sy-list" id="sy-list" aria-label="运行列表"><p class="empty">加载中…</p></section>
      <section class="card sy-detail" id="sy-detail" aria-labelledby="sy-run-title"></section>
    </div>
  </div>`;
}

const $ = (me, sel) => me.root.querySelector(sel);

// ---------------------------------------------------------------- 来源卡
async function loadSources(me) {
  let list;
  try {
    list = await api("/api/v1/sync/sources");
  } catch (e) {
    if (page === me) $(me, "#sy-sources").innerHTML = `<p class="muted small bad">来源状态加载失败：${esc(e.message)}</p>`;
    return;
  }
  if (page !== me) return;
  $(me, "#sy-sources").innerHTML = list.map((s) => `<div class="sy-source">
    <b><i class="dot ${s.last_ok ? "ok" : "off"}" aria-hidden="true"></i>${esc(s.label)}</b>
    <span class="num muted small">${esc(s.host)}</span>
    <span class="muted small">${s.last_ok ? `最近成功 ${esc(localStamp(s.last_ok))}` : "还没有成功过"}${s.cadence ? ` · ${esc(s.cadence)}` : ""}</span>
  </div>`).join("");
}

// ---------------------------------------------------------------- 筛选
function paintFilters(me) {
  const sites = [["all", "全部站点"], ...state.sites.map((s) => [s.domain, shortName(s.domain)])];
  const kinds = [["all", "全部来源"], ...Object.entries(KIND)];
  const chips = (field, opts) => opts.map(([id, label]) =>
    `<button type="button" class="pill" data-${field}="${esc(id)}" aria-pressed="${me[field] === id}">${esc(label)}</button>`).join("");
  $(me, "#sy-filters").innerHTML = `
    <div class="pg-chips" role="group" aria-label="站点">${chips("site", sites)}</div>
    <span class="sy-sep" aria-hidden="true"></span>
    <div class="pg-chips" role="group" aria-label="来源">${chips("kind", kinds)}</div>
    <button type="button" class="pill sy-failonly" data-fail aria-pressed="${me.fail}">只看失败</button>
    <span class="muted small sy-count" id="sy-count"></span>`;
}

/** 事件委托只绑一次：筛选条重绘只换 innerHTML，容器不变。 */
function bindFilters(me) {
  $(me, "#sy-filters").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if ("fail" in b.dataset) me.fail = !me.fail;
    else if (b.dataset.site) me.site = b.dataset.site;
    else if (b.dataset.kind) me.kind = b.dataset.kind;
    else return;
    syncUrl(me);
    paintFilters(me);
    loadRuns(me, false);
  });
}

function syncUrl(me) {
  const q = new URLSearchParams();
  if (me.sel) q.set("run", me.sel);
  if (me.site !== "all") q.set("site", me.site);
  if (me.kind !== "all") q.set("kind", me.kind);
  if (me.fail) q.set("fail", "1");
  const qs = q.toString();
  history.replaceState(null, "", `/sync${qs ? `?${qs}` : ""}`);
}

// ---------------------------------------------------------------- 列表
function runsUrl(me, before) {
  const q = new URLSearchParams({ limit: "50" });
  if (me.site !== "all") q.set("site", me.site);
  if (me.kind !== "all") q.set("kind", me.kind);
  if (me.fail) q.set("status", "fail");
  if (before) q.set("before", before);
  return `/api/v1/sync/runs?${q}`;
}

async function loadRuns(me, more) {
  let res;
  try {
    res = await api(runsUrl(me, more ? me.next : null));
  } catch (e) {
    if (page === me) $(me, "#sy-list").innerHTML = `<p class="empty bad">加载失败：${esc(e.message)}</p>`;
    return;
  }
  if (page !== me) return;
  me.runs = more ? [...me.runs, ...res.runs] : res.runs;
  me.next = res.next_before;
  paintList(me);
  schedulePoll(me);
}

function dayKey(iso) {
  const d = new Date(iso);
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${d.toLocaleDateString("zh-CN", { weekday: "short" })}`;
}

const clock = (iso) => new Date(iso).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
const dotOf = (r) => (r.ok === null ? "run" : r.ok ? "ok" : "err");

function duration(s) {
  if (s === null || s === undefined) return "进行中";
  const sec = Math.round(s);
  return sec < 60 ? `${sec}s` : `${Math.floor(sec / 60)}m ${sec % 60}s`;
}

function paintList(me) {
  const groups = new Map();
  me.runs.forEach((r) => {
    const k = dayKey(r.started_at);
    groups.set(k, [...(groups.get(k) || []), r]);
  });
  $(me, "#sy-count").textContent = `显示 ${me.runs.length} 条${me.next ? "，还有更早的" : ""}`;
  $(me, "#sy-list").innerHTML = `${[...groups].map(([day, runs]) => `
    <h2 class="sy-day">${esc(day)}</h2>
    <ul>${runs.map((r) => runItem(r, String(r.id) === String(me.sel))).join("")}</ul>`).join("")
    || `<p class="empty">${me.fail ? "没有失败的运行。" : "还没有同步记录。"}</p>`}
    ${me.next ? '<button type="button" class="sy-more" id="sy-more">更早的记录</button>' : ""}`;
  $(me, "#sy-list").querySelectorAll("[data-run]").forEach((b) => b.addEventListener("click", () => select(me, b.dataset.run, true)));
  $(me, "#sy-more")?.addEventListener("click", (e) => {
    e.currentTarget.disabled = true;
    loadRuns(me, true);
  });
}

function runItem(r, current) {
  return `<li><button type="button" class="sy-run" data-run="${esc(r.id)}" ${current ? 'aria-current="true"' : ""}>
    <span class="num muted small">${esc(clock(r.started_at))}</span>
    <i class="dot ${dotOf(r)}" role="img" aria-label="${r.ok === null ? "进行中" : r.ok ? "成功" : "失败"}"></i>
    <span class="sy-run-text"><b>${esc(KIND[r.kind] || r.kind)} · <span class="num">${esc(r.site)}</span></b>
      <span class="muted small">${esc(r.summary || "")}</span></span>
    <span class="num muted small sy-run-dur">${duration(r.duration_s)}</span>
  </button></li>`;
}

// ---------------------------------------------------------------- 选中 + 详情
async function select(me, id, byUser) {
  me.sel = String(id);
  syncUrl(me);
  $(me, "#sy-list").querySelectorAll("[data-run]").forEach((b) => {
    if (b.dataset.run === me.sel) b.setAttribute("aria-current", "true");
    else b.removeAttribute("aria-current");
  });
  await loadDetail(me);
  if (byUser) revealDetail(me);
}

/** 手机宽度下详情排在列表下面：点了之后把焦点移过去，否则看起来像没反应。 */
function revealDetail(me) {
  const list = $(me, "#sy-list"), detail = $(me, "#sy-detail");
  if (detail.offsetTop > list.offsetTop + 8) $(me, "#sy-run-title")?.focus();
}

async function loadDetail(me) {
  const id = me.sel;
  $(me, "#sy-detail").setAttribute("aria-busy", "true");
  try {
    me.detail = await api(`/api/v1/sync/runs/${encodeURIComponent(id)}`);
  } catch (e) {
    me.detail = { error: e.message };
  }
  if (page !== me || me.sel !== id) return;
  $(me, "#sy-detail").removeAttribute("aria-busy");
  paintDetail(me);
  schedulePoll(me);
}

function statusPill(r) {
  if (r.ok === null) return '<span class="status-pill warn"><i class="dot run" aria-hidden="true"></i>进行中</span>';
  return `<span class="status-pill ${r.ok ? "up" : "down"}">${r.ok ? "成功" : "失败"} · 耗时 ${duration(r.duration_s)}</span>`;
}

function span(r) {
  const opt = { month: "long", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false };
  const start = new Date(r.started_at).toLocaleString("zh-CN", opt);
  const end = r.finished_at ? new Date(r.finished_at).toLocaleTimeString("zh-CN", { hour12: false }) : "仍在运行";
  return `${start} – ${end}（本地时间）· ${TRIGGER[r.trigger] || r.trigger || "—"}`;
}

function paintDetail(me) {
  const el = $(me, "#sy-detail");
  const r = me.detail;
  if (!r) { el.innerHTML = '<p class="empty">选一条运行，看这次的报告。</p>'; return; }
  if (!r.kind) { el.innerHTML = `<p class="empty bad">这条记录打不开：${esc(r.error || "")}</p>`; return; }
  const rep = r.report || {};
  el.innerHTML = `
    <div class="sy-detail-head">
      <div class="sy-detail-title">${statusPill(r)}
        <h2 id="sy-run-title" tabindex="-1">${esc(KIND[r.kind] || r.kind)} · <span class="num">${esc(r.site)}</span></h2>
        <span class="muted small">${esc(span(r))}</span></div>
      <button type="button" class="btn" id="sy-rerun" ${r.ok === null ? "disabled" : ""}>再跑一次</button>
    </div>
    ${rep.stats?.length ? `<dl class="sy-stats">${rep.stats.map((s) => `<div><dt>${esc(s.label)}</dt><dd class="num">${esc(s.value)}</dd></div>`).join("")}</dl>` : ""}
    ${scopeBox(rep)}
    ${rep.error ? `<p class="callout err" role="alert"><b>失败 · </b>${esc(rep.error)}</p>` : ""}
    ${(rep.warnings || []).map((w) => `<p class="callout warn" role="note"><b>注意 · </b>${esc(w)}</p>`).join("")}
    ${(rep.tables || []).map(reportTable).join("")}
    ${bare(rep) ? `<p class="muted small">这次运行没有留下详细报告（较早的记录只存了一行摘要）${r.summary ? `：${esc(r.summary)}` : ""}。</p>` : ""}`;
  $(me, "#sy-rerun").addEventListener("click", (e) => rerun(me, r, e.currentTarget));
}

const bare = (rep) => !rep.stats?.length && !rep.tables?.length && !rep.scope;

function scopeBox(rep) {
  const range = rep.range ? `${rep.range.from} ~ ${rep.range.to}` : "";
  const meta = [MODE[rep.mode] || rep.mode, range].filter(Boolean).map(esc).join(" · ");
  if (!rep.scope && !meta) return "";
  return `<div class="sy-scope"><span class="sy-scope-label">这次拉了什么</span>
    ${meta ? `<span class="num muted small">${meta}</span>` : ""}${rep.scope ? `<span>${esc(rep.scope)}</span>` : ""}</div>`;
}

const isNumeric = (v) => typeof v === "number" || NUMERIC.test(String(v ?? "").trim());

function cell(v, i) {
  if (i === 0) return `<th scope="row">${esc(v ?? "—")}</th>`;
  const text = typeof v === "number" ? num(v) : v ?? "—";
  return `<td class="${isNumeric(v) ? "num" : ""}">${esc(text)}</td>`;
}

function reportTable(t) {
  return `<div class="sy-table"><h3>${esc(t.title)}</h3>
    <div class="pg-scroll"><table>
      <thead><tr>${t.columns.map((c) => `<th scope="col">${esc(c)}</th>`).join("")}</tr></thead>
      <tbody>${t.rows.map((row) => `<tr>${row.map(cell).join("")}</tr>`).join("")
        || `<tr><td colspan="${t.columns.length}" class="empty">没有行</td></tr>`}</tbody>
    </table></div></div>`;
}

async function rerun(me, r, btn) {
  btn.disabled = true;
  try {
    await api(`/api/v1/sites/${encodeURIComponent(r.site)}/sync?kind=${encodeURIComponent(r.kind)}`, { method: "POST" });
    toast(`已开始：${KIND[r.kind] || r.kind} · ${r.site}，完成后会出现在列表顶部`);
    await loadRuns(me, false);
  } catch (e) {
    toast(e.message, "error");
  } finally {
    if (page === me) btn.disabled = false;
  }
}

// ---------------------------------------------------------------- 轮询：只在有运行中的作业时
function schedulePoll(me) {
  clearTimeout(me.timer);
  const running = me.runs.some((r) => r.ok === null) || me.detail?.ok === null;
  if (running) me.timer = setTimeout(() => poll(me), POLL_MS);
}

async function poll(me) {
  if (page !== me) return;
  let res;
  try {
    res = await api(runsUrl(me, null));
  } catch {
    return schedulePoll(me);
  }
  if (page !== me) return;
  // 第一页换成最新的，翻页拿到的更早记录原样留在后面
  const fresh = new Map(res.runs.map((r) => [String(r.id), r]));
  const oldest = res.runs.at(-1)?.started_at ?? "";
  me.runs = [...res.runs, ...me.runs.filter((r) => !fresh.has(String(r.id)) && r.started_at < oldest)];
  paintList(me);
  if (me.detail?.ok === null && fresh.get(me.sel)?.ok !== null) await loadDetail(me);
  else schedulePoll(me);
}
