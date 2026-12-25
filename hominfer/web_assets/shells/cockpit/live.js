// Running models. The main one (it has live series, else the biggest in VRAM) gets the big panel: live numbers
// and graduated per-second charts of generated tokens, prompt tokens (from cache / computed) and cache hits,
// fed by GET /api/live. Any other running model gets one compact row.
import { $, esc, repaint } from "../../js/dom.js";
import { decimal, dur, gb, metric } from "../../js/format.js";
import { t } from "../../js/i18n.js";
import { leaseText } from "../../js/leases.js";
import { state } from "../../js/state.js";
import { hint, info } from "./info.js";
import { busy } from "./launch.js";

const KEEP_S = 900;
const live = { points: {}, totals: {}, last: 0 };  // model id -> [[t, gen, prompt, cached, running]]
let windowS = 300, mainId = null;
let pointer = null;  // chart under the mouse: { key, clientX }

export const isLive = s => s.pids.length > 0 || s.state === "error";

// the profile whose values match what the model runs with, or null (custom settings)
export function profileOf(m, opts) {
  if (!opts) return null;
  return Object.keys(m.profiles).find(n => Object.entries(m.profiles[n]).every(([k, v]) => opts[k] === v)) ?? null;
}

// new points from /api/live, merged and trimmed to 15 minutes
export function addLive(r) {
  for (const [id, pts] of Object.entries(r.points)) {
    const a = (live.points[id] ??= []);
    a.push(...pts.filter(p => !a.length || p[0] > a.at(-1)[0]));
    const end = a.at(-1)?.[0] ?? 0;
    while (a.length && a[0][0] < end - KEEP_S) a.shift();
    if (end > live.last) live.last = end;
  }
  for (const id of Object.keys(live.points)) if (!(id in r.points)) delete live.points[id];  // stopped
  live.totals = r.totals;
}
export const liveSince = () => live.last;

const copyIcon = `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg>`;
const fmtK = v => v == null ? "–" : v >= 10000 ? decimal(v / 1000, 0) + "k" : v >= 1000 ? decimal(v / 1000) + "k" : String(Math.round(v));
const pct = v => v == null ? "–" : Math.round(v) + " %";

function endpoints(m, s, st) {
  if (s.state !== "ready") return "";
  const local = `http://127.0.0.1:${m.port}${m.endpoint}`, lan = st.lan_ip && `http://${st.lan_ip}:${m.port}${m.endpoint}`;
  return `<button type="button" class="ck-ep" data-copy="${esc(local)}" title="${esc(t("ui.card.copy"))}">${esc(local.replace("http://", ""))}${copyIcon}</button>`
    + (lan ? `<button type="button" class="ck-ep ck-lan" data-copy="${esc(lan)}" title="${esc(lan)}">${esc(t("ui.card.ep_lan"))}${copyIcon}</button>` : "");
}

const pill = s => `<span class="ck-pill ${s.state}">${esc(t("ui.state." + s.state) + (s.state === "ready" && !s.managed ? t("ui.state.external") : "")
  + (s.uptime_s != null && s.pids.length ? " · " + dur(s.uptime_s) : ""))}</span>`;

function actions(id, m, s) {
  const restart = m.options.length ? `<button type="button" data-run-act="restart"${s.state !== "ready" || !s.managed || busy[id] ? " disabled" : ""}>${esc(busy[id] || t("ui.ck.restart"))}</button>` : "";
  return `<span class="ck-acts">${restart}<button type="button" class="ck-stop" data-run-act="stop"${!s.pids.length || s.state === "stopping" ? " disabled" : ""}>${esc(t("ui.card.stop"))}</button></span>`;
}

// ---- numbers ----

const avg = (pts, i, n) => {
  const v = pts.slice(-n).map(p => p[i]).filter(x => x != null);
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
};
// mean rate over the shown window, idle seconds left out: the speed while it generates
const genSpeed = pts => {
  const v = pts.filter(p => p[0] - live.last >= -windowS && p[1] > 0).map(p => p[1]);
  return avg(v.map(x => [x]), 0, v.length);
};
// share of the prompt served from cache; idle seconds carry the last share so the line stays readable
function cacheShares(pts) {
  let prev = null;
  return pts.map(p => (prev = p[2] > 0 && p[3] != null ? p[3] / p[2] * 100 : prev));
}
const cacheOver = (pts, n) => {
  const tail = pts.slice(-n), c = tail.reduce((a, p) => a + (p[3] || 0), 0), all = tail.reduce((a, p) => a + (p[2] || 0), 0);
  return all > 0 ? c / all * 100 : null;
};

// help: the "i" of the label, from info() or hint()
const kpi = (v, unit, k, help, d, cls = "") => `<div class="ck-kpi ${cls}"><div class="ck-v">${esc(v)}${unit ? `<small>${esc(unit)}</small>` : ""}</div>`
  + `<div class="ck-k">${esc(k)}${help}</div>${d != null ? `<div class="ck-d">${esc(d)}</div>` : ""}</div>`;

function kpis(id, s) {
  const pts = live.points[id], tot = live.totals[id] || {};
  if (!pts?.length) {  // no live series: the engine's own per-second items, if any
    return (s.metrics || []).filter(i => i.unit === "per_s").map((i, n) => {
      const [num, unit] = metric(i.value, i.unit).split("/");
      return kpi(num, "/" + unit, i.label, info(i.help), null, n ? "" : "ck-gen");
    }).join("");
  }
  const last = pts.at(-1), shares = cacheShares(pts);
  return kpi(fmtK(last[1]), "tok/s", t("ui.ck.k_gen"), hint("ui.ck.h_gen"), t("ui.ck.avg_1min", { v: fmtK(avg(pts, 1, 60)) }), "ck-gen")
    + kpi(shares.at(-1) == null ? "–" : String(Math.round(shares.at(-1))), "%", t("ui.ck.k_cache"), hint("ui.ck.h_cache"), t("ui.ck.over_1min", { v: pct(cacheOver(pts, 60)) }), "ck-cache")
    + (tot.running != null ? kpi(String(Math.round(tot.running)), tot.limit != null ? "/ " + Math.round(tot.limit) : "", t("ui.ck.k_sessions"),
      hint("ui.ck.h_sessions"),
      tot.waiting != null ? t("ui.ck.queue", { n: Math.round(tot.waiting) }) : null) : "")
    + (s.metrics || []).filter(i => i.unit === "x").slice(0, 1).map(i => kpi(decimal(i.value, 2), "×", i.label, info(i.help), null)).join("")
    + (tot.requests != null ? kpi(Math.round(tot.requests).toLocaleString(t("locale")), "", t("ui.ck.k_requests"),
      hint("ui.ck.h_requests"), t("ui.ck.since_start")) : "");
}

// ---- graduated charts, drawn at their real pixel size ----

const PAD = { l: 52, r: 10, t: 8, b: 22 };
function niceStep(v) {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 2, 5, 10].map(m => m * p).find(x => x >= v);
}
function timeTicks(W, H, x) {
  const step = windowS <= 60 ? 10 : windowS <= 300 ? 60 : 180;
  let s = "";
  for (let a = 0; a <= windowS; a += step) {
    const xx = x(-a).toFixed(1);
    s += `<line x1="${xx}" x2="${xx}" y1="${PAD.t}" y2="${H - PAD.b}" class="ck-grid ck-dash"/>`
      + `<text x="${xx}" y="${H - 6}" text-anchor="${a ? "middle" : "end"}">${esc(a ? (a >= 60 ? t("ui.ck.min_ago", { n: a / 60 }) : t("ui.ck.s_ago", { n: a })) : t("ui.ck.now"))}</text>`;
  }
  return s;
}

// layers: [{values, color}] stacked from the bottom; pct: fixed 0-100 scale; mean: value of the dashed line
function chart(svg, pts, layers, { pct: isPct = false, mean = null } = {}) {
  const W = Math.round(svg.getBoundingClientRect().width), H = Math.round(svg.getBoundingClientRect().height);
  if (!W || !H) return;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const now = live.last;
  const keep = pts.map((p, i) => [p[0] - now, i]).filter(([a]) => a >= -windowS);
  const tops = keep.map(([, i]) => layers.reduce((sum, l) => sum + (l.values[i] || 0), 0));
  const step = isPct ? 25 : niceStep(Math.max(...tops, 0) * 1.05 / 4);
  const max = isPct ? 100 : Math.max(step, Math.ceil(Math.max(...tops, 0) * 1.05 / step) * step);
  const x = a => PAD.l + (1 + a / windowS) * (W - PAD.l - PAD.r);
  const y = v => H - PAD.b - v / max * (H - PAD.t - PAD.b);
  let s = "";
  for (let v = 0; v <= max + 1e-9; v += step) {
    s += `<line x1="${PAD.l}" x2="${W - PAD.r}" y1="${y(v).toFixed(1)}" y2="${y(v).toFixed(1)}" class="ck-grid${v ? "" : " ck-base"}"/>`
      + `<text x="${PAD.l - 8}" y="${(y(v) + 4).toFixed(1)}" text-anchor="end">${esc(isPct ? v + "%" : fmtK(v))}</text>`;
  }
  s += timeTicks(W, H, x);
  let base = keep.map(() => 0);
  for (const l of layers) {
    const top = keep.map(([, i], k) => base[k] + (l.values[i] || 0));
    if (keep.length > 1) {
      const line = top.map((v, k) => `${k ? "L" : "M"}${x(keep[k][0]).toFixed(1)} ${y(v).toFixed(1)}`).join(" ");
      const under = base.map((v, k) => `L${x(keep[k][0]).toFixed(1)} ${y(v).toFixed(1)}`).reverse().join(" ");
      s += `<path d="${line} ${under} Z" fill="${l.color}" class="ck-area"/><path d="${line}" fill="none" stroke="${l.color}" class="ck-line"/>`;
    }
    base = top;
  }
  if (keep.length) s += `<circle cx="${x(keep.at(-1)[0]).toFixed(1)}" cy="${y(base.at(-1)).toFixed(1)}" r="4" fill="${layers.at(-1).color}" class="ck-head"/>`;
  if (mean != null) s += `<line x1="${PAD.l}" x2="${W - PAD.r}" y1="${y(mean).toFixed(1)}" y2="${y(mean).toFixed(1)}" class="ck-mean"/>`;
  s += `<g class="ck-xh" visibility="hidden"><line y1="${PAD.t}" y2="${H - PAD.b}"/><circle r="4" fill="${layers.at(-1).color}"/></g>`;
  svg.innerHTML = s;
  svg.marks = keep.map(([a, i], k) => ({ p: pts[i], x: x(a), y: y(base[k]) }));  // what the crosshair snaps to
}

function charts(el, id) {
  const pts = live.points[id];
  const box = $("[data-k=charts]", el);
  box.hidden = !pts?.length;
  if (!pts?.length) return;
  const col = i => pts.map(p => p[i]);
  const computed = pts.map(p => p[2] == null ? null : Math.max(0, p[2] - (p[3] || 0)));
  const mean = genSpeed(pts);
  chart($("[data-chart=gen] svg", el), pts, [{ values: col(1), color: "var(--accent)" }], { mean });
  $("[data-k=mean]", el).textContent = mean == null ? "–" : `${fmtK(mean)} tok/s`;
  chart($("[data-chart=prompt] svg", el), pts, [{ values: col(3), color: "var(--seg-2)" }, { values: computed, color: "var(--ck-computed)" }]);
  chart($("[data-chart=cache] svg", el), pts, [{ values: cacheShares(pts), color: "var(--seg-2)" }], { pct: true });
  const last = pts.at(-1), share = cacheShares(pts).at(-1);
  $("[data-now=gen]", el).textContent = `${fmtK(last[1])} tok/s`;
  $("[data-now=prompt]", el).textContent = `${fmtK(last[2])} tok/s`;
  $("[data-now=cache]", el).textContent = pct(share);
  crosshair(el);  // the redraw wiped it: put it back under a still mouse
}

// a crosshair on the second under the mouse, and the values of that second
function crosshair(el) {
  for (const fig of el.querySelectorAll("[data-chart]")) {
    const svg = $("svg", fig), tip = $(".ck-tip", fig), xh = $(".ck-xh", svg), r = svg.getBoundingClientRect();
    const fx = pointer?.key === fig.dataset.chart ? pointer.clientX - r.left : -1;
    const on = fx >= PAD.l && svg.marks?.length > 0;
    tip.hidden = !on;
    xh?.setAttribute("visibility", on ? "visible" : "hidden");
    if (!on) continue;
    const { p, x, y } = svg.marks.reduce((best, m) => Math.abs(m.x - fx) < Math.abs(best.x - fx) ? m : best);
    const a = Math.round(live.last - p[0]);
    tip.innerHTML = `${esc(a ? t("ui.ck.s_ago", { n: a }) : t("ui.ck.now"))}<br>${esc(t("ui.ck.k_gen"))} <b>${esc(fmtK(p[1]))}</b> tok/s<br>`
      + `${esc(t("ui.ck.k_prompt"))} <b>${esc(fmtK(p[2]))}</b> tok/s<br>${esc(t("ui.ck.k_cache"))} <b>${esc(p[2] > 0 ? pct((p[3] || 0) / p[2] * 100) : "–")}</b>`;
    const w = tip.offsetWidth;
    tip.style.left = (x + 14 + w > r.width ? x - 14 - w : x + 14) + "px";
    $("line", xh).setAttribute("x1", x); $("line", xh).setAttribute("x2", x);
    $("circle", xh).setAttribute("cx", x); $("circle", xh).setAttribute("cy", y);
  }
}
function movePointer(e) {
  const fig = e.type === "mousemove" && e.target.closest("[data-chart]");
  if (!fig && !pointer) return;
  pointer = fig ? { key: fig.dataset.chart, clientX: e.clientX } : null;
  const el = $(".ck-run", e.currentTarget);
  if (el) crosshair(el);
}

// ---- markup ----

const figure = (key, title, keys = "") => `<figure class="ck-chart" data-chart="${key}">
  <figcaption><b>${esc(title)}</b>${keys}<span class="ck-now" data-now="${key}"></span></figcaption>
  <svg role="img" aria-label="${esc(title)}"></svg><div class="ck-tip" hidden></div></figure>`;
const keyOf = (color, label) => `<span class="ck-key"><i style="background:${color}"></i>${esc(label)}</span>`;

function mainSkeleton(id) {
  const m = state.models[id];
  return `<article class="ck-panel ck-run" data-run="${esc(id)}" aria-labelledby="run-${esc(id)}">
    <div class="ck-runhead"><h2 id="run-${esc(id)}">${esc(m.name)}</h2><span data-k="pill"></span>
      <span class="ck-note" data-k="profile"></span><span class="ck-eps" data-k="eps"></span><span data-k="acts" class="ck-actwrap"></span></div>
    <p class="ck-note" data-k="leases" hidden></p>
    <p class="ck-msg" data-k="msg" hidden></p>
    <div class="ck-kpis" data-k="kpis"></div>
    <div data-k="charts" hidden>
      <div class="ck-chartbar"><span class="ck-livedot">${esc(t("ui.ck.live_1s"))}</span>
        <span class="ck-note">${esc(t("ui.ck.hover_hint"))}</span>
        <span class="ck-seg" role="group" aria-label="${esc(t("ui.ck.window"))}">${[60, 300, 900].map(w =>
          `<button type="button" data-win="${w}" aria-pressed="${w === windowS}">${esc(t("ui.ck.win_min", { n: w / 60 }))}</button>`).join("")}</span></div>
      ${figure("gen", t("ui.ck.c_gen"), keyOf("var(--accent)", t("ui.ck.decode"))
        + `<span class="ck-key"><i class="ck-meankey"></i>${esc(t("ui.ck.mean_gen"))} <b data-k="mean"></b>${hint("ui.ck.h_mean_gen")}</span>`)}
      ${figure("prompt", t("ui.ck.c_prompt"), keyOf("var(--seg-2)", t("ui.ck.from_cache")) + keyOf("var(--ck-computed)", t("ui.ck.computed")))}
      ${figure("cache", t("ui.ck.c_cache"), `<span class="ck-note">${esc(t("ui.ck.c_cache_hint"))}</span>`)}
    </div>
    <details class="ck-more"><summary data-k="moreTitle"></summary><dl class="ck-facts" data-k="facts"></dl></details>
  </article>`;
}

function updateMain(el, id, s, st) {
  const m = state.models[id], prof = profileOf(m, s.opts);
  $("[data-k=pill]", el).innerHTML = pill(s);
  $("[data-k=profile]", el).innerHTML = esc(m.engine) + (m.options.length && s.managed
    ? " · " + (prof ? `${esc(t("ui.ck.profile_word"))} <b>${esc(prof)}</b>` : esc(t("ui.ck.custom_settings"))) : "");
  const eps = endpoints(m, s, st), epsEl = $("[data-k=eps]", el);
  if (epsEl.dataset.html !== eps) epsEl.innerHTML = epsEl.dataset.html = eps;
  const acts = actions(id, m, s), actsEl = $("[data-k=acts]", el);
  if (actsEl.dataset.html !== acts) actsEl.innerHTML = actsEl.dataset.html = acts;
  const leases = $("[data-k=leases]", el);
  leases.textContent = leaseText(id, st);
  leases.hidden = !leases.textContent;
  const msg = $("[data-k=msg]", el);
  msg.hidden = !s.error;
  msg.textContent = s.error || "";
  repaint($("[data-k=kpis]", el), kpis(id, s));
  charts(el, id);
  const rest = (s.metrics || []).filter(i => i.unit !== "per_s");
  const facts = [["VRAM", !s.pids.length ? "–" : s.vram_how === "shared" ? "?" : gb(s.vram_mib)],
    [t("ui.sys.ram"), s.pids.length ? gb(s.rss_mib) : "–"], ["CPU", s.pids.length ? Math.round(s.cpu_machine_pct) + " %" : "–"],
    ...rest.map(i => [i.label, metric(i.value, i.unit), i.help])];
  $("[data-k=moreTitle]", el).textContent = t("ui.ck.counters", { n: facts.length });
  repaint($("[data-k=facts]", el), facts.map(([k, v, help]) => `<div><dt>${esc(k)}${info(help)}</dt><dd>${esc(v)}</dd></div>`).join(""));
}

// a compact row for a model that runs next to the main one
function rowHtml(id, s, st) {
  const m = state.models[id], pts = live.points[id];
  const rate = pts?.length ? [fmtK(pts.at(-1)[1]) + " tok/s", t("ui.ck.k_gen")]
    : (s.metrics || []).filter(i => i.unit === "per_s").slice(0, 1).map(i => [metric(i.value, i.unit), i.label])[0];
  const cells = [...(rate ? [rate] : []),
    [!s.pids.length ? "–" : s.vram_how === "shared" ? "?" : gb(s.vram_mib), "VRAM"],
    [s.pids.length ? gb(s.rss_mib) : "–", t("ui.sys.ram")],
    [s.pids.length ? Math.round(s.cpu_machine_pct) + " %" : "–", "CPU"]];
  return `<div class="ck-orow" data-run="${esc(id)}">
    <div class="ck-oname"><b>${esc(m.name)}</b><span>${esc(m.engine)} · ${esc(state.kinds[m.kind] || m.kind)} · :${esc(m.port)}</span></div>
    ${pill(s)}${cells.map(([v, k]) => `<div class="ck-ocell"><b>${esc(v)}</b><span>${esc(k)}</span></div>`).join("")}
    <span class="ck-eps">${endpoints(m, s, st)}</span>${actions(id, m, s)}
    ${leaseText(id, st) ? `<p class="ck-note">${esc(leaseText(id, st))}</p>` : ""}
    ${s.error ? `<p class="ck-msg">${esc(s.error)}</p>` : ""}</div>`;
}

function pickMain(ids, st) {
  if (ids.includes(mainId)) return mainId;
  const withSeries = ids.filter(id => live.points[id]?.length);
  const pool = withSeries.length ? withSeries : ids;
  return pool.reduce((a, b) => (st.models[b].vram_mib || 0) > (st.models[a].vram_mib || 0) ? b : a, pool[0]);
}

export function renderLive(st) {
  const box = $("#ckLive");
  const ids = Object.keys(state.models).filter(id => st.models[id] && isLive(st.models[id]));
  mainId = ids.length ? pickMain(ids, st) : null;
  const others = ids.filter(id => id !== mainId);
  if (!mainId) {
    if (!$(".ck-idle", box)) box.innerHTML = `<div class="ck-panel ck-idle"><h2>${esc(t("ui.ck.idle_title"))}</h2>
      <p class="ck-note">${esc(t(Object.keys(state.models).length ? "ui.ck.idle_text" : "ui.ck.empty"))}</p></div>`;
    return;
  }
  let main = $(`.ck-run[data-run="${mainId}"]`, box);
  if (!main) {
    box.innerHTML = mainSkeleton(mainId) + `<section class="ck-panel ck-others" data-k="others" hidden></section>`;
    main = $(".ck-run", box);
  }
  updateMain(main, mainId, st.models[mainId], st);
  const o = $("[data-k=others]", box);
  o.hidden = !others.length;
  const html = others.map(id => rowHtml(id, st.models[id], st)).join("");
  if (o.dataset.html !== html) o.innerHTML = o.dataset.html = html;
}

// the numbers and charts only: called every second with the new points
export function renderCharts() {
  const el = mainId && $(`.ck-run[data-run="${mainId}"]`);
  if (!el || !state.last?.models[mainId]) return;
  repaint($("[data-k=kpis]", el), kpis(mainId, state.last.models[mainId]));
  charts(el, mainId);
}

export function bindLive() {
  const box = $("#ckLive");
  box.addEventListener("mousemove", movePointer);
  box.addEventListener("mouseleave", movePointer);
  box.addEventListener("click", e => {
    const w = e.target.closest("[data-win]");
    if (!w) return;
    windowS = +w.dataset.win;
    box.querySelectorAll("[data-win]").forEach(b => b.setAttribute("aria-pressed", b === w));
    renderCharts();
  });
  addEventListener("resize", renderCharts);
}
