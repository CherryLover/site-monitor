// ============================================================================
//  growth —— 单站「增长」页：/site/<domain>
//
//  骨架只搭一次，区块各自取数、各自重绘（与 dashboard 同一套路）：
//    overview → 结论句、4 个指标、日访问、渠道、产品事件
//    dims     → 谁在涨谁在跌（页面 / 来源 / 国家）+ 市场（国家）
//    funnel   → 从搜索到下载
//    markets  → 浏览器语言
//    opportunities → 本站待办（与范围无关，只取一次）
//  结论句只拼接接口给的数：访问 delta、增量占比最大的渠道、峰值日、跳出率。不编造事实。
// ============================================================================
import { siteFromPath, state } from "/static/app.js";
import {
  api, bindRange, esc, failBlock, loadingBlock, num, pctText, rangeControl, rangeLabel, rangeParam, signed,
  siteTabs, toneOf,
} from "/static/ui.js";

const CHANNELS = {
  direct: "直接访问", organicSearch: "自然搜索", referral: "外链引荐", organicSocial: "社交",
  paidSearch: "付费搜索", paidSocial: "付费社交", email: "邮件", ai: "AI 对话", sms: "短信",
  video: "视频", display: "展示广告", affiliate: "联盟", shopping: "购物",
};
const SERIES = 5;
const DIMS = [["path", "页面"], ["referrer", "来源"], ["country", "国家"]];
const PRIORITY_TONE = ["bad", "warn", "muted"];
const RECENT_DAYS = 7;
const TENTHS = ["", "一", "两", "三", "四", "五", "六", "七", "八", "九", "全部"];

const regionNames = displayNames("region");
const languageNames = displayNames("language");

let page = null;

export function stop() {
  page = null;
}

function displayNames(type) {
  try { return new Intl.DisplayNames(["zh-CN"], { type }); } catch { return null; }
}

function nameOf(names, code) {
  try { return (code && names?.of(code)) || code; } catch { return code; }
}

const channelName = (c) => CHANNELS[c] || c || "未知";
const pct1 = (r) => (r === null || r === undefined ? "—" : `${(r * 100).toFixed(1)}%`);

// ---------------------------------------------------------------- 入口
export async function render(root) {
  const domain = siteFromPath();
  const site = state.sites.find((s) => s.domain === domain);
  if (!site) {
    root.innerHTML = `<section class="card"><h2>没有这个站点</h2>
      <p class="muted small">${esc(domain || "")} 不在已添加的站点里。<a class="pg-link" href="/">回总览</a></p></section>`;
    return;
  }
  const base = `/api/v1/sites/${encodeURIComponent(domain)}`;
  const me = (page = { root, domain, base, range: rangeParam(), dim: "path" });
  root.innerHTML = skeleton(me);
  bindRange(root, (r) => { me.range = r; refresh(me, ["overview", "movers", "funnel", "market"]); });
  await refresh(me, ["overview", "movers", "funnel", "market", "todos"]);
}

function skeleton(me) {
  const tabs = siteTabs(me.domain, "growth");
  const block = (id, label, cls = "card") => `<section class="${cls}" id="${id}" aria-label="${label}">${loadingBlock()}</section>`;
  return `<div class="pg pg-growth">
    <div class="pg-head gr-bar">${tabs}${rangeControl(me.range)}</div>
    <section class="gr-hero" aria-label="本期结论">
      <div class="gr-hero-text" id="gr-hero">${loadingBlock()}</div>
      <div class="gr-kpis" id="gr-kpis"></div>
    </section>
    <div class="pg-split">
      <div class="pg-main">
        ${block("gr-daily", "日访问")}${block("gr-channels", "渠道")}
        ${block("gr-movers", "涨跌")}${block("gr-funnel", "从搜索到下载")}
      </div>
      <aside class="pg-rail" aria-label="本站待办与健康">
        ${block("gr-todos", "本站待办")}${block("gr-events", "产品事件")}${block("gr-market", "市场")}
      </aside>
    </div>
  </div>`;
}

const LOADERS = { overview: loadOverview, movers: loadMovers, funnel: loadFunnel, market: loadMarket, todos: loadTodos };
const TARGETS = { overview: ["#gr-hero"], movers: ["#gr-movers"], funnel: ["#gr-funnel"], market: ["#gr-market"], todos: ["#gr-todos"] };

async function refresh(me, names) {
  await Promise.all(names.map((n) => LOADERS[n](me).catch((e) => {
    if (page !== me) return;
    TARGETS[n].forEach((sel) => { me.root.querySelector(sel).innerHTML = failBlock(e); });
  })));
}

const fetchFor = async (me, path) => {
  const data = await api(`${me.base}${path}`);
  return page === me ? data : null;
};

// ---------------------------------------------------------------- overview：结论 + 指标 + 日访问 + 渠道 + 事件
async function loadOverview(me) {
  const o = await fetchFor(me, `/growth/overview?range=${me.range}`);
  if (!o) return;
  const $ = (id) => me.root.querySelector(id);
  $("#gr-hero").innerHTML = hero(me, o);
  $("#gr-kpis").innerHTML = kpis(o.totals);
  $("#gr-daily").innerHTML = dailyChart(o);
  $("#gr-channels").innerHTML = channels(o);
  $("#gr-events").innerHTML = eventsPanel(o.events);
}

function hero(me, o) {
  const days = o.daily;
  const span = days.length ? `${days[0].date.slice(5)} 至 ${days[days.length - 1].date.slice(5)}（UTC 日）` : "";
  return `
    <span class="pg-kicker">${esc(me.domain)} · ${span} 对比前 ${esc(rangeLabel(me.range))}</span>
    <h1 class="gr-title">${headline(o)}</h1>
    <p class="pg-lede">${esc(facts(o))}</p>`;
}

/** 「访问多了 43 次，七成来自直接访问」：只用 totals 的差和 attribution 的 share_of_growth。 */
function headline(o) {
  const c = o.totals.current.visits, p = o.totals.previous.visits;
  if (!c && !p) return "还没有 Umami 访问数据";
  const d = c - p;
  if (d === 0) return `访问 ${num(c)} 次，和上期持平`;
  const lead = `访问${d > 0 ? "多" : "少"}了 ${num(Math.abs(d))} 次`;
  const why = d > 0 ? growthSource(o.attribution) : dropSource(o.attribution);
  return why ? `${lead}，<em>${esc(why)}</em>` : lead;
}

function growthSource(rows) {
  const top = rows.filter((r) => r.delta > 0 && r.share_of_growth > 0)
    .sort((a, b) => b.share_of_growth - a.share_of_growth)[0];
  if (!top) return "";
  const tenth = Math.min(10, Math.round(top.share_of_growth * 10));
  if (tenth >= 10) return `几乎全部来自${channelName(top.channel)}`;
  return tenth ? `${TENTHS[tenth]}成来自${channelName(top.channel)}` : `${channelName(top.channel)}涨得最多`;
}

function dropSource(rows) {
  const worst = rows.filter((r) => r.delta < 0).sort((a, b) => a.delta - b.delta)[0];
  return worst ? `${channelName(worst.channel)}少了 ${num(-worst.delta)} 次` : "";
}

function facts(o) {
  const out = [];
  const peak = o.daily.reduce((best, d) => (d.visits > (best?.visits ?? -1) ? d : best), null);
  if (peak?.visits) out.push(`访问最多的是 ${peak.date.slice(5)}（UTC 日），${num(peak.visits)} 次`);
  const b = o.totals.current.bounce_rate, bp = o.totals.previous.bounce_rate;
  if (b !== null && b !== undefined) out.push(`跳出率 ${pct1(b)}${bp === null || bp === undefined ? "" : `，上期 ${pct1(bp)}`}`);
  if (o.ai?.current) out.push(`AI 来源带来 ${num(o.ai.current)} 次访问，上期 ${num(o.ai.previous)} 次`);
  return out.length ? `${out.join("。")}。` : "";
}

function kpis(t) {
  const c = t.current, p = t.previous;
  const pts = (a, b) => (a === null || b === null || a === undefined || b === undefined ? null : (a - b) * 100);
  const secs = (v) => (v === null || v === undefined ? "—" : `${Math.round(v)} 秒`);
  const bounceD = pts(c.bounce_rate, p.bounce_rate);
  const timeD = c.avg_time == null || p.avg_time == null ? null : c.avg_time - p.avg_time;
  const tiles = [
    ["访问", num(c.visits), change(t.change_pct.visits, c.visits), toneOf(t.change_pct.visits ?? c.visits), num(p.visits)],
    ["页面浏览", num(c.pageviews), change(t.change_pct.pageviews, c.pageviews), toneOf(t.change_pct.pageviews ?? c.pageviews), num(p.pageviews)],
    ["跳出率", pct1(c.bounce_rate), bounceD === null ? "—" : `${bounceD > 0 ? "+" : bounceD < 0 ? "−" : ""}${Math.abs(bounceD).toFixed(1)} 点`, toneOf(-bounceD), pct1(p.bounce_rate)],
    ["平均停留", secs(c.avg_time), timeD === null ? "—" : `${timeD > 0 ? "+" : timeD < 0 ? "−" : ""}${Math.abs(timeD).toFixed(1)} 秒`, toneOf(timeD), secs(p.avg_time)],
  ];
  return tiles.map(([label, v, d, tone, prev], i) => `
    <div class="gr-kpi pg-reveal" style="--i:${i}"><span class="muted small">${label}</span><b class="num">${esc(v)}</b>
      <span class="muted small">${d === "—" ? "" : `<span class="num ${tone}">${esc(d)}</span> · `}${prev === "—" ? "上期无数据" : `上期 ${esc(prev)}`}</span></div>`).join("");
}

/** 环比文字：接口给的百分数；上期为 0（change_pct 为 null）时本期有数就是「新出现」。 */
function change(pctValue, current) {
  return pctText(pctValue) || (current ? "新出现" : "—");
}

// ---------------------------------------------------------------- 日访问：柱 + 虚线均值
function dailyChart(o) {
  const days = o.daily;
  if (!days.length) return `<h2>日访问</h2>${loadingBlock("还没有数据")}`;
  const avg = o.totals.current.visits / days.length;
  const prevAvg = o.totals.previous.visits / days.length;
  const max = Math.max(1, ...days.map((d) => d.visits));
  const cut = days.length - RECENT_DAYS;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => days[Math.round(f * (days.length - 1))].date.slice(5));
  return `
    <div class="pg-head"><h2>日访问</h2>
      <span class="muted small">UTC 日 · 日均 ${avg.toFixed(1)} · 上期日均 ${prevAvg.toFixed(1)} · 虚线为本期日均</span></div>
    <div class="gr-chart" role="img" aria-label="${esc(`${days.length} 天日访问，日均 ${avg.toFixed(1)}，最高 ${max}`)}" style="--n:${days.length}">
      <span class="gr-avg" style="--y:${((avg / max) * 100).toFixed(1)}%" aria-hidden="true"></span>
      ${days.map((d, i) => `<i class="${i >= cut ? "on" : ""}" style="--h:${Math.max(1, (d.visits / max) * 100).toFixed(1)}%"
        title="${esc(`${d.date}（UTC）· ${d.visits} 次访问`)}"></i>`).join("")}
    </div>
    <div class="gr-ticks num" aria-hidden="true">${ticks.map((t) => `<span>${t}</span>`).join("")}</div>`;
}

// ---------------------------------------------------------------- 渠道：增量占比条 + 表
function channels(o) {
  const rows = o.attribution;
  if (!rows.length) return `<h2>增长从哪来</h2>${loadingBlock("还没有渠道数据")}`;
  const seg = rows.map((r, i) => ({ ...r, tone: `s${Math.min(i, SERIES - 1)}` }));
  const bar = seg.filter((r) => r.share_of_growth > 0)
    .map((r) => `<i class="${r.tone}" style="flex-grow:${r.share_of_growth}" title="${esc(channelName(r.channel))}"></i>`).join("");
  return `
    <div class="pg-head"><h2>增长从哪来</h2><span class="muted small">按访问 · 条宽 = 占全部增量</span></div>
    ${bar ? `<div class="gr-stack" aria-hidden="true">${bar}</div>` : ""}
    <table class="gr-chan">
      <thead><tr><th scope="col">渠道</th><th scope="col">访问</th><th scope="col">较上期</th><th scope="col">占增量</th></tr></thead>
      <tbody>${seg.map((r) => `<tr>
        <th scope="row"><i class="gr-dot ${r.tone}" aria-hidden="true"></i>${esc(channelName(r.channel))}</th>
        <td>${num(r.current)}</td><td class="${toneOf(r.delta)}">${signed(r.delta)}</td>
        <td class="flat">${r.share_of_growth === null ? "—" : `${Math.round(r.share_of_growth * 100)}%`}</td></tr>`).join("")}</tbody>
    </table>
    ${aiNote(o.ai)}`;
}

function aiNote(ai) {
  if (!ai?.current) return "";
  const top = ai.sources.slice(0, 3).map((s) => `${s.name} ${s.visits}`).join("、");
  return `<p class="callout">AI 来源（referrer 与 utm 合并）共 ${num(ai.current)} 次访问：${esc(top)}。
    渠道按 Umami 的归类，带 utm 的 AI 访问可能被算进直接访问或外链引荐。</p>`;
}

// ---------------------------------------------------------------- 谁在涨，谁在跌
async function loadMovers(me) {
  const d = await fetchFor(me, `/growth/dims/${me.dim}?range=${me.range}&limit=10`);
  if (!d) return;
  const el = me.root.querySelector("#gr-movers");
  const rows = [...d.movers.up, ...d.movers.down].sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta));
  const top = Math.max(1, ...rows.map((r) => Math.abs(r.delta)));
  el.innerHTML = `
    <div class="pg-head"><h2>谁在涨，谁在跌</h2>
      <div class="pg-chips" role="group" aria-label="维度">${DIMS.map(([id, label]) =>
        `<button type="button" class="pill" data-dim="${id}" aria-pressed="${me.dim === id}">${label}</button>`).join("")}</div></div>
    ${rows.length ? `<ul class="gr-movers">${rows.map((r) => moverRow(me.dim, r, top)).join("")}</ul>`
      : loadingBlock("两期之间没有变化")}
    <p class="muted small">按访问的变化，涨、跌各取前 5。</p>`;
  el.querySelectorAll("[data-dim]").forEach((b) => b.addEventListener("click", () => {
    me.dim = b.dataset.dim;
    refresh(me, ["movers"]);
  }));
}

function dimValue(dim, v) {
  if (dim === "country") return nameOf(regionNames, v);
  return v || "（无）";
}

function moverRow(dim, r, top) {
  const w = `--w:${Math.max(4, Math.round((Math.abs(r.delta) / top) * 100))}%`;
  const up = r.delta > 0;
  return `<li>
    <span class="gr-mv-name ${dim === "country" ? "" : "num"}" title="${esc(r.value)}">${esc(dimValue(dim, r.value))}</span>
    <span class="gr-mv-down">${up ? "" : `<b class="num bad">${signed(r.delta)}</b><i style="${w}"></i>`}</span>
    <span class="gr-mv-up">${up ? `<i style="${w}"></i><b class="num good">${signed(r.delta)}</b>` : ""}</span>
  </li>`;
}

// ---------------------------------------------------------------- 从搜索到下载
async function loadFunnel(me) {
  const f = await fetchFor(me, `/growth/funnel?range=${me.range}&limit=10`);
  if (!f) return;
  const zero = f.pages.filter((p) => p.impressions > 0 && !p.clicks).length;
  me.root.querySelector("#gr-funnel").innerHTML = `
    <h2>从搜索到下载</h2>
    <ol class="gr-steps">${steps(f.site).map(([label, v, note], i) => `
      <li class="pg-reveal" style="--i:${i}"><span class="muted small">${esc(label)}</span><b class="num">${num(v)}</b>
        <span class="muted small">${esc(note)}</span></li>`).join("")}</ol>
    ${zero ? `<p class="pg-lede">${zero} 个落地页有展示但没有点击。</p>` : ""}
    <div class="pg-scroll"><table class="gr-pages">
      <thead><tr><th scope="col">落地页</th><th scope="col">展示</th><th scope="col">点击</th><th scope="col">点击率</th><th scope="col">入口访问</th></tr></thead>
      <tbody>${f.pages.map((p) => `<tr>
        <th scope="row" class="num">${esc(p.path)}</th><td>${num(p.impressions)}</td>
        <td class="${p.clicks ? "" : "bad"}"><b>${num(p.clicks)}</b></td><td>${pct1(p.ctr)}</td><td>${num(p.entry_visits)}</td></tr>`).join("")
        || `<tr><td colspan="5" class="empty">还没有搜索数据</td></tr>`}</tbody>
    </table></div>`;
}

/** 步骤 = [名称, 数, 说明]；说明里的比例都是相邻两个接口数之比，只做展示。 */
function steps(s) {
  const ratio = (a, b) => (b ? `${((a / b) * 100).toFixed(1)}%` : "—");
  const out = [["搜索展示", s.impressions, "GSC"], ["搜索点击", s.clicks, `点击率 ${ratio(s.clicks, s.impressions)}`],
    ["访问", s.visits, "Umami 全部渠道"]];
  let prev = null;
  for (const [name, count] of Object.entries(s.events || {})) {
    out.push([name, count, prev === null ? `${ratio(count, s.visits)} / 访问` : `上一步的 ${ratio(count, prev)}`]);
    prev = count;
  }
  return out;
}

// ---------------------------------------------------------------- 右栏：待办 / 事件 / 市场
async function loadTodos(me) {
  const items = await fetchFor(me, "/opportunities");
  if (!items) return;
  const open = items.filter((o) => o.status === "open").sort((a, b) => a.priority - b.priority);
  me.root.querySelector("#gr-todos").innerHTML = `
    <h2>本站待办 <span class="num pg-accent">${open.length}</span></h2>
    ${open.slice(0, 3).map((o) => {
      const tone = PRIORITY_TONE[o.priority] || "muted";
      return `<div class="gr-todo" data-tone="${tone}"><span class="${tone}">${esc(o.priority_label)} · ${esc(o.kind_label)}</span>
        <b>${esc(o.target)}</b><span class="muted small">${esc(o.action)}</span></div>`;
    }).join("") || `<p class="muted small">没有待处理的机会。</p>`}
    <a class="btn pg-block" href="/">看全部站点的待办</a>`;
}

function eventsPanel(events) {
  const rows = events.slice(0, 8);
  return `<h2>产品事件</h2>
    ${rows.map((e) => {
      const rising = e.current > e.previous;
      const tone = e.current === e.previous ? "muted" : rising !== Boolean(e.failure) ? "good" : "bad";
      const d = e.previous === 0 && e.current ? "新出现" : pctText(e.change_pct) || "—";
      return `<div class="gr-event"><span class="num">${esc(e.event)}</span><b class="num">${num(e.current)}</b>
        <span class="num ${tone}">${esc(d)}</span></div>`;
    }).join("") || `<p class="muted small">这个站在 Umami 里没有自定义事件。</p>`}`;
}

async function loadMarket(me) {
  const [d, m] = await Promise.all([
    fetchFor(me, `/growth/dims/country?range=${me.range}&limit=6`),
    fetchFor(me, `/growth/markets?range=${me.range}`),
  ]);
  if (!d || !m) return;
  const max = Math.max(1, ...d.rows.map((r) => r.current.visits));
  const langs = m.languages.slice(0, 3).map((l) => `${nameOf(languageNames, l.language)} ${num(l.visits)}`).join(" · ");
  me.root.querySelector("#gr-market").innerHTML = `
    <div class="pg-head"><h2>市场</h2><span class="muted small">访问 · 较上期</span></div>
    ${d.rows.map((r) => `<div class="pg-meter gr-market-row">
      <span>${esc(nameOf(regionNames, r.value))}</span>
      <span class="pg-track"><i style="--w:${Math.round((r.current.visits / max) * 100)}%"></i></span>
      <b class="num">${num(r.current.visits)}</b><span class="num ${toneOf(r.delta)}">${signed(r.delta)}</span>
    </div>`).join("") || `<p class="muted small">还没有国家数据。</p>`}
    ${langs ? `<p class="muted small">浏览器语言：${esc(langs)}</p>` : ""}`;
}
