// ============================================================================
//  setup —— 首次登录的引导流程
//
//  四步：Umami → Google Service Account → Google API Key → 监控站点。
//  每一步都是「填写 → 真实调用校验 → 展示结果 → 通过才保存」。
//  凭证表单（credentialStep）也被设置页复用，同一套校验，同一种结果展示。
//  版式（设计稿 Setup）：左侧步骤列表（✓ 通过 / ! 需重新检测 / 序号），右侧一张卡，
//  卡底固定一行：上一步 ……（可选步骤的「跳过」）主按钮。
// ============================================================================
import { chrome, go, refreshStatus, state } from "/static/app.js";
import { api, esc, toast } from "/static/ui.js";

let active = null;

// ---------------------------------------------------------------- 校验结果展示
export function resultBox(step, res) {
  if (!res) return "";
  const d = res.detail || {};
  if (!res.ok) {
    const extra = step === "google_key" && d.apis ? apiList(d.apis) : "";
    return `<div class="result err" role="alert"><b>校验未通过</b><span>${esc(d.error)}</span>${extra}</div>`;
  }
  let body = "";
  if (step === "umami") {
    body = `<span>已连接，身份：${esc(d.user)}（${esc(d.role)}），能看到 ${d.websites.length} 个网站：</span>
      <span class="mono ink2">${d.websites.map((w) => esc(w.domain)).join(" · ")}</span>`;
  } else if (step === "google_sa") {
    body = `<span>授权成功：<span class="mono">${esc(d.email)}</span>，能访问 ${d.properties.length} 个 Search Console 资源：</span>
      <ul>${d.properties.map((p) => `<li><span class="mono">${esc(p.site)}</span> · ${esc(p.permission)}</li>`).join("")}</ul>`;
  } else if (step === "google_key") {
    body = `<span>API Key 可用：</span>${apiList(d.apis)}`;
  }
  return `<div class="result ok" role="status"><b>校验通过</b>${body}</div>`;
}

const apiList = (apis) =>
  `<ul>${apis.map((a) => `<li>${esc(a.api)}：${a.ok ? "可用" : esc(a.error)}</li>`).join("")}</ul>`;

// ---------------------------------------------------------------- 三类凭证表单
const FORMS = {
  umami: (cred) => `
    <label>Umami 地址<input name="base_url" type="url" required placeholder="https://stats.example.com" value="${esc(cred?.umami?.base_url || "")}"></label>
    <label>API Key
      <input name="api_key" type="password" autocomplete="off" placeholder="${cred?.umami?.api_key ? `已保存 ${esc(cred.umami.api_key)}，留空则沿用` : "umami_..."}">
      <span class="hint">在 Umami → 设置 → API Keys 里创建。</span>
    </label>`,
  google_sa: (cred) => `
    ${cred?.google_sa ? `<p class="muted small">当前：<span class="mono">${esc(cred.google_sa.email)}</span></p>` : ""}
    <label>Service Account JSON
      <input name="file" type="file" accept="application/json,.json">
      <textarea name="json_text" placeholder='{"type": "service_account", ...}' spellcheck="false"></textarea>
      <span class="hint">选文件或直接粘贴。记得先在 Search Console → 设置 → 用户和权限里，把它的 client_email 加为用户。</span>
    </label>`,
  google_key: (cred) => `
    <label>API Key
      <input name="api_key" type="password" autocomplete="off" required placeholder="${cred?.google_key?.api_key ? `已保存 ${esc(cred.google_key.api_key)}` : "AIza..."}">
      <span class="hint">需要启用 PageSpeed Insights API 和 Chrome UX Report API。校验会真实跑一次 PageSpeed，约 10–30 秒。</span>
    </label>`,
};

export function credentialStep(step, cred, lastCheck, { onSaved, back = "", skip = "" } = {}) {
  const recheck = lastCheck ? `<button class="btn" type="button" data-recheck>用已保存的凭证重新检测</button>` : "";
  const submit = `<button class="btn primary" type="submit">校验并保存</button>`;
  // 引导里是「上一步 …… 跳过 主按钮」的卡底；设置里只有一行按钮
  const foot = back
    ? `<div class="step-foot">${back}<div class="row">${skip}${recheck}${submit}</div></div>`
    : `<div class="form-foot">${submit}${recheck}</div>`;
  const html = `
    <form class="cred-form" data-step="${step}" novalidate>
      ${FORMS[step](cred)}
      <div class="out">${resultBox(step, lastCheck)}</div>
      ${foot}
    </form>`;
  const bind = (scope) => {
    const form = scope.querySelector(`form[data-step="${step}"]`);
    const out = form.querySelector(".out");
    const busy = (btn, on) => {
      btn.disabled = on;
      btn.innerHTML = on ? `<span class="spin" aria-hidden="true"></span>正在调用上游校验…` : btn.dataset.label;
    };
    form.querySelectorAll("button").forEach((b) => (b.dataset.label = b.innerHTML));
    form.querySelector("input[type=file]")?.addEventListener("change", async (e) => {
      const f = e.target.files[0];
      if (f) form.json_text.value = await f.text();
    });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = form.querySelector("button[type=submit]");
      const body = Object.fromEntries(new FormData(form));
      delete body.file;
      busy(btn, true);
      try {
        const res = await api(`/api/v1/setup/${step}`, { method: "PUT", body });
        out.innerHTML = resultBox(step, res);
        if (res.ok) {
          form.querySelectorAll("input[type=password], textarea").forEach((i) => (i.value = ""));
          onSaved?.(res);
        }
      } catch (err) {
        out.innerHTML = resultBox(step, { ok: false, detail: { error: err.message } });
      } finally {
        busy(btn, false);
      }
    });
    form.querySelector("[data-recheck]")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      busy(btn, true);
      try {
        out.innerHTML = resultBox(step, await api(`/api/v1/setup/${step}/recheck`, { method: "POST" }));
      } catch (err) {
        out.innerHTML = resultBox(step, { ok: false, detail: { error: err.message } });
      } finally {
        busy(btn, false);
      }
    });
  };
  return { html, bind };
}

// ---------------------------------------------------------------- 步骤文案
const META = {
  umami: { h: "连接 Umami", desc: "站内行为数据：访问、来源、事件。每天按 UTC 日落库。" },
  google_sa: { h: "Google Service Account", desc: "读 Search Console 的搜索词、排名和收录状态，只申请只读权限。" },
  google_key: { h: "Google API Key", desc: "用于 PageSpeed Insights 和 Chrome UX Report 性能测试。不配也能用，只是没有性能数据。", optional: true },
  sites: { h: "选要监控的站点", desc: "从 Umami 读到的网站，按域名自动配好 Search Console 资源。品牌词用来区分「老用户搜品牌」和「SEO 带来的新流量」。" },
};

function stepBadge(s, i) {
  if (s.ok) return ["ok", "✓", s.id === "sites" ? `已添加 ${s.detail?.count ?? 0} 个站` : "已通过校验"];
  if (s.configured) return ["err", "!", "需要重新检测"];
  return ["", String(i + 1), META[s.id]?.optional ? "可选 · 未配置" : "未配置"];
}

const stepHead = (steps, idx) => `
  <div class="step-head">
    <span class="eyebrow">第 ${idx + 1} 步 / 共 ${steps.length} 步${META[steps[idx].id].optional ? " · 可选" : ""}</span>
    <h1 id="step-title">${META[steps[idx].id].h}</h1>
    <p>${META[steps[idx].id].desc}</p>
  </div>`;

const backBtn = (idx) => `<button class="btn" type="button" data-nav-step="-1" ${idx ? "" : "disabled"}>上一步</button>`;

// ---------------------------------------------------------------- 第 4 步：站点
const candRow = (c, i) => `
  <div class="pick">
    <label class="pick-main">
      <input type="checkbox" name="pick" value="${i}" ${c.added ? "checked disabled" : c.gsc_property ? "checked" : ""}>
      <span class="domain">${esc(c.domain)}</span>
    </label>
    ${c.gsc_property
      ? `<span class="chip ok" title="${esc(c.gsc_property)}">GSC 已匹配</span>`
      : '<span class="chip">没有匹配的 GSC 资源</span><span class="small muted">只监控 Umami</span>'}
    ${c.added ? '<span class="chip ok">已在监控</span>' : ""}
    <label class="brand-input">品牌词
      <input name="brand_${i}" value="${esc(c.brand_terms.join(", "))}" placeholder="逗号分隔" ${c.added ? "disabled" : ""}></label>
  </div>`;

async function sitesStep(card, steps, idx) {
  card.innerHTML = `${stepHead(steps, idx)}<p class="muted">正在从 Umami 和 Search Console 读取站点…</p>`;
  const cands = await api("/api/v1/setup/site-candidates");
  card.innerHTML = `${stepHead(steps, idx)}
    <form id="sites-form" class="cred-form">
      <div class="pick-list">${cands.map(candRow).join("") || '<div class="empty">Umami 里还没有网站</div>'}</div>
      <p class="small muted">添加后会在后台拉取 16 个月的搜索数据、巡检收录并跑 PageSpeed。</p>
      <div class="step-foot">${backBtn(idx)}<button class="btn primary" type="submit"></button></div>
    </form>`;
  const form = card.querySelector("#sites-form");
  const picked = () => [...form.querySelectorAll("input[name=pick]:checked:not(:disabled)")].map((x) => +x.value);
  const cta = form.querySelector("button[type=submit]");
  const paint = () => (cta.textContent = `开始监控 ${picked().length} 个站点`);
  form.addEventListener("change", paint);
  paint();
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const picks = picked();
    if (!picks.length && !cands.some((c) => c.added)) return toast("至少选一个站点", "error");
    cta.disabled = true;
    for (const i of picks) {
      const c = cands[i];
      await api("/api/v1/sites", { method: "POST", body: {
        domain: c.domain, umami_website_id: c.umami_website_id, gsc_property: c.gsc_property,
        brand_terms: form[`brand_${i}`].value.split(",").map((s) => s.trim()).filter(Boolean) } });
    }
    await refreshStatus();
    toast(`已添加 ${picks.length} 个站点，后台开始同步`);
    go("/");
  });
}

// ---------------------------------------------------------------- 主视图
function stepList(steps) {
  return `<nav class="steps" aria-label="配置步骤">${steps.map((s, i) => {
    const [cls, mark, sub] = stepBadge(s, i);
    return `<button type="button" data-go="${s.id}" ${s.id === active ? 'aria-current="step"' : ""}>
      <span class="n ${cls}">${mark}</span>
      <span class="lbl"><b>${esc(s.title)}</b><span>${sub}</span></span></button>`;
  }).join("")}
    <p class="callout">每一步都会真实调用一次上游接口，校验通过才保存。中途离开，下次登录从这里继续。</p>
  </nav>`;
}

function pickActive(steps) {
  const want = new URLSearchParams(location.search).get("step");
  if (want && steps.some((s) => s.id === want)) active = want;
  if (!active || !steps.find((s) => s.id === active)) active = (steps.find((s) => !s.ok) || steps[0]).id;
  return steps.findIndex((s) => s.id === active);
}

export async function render(root) {
  const status = state.status || (await refreshStatus());
  chrome();
  const cred = await api("/api/v1/setup/credentials");
  const steps = status.steps;
  const idx = pickActive(steps);
  root.innerHTML = `
    <div class="setup-page wizard reveal-in">
      ${stepList(steps)}
      <section class="card step-card step-body" id="step-body" aria-labelledby="step-title"></section>
    </div>`;
  const goStep = (id) => {
    active = id;
    history.replaceState(null, "", "/setup");
    render(root);
  };
  root.querySelectorAll("[data-go]").forEach((b) => b.addEventListener("click", () => goStep(b.dataset.go)));
  // 绑在本次渲染新建的 .wizard 上，而不是常驻的 root，重绘不会累积监听
  root.querySelector(".wizard").addEventListener("click", (e) => {
    const b = e.target.closest("[data-nav-step]");
    const next = b && steps[idx + Number(b.dataset.navStep)];
    if (next) goStep(next.id);
  });
  const card = root.querySelector("#step-body");
  if (active === "sites") return sitesGate(card, steps, idx);
  const step = steps[idx];
  const form = credentialStep(active, cred, step.configured ? { ok: step.ok, detail: step.detail } : null, {
    back: backBtn(idx),
    skip: META[active].optional ? '<button class="btn ghost" type="button" data-nav-step="1">跳过</button>' : "",
    onSaved: async () => {
      await refreshStatus();
      setTimeout(() => goStep((state.status.steps.find((s) => !s.ok) || { id: "sites" }).id), 900);
    },
  });
  card.innerHTML = stepHead(steps, idx) + form.html;
  form.bind(card);
}

function sitesGate(card, steps, idx) {
  const blocked = steps.filter((s) => s.id !== "sites" && !s.ok && !META[s.id].optional);
  if (!blocked.length) return sitesStep(card, steps, idx);
  card.innerHTML = `${stepHead(steps, idx)}
    <p class="callout">先完成 ${blocked.map((s) => esc(s.title)).join("、")}，才能读取站点列表。</p>
    <div class="step-foot">${backBtn(idx)}</div>`;
}
