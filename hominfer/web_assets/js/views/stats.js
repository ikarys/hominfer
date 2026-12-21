import { api } from "../api.js";
import { $, esc } from "../dom.js";
import { t } from "../i18n.js";
import { count, decimal, dur } from "../format.js";
import { state } from "../state.js";

const DAY = 86400;
let shown = null;  // [data, from, to] of the chart, redrawn when the window resizes

function setMsg(text) {
  $("#statsMsg").textContent = text;
}

function clearAll() {
  $("#statsTotal").innerHTML = "";
  $("#statsChart").innerHTML = "";
  $("#statsModels").innerHTML = "";
  $("#statsEngines").innerHTML = "";
}

const USAGE = ["requests", "prompt", "generated", "cached"];
const SUMS = ["busy", "up", ...USAGE];

function metric(value, label) {
  return `<div class="metric"><b>${esc(value)}</b><span>${esc(label)}</span></div>`;
}

const compact = (n) => new Intl.NumberFormat(t("locale"), { notation: "compact", maximumFractionDigits: 1 }).format(n);

function peakText(s) {
  if (s.limit != null) return `${s.peak == null ? "–" : count(s.peak)} / ${count(s.limit)}`;
  return s.peak == null ? "–" : count(s.peak);
}

function cachePct(s) {
  return s.prompt > 0 ? `${Math.round((s.cached / s.prompt) * 100)} %` : "–";
}

function speed(s) {
  return s.busy_generating > 0 ? decimal(s.generated / s.busy_generating) : "–";
}

function renderTiles(total) {
  $("#statsTotal").innerHTML = [
    metric(count(total.requests), t("ui.stats.requests")),
    metric(compact(total.prompt), t("ui.stats.prompt")),
    metric(cachePct(total), t("ui.stats.cache")),
    metric(compact(total.generated), t("ui.stats.generated")),
    metric(speed(total), t("ui.stats.speed")),
    metric(`${dur(total.busy)} / ${dur(total.up)}`, t("ui.stats.busy_up"))
  ].join("");
}

function usageCells(s) {
  return [count(s.requests), compact(s.prompt), cachePct(s), compact(s.generated), speed(s), dur(s.busy), dur(s.up), peakText(s)]
    .map((v) => `<td class="num">${esc(v)}</td>`).join("");
}

function modelRow([id, s]) {
  const name = state.models[id]?.name || id;
  const engine = state.engines[s.engine]?.label || s.engine;
  return `<tr><td><strong>${esc(name)}</strong> <span class="meta flat">${esc(id)}</span></td><td>${esc(engine)}</td>${usageCells(s)}</tr>`;
}

function engineRow([id, s]) {
  const label = state.engines[id]?.label || id;
  return `<tr><td><strong>${esc(label)}</strong> <span class="meta flat">${esc(id)}</span></td>${usageCells(s)}</tr>`;
}

function renderTable(selector, entries, headers, rowFn) {
  const table = $(selector);
  const th = (h) => `<th${USAGE_COLS.includes(h) ? ' class="num"' : ""}>${esc(t(h))}</th>`;
  table.innerHTML = `<thead><tr>${headers.map(th).join("")}</tr></thead><tbody>${entries.map(rowFn).join("")}</tbody>`;
}

function sorted(obj) {
  return Object.entries(obj).sort((a, b) => (b[1].prompt + b[1].generated) - (a[1].prompt + a[1].generated)
    || b[1].busy - a[1].busy || b[1].up - a[1].up);
}

const USAGE_COLS = ["ui.stats.col_requests", "ui.stats.col_prompt", "ui.stats.col_cache", "ui.stats.col_generated",
  "ui.stats.col_speed", "ui.stats.col_busy", "ui.stats.col_up", "ui.stats.col_peak"];

function renderTables(data) {
  renderTable("#statsModels", sorted(data.models), ["ui.stats.col_model", "ui.stats.col_engine", ...USAGE_COLS], modelRow);
  renderTable("#statsEngines", sorted(data.engines), ["ui.stats.col_engine", ...USAGE_COLS], engineRow);
}

function r1(n) {
  return Math.round(n * 10) / 10;
}

function hourLabel(ts) {
  const d = new Date(ts * 1000);
  const time = `${String(d.getHours()).padStart(2, "0")}:00`;
  if (d.getHours() !== 0) return time;
  return `${d.toLocaleDateString(t("locale"), { day: "numeric", month: "short" })} ${time}`;
}

function dayLabel(ts) {
  return new Date(ts * 1000).toLocaleDateString(t("locale"), { day: "numeric", month: "short" });
}

function localMidnight(ts, offsetDays = 0) {
  const d = new Date(ts * 1000);
  d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() + offsetDays);
  return Math.floor(d.getTime() / 1000);
}

function dateMidnight(value, offsetDays = 0) {
  const [y, m, d] = value.split("-").map(Number);
  return localMidnight(Math.floor(new Date(y, m - 1, d).getTime() / 1000), offsetDays);
}

const empty = () => Object.fromEntries(SUMS.map((k) => [k, 0]));

function add(into, h) {
  for (const k of SUMS) into[k] += h[k] || 0;
  return into;
}

// one bucket per hour (2 days or less) or per local day, with the hours' sums
function buildBuckets(data, from, to) {
  const hours = data.hours || [];
  const buckets = [];
  if (to - from <= 2 * DAY) {
    const map = new Map(hours.map((h) => [h.hour, h]));
    for (let ts = Math.floor(from / 3600) * 3600; ts < Math.ceil(to / 3600) * 3600; ts += 3600) {
      buckets.push({ ts, label: hourLabel(ts), ...add(empty(), map.get(ts) || {}) });
    }
    return buckets;
  }
  const dayKey = (d) => `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
  const map = new Map();
  for (const h of hours) {
    const k = dayKey(new Date(h.hour * 1000));
    map.set(k, add(map.get(k) || empty(), h));
  }
  const toMid = localMidnight(to);
  const end = to > toMid ? toMid + DAY : toMid;
  for (const day = new Date(localMidnight(from) * 1000); day.getTime() / 1000 < end; day.setDate(day.getDate() + 1)) {
    const ts = Math.floor(day.getTime() / 1000);
    buckets.push({ ts, label: dayLabel(ts), ...(map.get(dayKey(day)) || empty()) });
  }
  return buckets;
}

// the smallest of 1, 2, 4, 5, 6, 8 x 10^n that is >= v and even, so the middle line is round too
function niceMax(v) {
  if (v <= 2) return 2;
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 2, 4, 5, 6, 8, 10].map((m) => m * p).find((x) => x >= v && x % 2 === 0) ?? 10 * p;
}

const LEFT = 44;  // y labels; the same in every chart so the bars line up

// one bar chart; layers: [{key, color}] drawn from the bottom, each bar's height is the first layer's value
// (later layers are parts of it); xLabels on the last chart only
function barChart(buckets, title, layers, W, xLabels, legend = "") {
  const H = xLabels ? 112 : 92;
  const top = 6;
  const baseline = 92 - 6;
  const plotH = baseline - top;
  const plotW = W - LEFT;
  const max = niceMax(Math.max(...buckets.map((b) => b[layers[0].key])));
  const y = (v) => r1(baseline - (v / max) * plotH);
  const slot = plotW / buckets.length;
  const barW = Math.max(1, Math.min(28, r1(slot - 2)));
  const parts = [`<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="${esc(title)}">`];
  for (const v of [0, max / 2, max]) {
    parts.push(`<line x1="${LEFT}" y1="${y(v)}" x2="${W}" y2="${y(v)}" stroke="var(--line)" stroke-width="1"></line>`);
    parts.push(`<text x="${LEFT - 6}" y="${r1(y(v) + 3)}" text-anchor="end" font-size="10" fill="var(--muted)">${esc(compact(v))}</text>`);
  }
  buckets.forEach((b, i) => {
    const x = r1(LEFT + i * slot + (slot - barW) / 2);
    parts.push(`<g><rect x="${r1(LEFT + i * slot)}" y="0" width="${r1(slot)}" height="${baseline}" fill="transparent"></rect>`);
    for (const { key, color } of layers) {
      const h = r1(baseline - y(b[key]));
      if (h > 0) parts.push(`<rect class="bar-fill" x="${x}" y="${r1(baseline - h)}" width="${barW}" height="${h}" rx="2" fill="${color}"></rect>`);
    }
    const tip = t("ui.stats.tip", { requests: count(b.requests), prompt: compact(b.prompt), cache: cachePct(b), generated: compact(b.generated) });
    parts.push(`<title>${esc(`${b.label}\n${tip}`)}</title></g>`);
  });
  if (xLabels) {
    const n = Math.min(6, buckets.length);
    const indices = n === 1 ? [0] : Array.from({ length: n }, (_, k) => Math.round(k * (buckets.length - 1) / (n - 1)));
    for (const i of indices) {
      parts.push(`<text x="${r1(LEFT + i * slot + slot / 2)}" y="${H - 6}" text-anchor="middle" font-size="10" fill="var(--muted)">${esc(buckets[i].label)}</text>`);
    }
  }
  parts.push(`</svg>`);
  return `<figure class="stats-chart"><figcaption><span>${esc(title)}</span>${legend}</figcaption>${parts.join("")}</figure>`;
}

const swatch = (color, label) => `<span class="key"><i style="background:${color}"></i>${esc(label)}</span>`;

function renderChart(data, from, to) {
  shown = [data, from, to];
  const buckets = buildBuckets(data, from, to);
  const el = $("#statsChart");
  if (!buckets.some((b) => b.requests || b.prompt || b.generated)) {
    el.innerHTML = `<p class="meta flat">${esc(t("ui.stats.no_usage"))}</p>`;
    return;
  }
  const W = Math.max(320, Math.round(el.clientWidth));  // drawn at the real width: text stays its size
  const cached = "color-mix(in srgb, var(--seg-1) 40%, var(--panel))";
  el.innerHTML = [
    barChart(buckets, t("ui.stats.chart_requests"), [{ key: "requests", color: "var(--accent)" }], W, false),
    barChart(buckets, t("ui.stats.chart_prompt"), [{ key: "prompt", color: "var(--seg-1)" }, { key: "cached", color: cached }], W, false,
      `<span class="legend">${swatch("var(--seg-1)", t("ui.stats.legend_computed"))}${swatch(cached, t("ui.stats.legend_cached"))}</span>`),
    barChart(buckets, t("ui.stats.chart_generated"), [{ key: "generated", color: "var(--seg-2)" }], W, true)
  ].join("");
}

async function load(from, to) {
  const locale = t("locale");
  const fmt = (ts) => new Date(ts * 1000).toLocaleString(locale, { dateStyle: "medium", timeStyle: "short" });
  $("#statsSpan").textContent = `${fmt(from)} → ${fmt(to)}`;
  setMsg("");
  try {
    const data = await api(`/api/stats?from=${from}&to=${to}`);
    if (!data.models || Object.keys(data.models).length === 0) {
      setMsg(t("ui.stats.empty"));
      clearAll();
      return;
    }
    renderTiles(data.total);
    renderTables(data);
    renderChart(data, from, to);
  } catch (err) {
    setMsg(err.message);
    clearAll();
  }
}

function wireRange() {
  window.addEventListener("resize", () => shown && renderChart(...shown));
  const range = $("#statsRange");
  const buttons = Array.from(range.querySelectorAll("[data-range]"));
  const form = $("#statsCustom");
  buttons.forEach((btn) => {
    btn.addEventListener("click", () => {
      const to = Math.floor(Date.now() / 1000);
      const from = to - Number(btn.dataset.range);
      buttons.forEach((b) => b.classList.remove("on"));
      btn.classList.add("on");
      form.elements.from.value = "";
      form.elements.to.value = "";
      load(from, to);
    });
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const fromVal = form.elements.from.value;
    const toVal = form.elements.to.value;
    if (!fromVal || !toVal) {
      setMsg(t("ui.stats.bad_range"));
      return;
    }
    const from = dateMidnight(fromVal);
    const to = dateMidnight(toVal, 1);
    if (from >= to) {
      setMsg(t("ui.stats.bad_range"));
      return;
    }
    buttons.forEach((b) => b.classList.remove("on"));
    load(from, to);
  });
}

export async function loadStats() {
  const range = $("#statsRange");
  if (!range.dataset.wired) {
    range.dataset.wired = "1";
    wireRange();
  }
  const to = Math.floor(Date.now() / 1000);
  const from = to - 7 * DAY;
  const defaultBtn = range.querySelector("[data-range='604800']");
  if (defaultBtn) defaultBtn.classList.add("on");
  await load(from, to);
}
