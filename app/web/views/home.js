// ============================================================================
//  home —— 总览：所有站点的脉搏 + 跨站待办 + 观察 / AI / 数据源
//
//  数据只有一个来源：GET /api/v1/overview?range=。页面只做排版：
//    英雄句   = 站点数 / 待办数 / 「先处理」条数，三个计数拼成一句话
//    脉搏卡   = status.label 着色、visits 与 delta、daily 画 28 根柱（最后 7 根高亮）
//    待办     = 按 priority 分组，站点筛选只是在已拿到的列表上过滤
//  「去处理」= 写一条观察（POST /watches，需要一句「做了什么」）；「稍后」= 标记忽略。
// ============================================================================
import {
  api, bindRange, esc, localStamp, num, rangeControl, rangeParam, shortName, signed, sitePath, toast,
} from "/static/ui.js";
import { bindMarkForms, markForm } from "/static/views/watch.js";

const PRIORITY_HINT = ["影响已经发生", "有机会，值得做", ""];
const PRIORITY_TONE = ["bad", "warn", "muted"];
const VERDICT_TONE = { verified: "good", improving: "good", waiting: "muted", no_change: "bad", regressed: "bad" };
const SPARK_RECENT = 7;

let page = null;

export function stop() {
  page = null;
}

const siteName = shortName;

// ---------------------------------------------------------------- 入口
export async function render(root) {
  const me = (page = { root, range: rangeParam(), site: "all", marking: null, data: null });
  root.innerHTML = `
    <div class="pg pg-home">
      <section class="hm-hero" aria-label="今天">
        <div class="hm-hero-text" id="hm-hero">${loadingBlock()}</div>
        ${rangeControl(me.range)}
      </section>
      <section class="hm-pulse" id="hm-pulse" aria-label="站点脉搏"></section>
      <div class="pg-split">
        <section class="pg-main" id="hm-todos" aria-label="待办"></section>
        <aside class="pg-rail" aria-label="观察与来源">
          <section class="card" id="hm-watches" aria-label="观察中"></section>
          <section class="card" id="hm-ai" aria-label="AI 带来的访问"></section>
          <section class="card sunken" id="hm-sources" aria-label="数据源"></section>
        </aside>
      </div>
    </div>`;
  bindRange(root, (r) => { me.range = r; load(me); });
  await load(me);
}

async function load(me) {
  let data;
  try {
    data = await api(`/api/v1/overview?range=${me.range}`);
  } catch (e) {
    if (page === me) me.root.querySelector("#hm-hero").innerHTML = failBlock(e);
    return;
  }
  if (page !== me) return;
  me.data = data;
  paint(me);
}

function paint(me) {
  const $ = (id) => me.root.querySelector(id);
  $("#hm-hero").innerHTML = hero(me.data, me.range);
  $("#hm-pulse").innerHTML = me.data.sites.map(siteCard).join("") || loadingBlock("还没有站点。去「设置」里添加一个。");
  $("#hm-watches").innerHTML = watchesPanel(me.data.watches);
  $("#hm-ai").innerHTML = aiPanel(me.data.ai);
  $("#hm-sources").innerHTML = sourcesPanel(me.data.sources);
  paintTodos(me);
}

// ---------------------------------------------------------------- 英雄句
function hero(d, range) {
  const urgent = d.todos.filter((t) => t.priority === 0).length;
  const today = new Date().toLocaleDateString("zh-CN", { month: "long", day: "numeric" });
  const span = rangeLabel(range);
  const pulse = d.sites.map((s) => `${siteName(s.domain)} ${s.status?.label || ""}`.trim()).join("；");
  return `
    <span class="pg-kicker">${esc(today)} · 近 ${esc(span)}对比前 ${esc(span)} · 数据截至 ${esc(d.through || "—")}（UTC 日）</span>
    <h1 class="hm-title">${d.sites.length} 个站，<em>${d.todos.length} 件事</em>待看${urgent ? `，${urgent} 件建议今天处理` : ""}</h1>
    ${pulse ? `<p class="pg-lede">${esc(pulse)}。</p>` : ""}`;
}

// ---------------------------------------------------------------- 脉搏卡
// status.key（core/report/overview.py 的 STATUS）→ .status-pill 色调；新站与平稳用中性色
const STATUS_TONE = { growing: "up", search_rising: "up", declining: "down", leaking: "warn", new: "", flat: "" };
const statusTone = (key) => STATUS_TONE[key] ?? "";

function spark(daily) {
  const max = Math.max(1, ...daily);
  const cut = daily.length - SPARK_RECENT;
  return `<div class="hm-spark" aria-hidden="true">${daily.map((v, i) =>
    `<i class="${i >= cut ? "on" : ""}" style="--h:${Math.max(4, Math.round((v / max) * 100))}%"></i>`).join("")}</div>`;
}

function siteCard(s, i) {
  const v = s.visits || {};
  const pct = pctText(v.change_pct);
  const deltaText = v.previous === 0 && v.current ? `新站 · ${s.first_date || ""} 起` : `${signed(v.delta)}${pct ? ` · ${pct}` : ""}`;
  const bounce = s.bounce_rate === null || s.bounce_rate === undefined ? "—" : `${(s.bounce_rate * 100).toFixed(1)}%`;
  return `
    <a class="hm-card pg-reveal" href="${sitePath(s.domain)}" style="--i:${i}"
       aria-label="${esc(`${s.domain}，${s.status?.label || ""}，${v.current ?? 0} 次访问，${deltaText}`)}">
      <div class="hm-card-top"><span class="hm-card-name">${esc(s.domain)}</span>
        <span class="status-pill ${statusTone(s.status?.key)}">${esc(s.status?.label || "—")}</span></div>
      <div class="hm-card-big"><b class="num">${num(v.current)}</b><span class="flat">次访问</span>
        <span class="num ${v.previous === 0 ? "muted" : toneOf(v.delta)} hm-card-delta">${esc(deltaText)}</span></div>
      ${spark(s.daily || [])}
      <dl class="hm-card-foot">
        <div><dt>搜索点击</dt><dd class="num">${num(s.search_clicks?.current)}</dd></div>
        <div><dt>跳出率</dt><dd class="num">${bounce}</dd></div>
        <div><dt>待办</dt><dd class="num">${num(s.todo_count)}</dd></div>
      </dl>
    </a>`;
}

// ---------------------------------------------------------------- 待办
function paintTodos(me) {
  const el = me.root.querySelector("#hm-todos");
  const todos = me.data.todos;
  const list = todos.filter((t) => me.site === "all" || t.domain === me.site);
  const groups = [0, 1, 2].map((p) => ({ p, items: list.filter((t) => t.priority === p) })).filter((g) => g.items.length);
  el.innerHTML = `
    <div class="pg-head"><h2>待办</h2>${siteFilters(me, todos)}</div>
    ${groups.map((g) => todoGroup(g, me.marking)).join("") || loadingBlock("没有待办。数据量太小时规则不会触发，这是正常的。")}`;
  bindTodos(me, el);
}

function siteFilters(me, todos) {
  const opts = [["all", "全部", todos.length], ...me.data.sites.map((s) =>
    [s.domain, siteName(s.domain), todos.filter((t) => t.domain === s.domain).length])];
  return `<div class="pg-chips" role="group" aria-label="按站点筛选">${opts.map(([id, label, n]) =>
    `<button type="button" class="pill" data-site="${esc(id)}" aria-pressed="${me.site === id}">${esc(label)} <span class="num">${n}</span></button>`).join("")}</div>`;
}

function todoGroup(g, marking) {
  const label = g.items[0].priority_label;
  const hint = PRIORITY_HINT[g.p];
  return `<div class="hm-group">
    <h3 class="hm-group-head ${PRIORITY_TONE[g.p]}"><i aria-hidden="true"></i>${esc(label)}${hint ? `<span class="flat">· ${hint}</span>` : ""}</h3>
    ${g.items.map((t) => todoItem(t, marking === todoId(t))).join("")}
  </div>`;
}

const todoId = (t) => `${t.domain}|${t.key}`;

function todoItem(t, editing) {
  const id = esc(todoId(t));
  return `<article class="hm-todo">
    <div class="hm-todo-body">
      <div class="hm-todo-meta"><span class="hm-todo-site">${esc(siteName(t.domain))}</span>
        <span class="tag">${esc(t.kind_label)}</span><span class="num flat">${esc(t.evidence)}</span></div>
      <h4>${esc(t.title)}</h4>
      <p>${esc(t.action)}</p>
    </div>
    ${editing ? `<div class="hm-todo-form">${markForm(t.key)}</div>` : `<div class="hm-todo-actions">
      <button type="button" class="btn" data-later="${id}" title="先放进「已忽略」，可在站点的搜索页撤销">稍后</button>
      ${t.watchable ? `<button type="button" class="btn primary" data-handle="${id}">去处理</button>`
        : `<a class="btn primary" href="${sitePath(t.domain)}" title="这类问题还不能进入观察期，先去站点页看细节">去看看</a>`}</div>`}
  </article>`;
}

function bindTodos(me, el) {
  el.querySelectorAll("[data-site]").forEach((b) => b.addEventListener("click", () => {
    me.site = b.dataset.site;
    me.marking = null;
    paintTodos(me);
  }));
  el.querySelectorAll("[data-handle]").forEach((b) => b.addEventListener("click", () => {
    me.marking = b.dataset.handle;
    paintTodos(me);
    el.querySelector(".mark-form input[name=note]")?.focus();
  }));
  el.querySelectorAll("[data-later]").forEach((b) => b.addEventListener("click", () => snooze(me, b)));
  const form = el.querySelector(".mark-form");
  if (form) bindMarkForms(el, siteBase(me.marking.split("|")[0]), (w) => afterMark(me, w));
}

const siteBase = (domain) => `/api/v1/sites/${encodeURIComponent(domain)}`;

async function snooze(me, btn) {
  const [domain, key] = splitId(btn.dataset.later);
  btn.disabled = true;
  try {
    await api(`${siteBase(domain)}/opportunities`, { method: "PATCH", body: { key, status: "ignored" } });
    toast("已放进「已忽略」，可在站点页撤销");
    me.data.todos = me.data.todos.filter((t) => todoId(t) !== btn.dataset.later);
    paintTodos(me);
  } catch (e) {
    btn.disabled = false;
    toast(e.message, "error");
  }
}

function splitId(id) {
  const at = id.indexOf("|");
  return [id.slice(0, at), id.slice(at + 1)];
}

async function afterMark(me, watch) {
  me.marking = null;
  if (!watch) return paintTodos(me);
  await load(me);
}

// ---------------------------------------------------------------- 右栏
function watchesPanel(watches) {
  return `<div class="pg-head"><h2>观察中</h2><span class="muted small">处理后自动对比前后</span></div>
    ${watches.map((w) => `<div class="hm-watch">
      <div class="hm-watch-top"><span>${esc(siteName(w.domain))} · ${esc(w.target)}</span>
        <b class="${VERDICT_TONE[w.verdict] || "muted"}">${esc(w.verdict_label)}</b></div>
      <span class="num muted small">${w.days ? `处理 ${w.days} 天` : "等待修复后的数据"}${w.summary ? ` · ${esc(w.summary)}` : ""}</span>
    </div>`).join("") || `<p class="muted small">还没有观察中的问题。待办点「去处理」后会出现在这里。</p>`}`;
}

function aiPanel(ai) {
  const max = Math.max(1, ...ai.map((a) => a.visits));
  return `<h2>AI 带来的访问</h2>
    ${ai.map((a) => `<div class="pg-meter">
      <span>${esc(siteName(a.domain))}</span>
      <span class="pg-track"><i style="--w:${Math.round((a.visits / max) * 100)}%"></i></span>
      <b class="num">${num(a.visits)}</b></div>`).join("") || `<p class="muted small">还没有来自 AI 的访问。</p>`}
    <p class="muted small">ChatGPT、Perplexity 等来源，按 referrer 和 utm 合并计数。</p>`;
}

function sourcesPanel(s = {}) {
  const day = (iso) => (iso ? `截至 ${iso.slice(5, 10)}` : "还没有数据");
  const rows = [["Search Console", day(s.gsc_through)], ["Umami", day(s.umami_through)],
    ["收录巡检", s.inspections_at ? localStamp(s.inspections_at) : "还没有巡检"]];
  return `${rows.map(([k, v]) => `<div class="pg-kv"><span>${k}</span><span class="num">${esc(v)}</span></div>`).join("")}
    <a class="pg-link" href="/sync">看同步记录</a>`;
}
