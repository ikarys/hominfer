// A model card: state, usage, options / profiles, start / stop / logs
import { api } from "../api.js";
import { $, esc } from "../dom.js";
import { emit } from "../events.js";
import { decimal, dur, gb, initials, metric } from "../format.js";
import { t } from "../i18n.js";
import { confirmStop, leaseText } from "../leases.js";
import { seg, state } from "../state.js";
import { openModelForm } from "./model-form.js";
import { fill, spark, track } from "./sparkline.js";

const openLogs = new Set();
const openCmds = new Set();
const previewCache = new Map();
const lastRunning = new Map();

export function cardHtml(id, m, hidden) {
  return `
    <article class="panel card" id="card-${id}"${hidden ? " hidden" : ""} style="--c:${seg(id)}">
      <div class="card-head">
        <span class="avatar">${esc(initials(m.name))}</span>
        <div>
          <h2>${esc(m.name)}</h2>
          <div class="engine">${esc(m.engine)} · port ${m.port}${m.task ? ` · ${esc(m.task)}` : ""}</div>
        </div>
        <span class="pill" data-k="pill"><span class="dot"></span><span data-k="state">–</span></span>
      </div>
      <div class="endpoint" data-k="endpoint"></div>
      <p class="desc">${esc(m.desc)}</p>
      <div class="meta" data-k="leases" hidden></div>
      <a class="meta txt-warn" data-k="engBehind" href="/settings" hidden></a>
      <div class="metrics off" data-k="metrics">
        <div class="metric"><div class="m"><i data-k="vramM"></i></div><b data-k="vram">–</b><span data-k="vramHow">VRAM</span></div>
        <div class="metric"><div class="m"><i data-k="ramM"></i></div><b data-k="ram">–</b><span>RAM</span></div>
        <div class="metric"><div data-k="cpuSpark"></div><b data-k="cpu">–</b><span data-k="cpuSub">CPU</span></div>
        <div class="metric"><b data-k="uptime">–</b><span>${esc(t("ui.card.uptime"))}</span></div>
      </div>
      <div data-k="engine" hidden>
        <div class="metrics eng" data-k="engineTiles"></div>
        <div class="caption">${esc(t("ui.card.engine_metrics"))}</div>
      </div>
      <div data-k="sessions" hidden>
        <div class="metrics eng" data-k="sessionTiles"></div>
        <div class="caption">${esc(t("ui.card.sessions"))}</div>
      </div>
      <div class="opts">${optionsHtml(m)}</div>
      <div class="actions">
        <button class="primary" data-act="start">${esc(t("ui.card.start"))}</button>
        <button class="danger" data-act="stop">${esc(t("ui.card.stop"))}</button>
        <button class="link" data-act="logs">${esc(t("ui.card.logs"))}</button>
        <button class="link" data-act="cmd">${esc(t("ui.card.command"))}</button>
        <button class="link" data-act="edit">${esc(t("ui.card.edit"))}</button>
      </div>
      <div class="msg" data-k="msg"></div>
      <pre class="log" data-k="log" hidden></pre>
      <pre class="log cmd" data-k="cmd"${openCmds.has(id) ? "" : " hidden"}></pre>
    </article>`;
}

function optionsHtml(m) {
  if (!m.options.length) return "";
  return `
    <label>${esc(t("ui.card.profile"))}
      <select data-profile>${Object.keys(m.profiles).map(p => `<option>${esc(p)}</option>`).join("")
        }<option value="">${esc(t("ui.card.custom"))}</option></select>
    </label>${m.options.map(o => `
    <label>${esc(o.label)}
      <select data-opt="${o.key}">${o.choices.map(([v, l]) =>
        `<option value="${esc(v)}"${v === o.default ? " selected" : ""}>${esc(l)}</option>`).join("")}</select>
    </label>`).join("")}
    <button data-act="saveprof">${esc(t("ui.card.save_profile"))}</button>
    <button data-act="delprof">${esc(t("ui.card.delete_profile"))}</button>`;
}

// profile = a set of option values: picking one fills the menus, touching a menu resyncs the profile
function applyProfile(card, p) {
  for (const [k, v] of Object.entries(p || {})) $(`[data-opt="${k}"]`, card).value = v;
}

function syncProfile(card, m) {
  const sel = $("[data-profile]", card);
  if (!sel) return;
  sel.value = Object.keys(m.profiles).find(n =>
    Object.entries(m.profiles[n]).every(([k, v]) => $(`[data-opt="${k}"]`, card).value === v)) ?? "";
}

const chosenOptions = card => Object.fromEntries(
  [...card.querySelectorAll("[data-opt]")].map(s => [s.dataset.opt, s.value]));

export function bindCard(id) {
  const card = $("#card-" + id), m = state.models[id];
  previewCache.delete(id);  // rebuilt after an edit: extra_args may have changed
  applyProfile(card, Object.values(m.profiles)[0]);
  card.addEventListener("change", e => {
    if (e.target.matches("[data-profile]")) applyProfile(card, m.profiles[e.target.value]);
    else if (e.target.matches("[data-opt]")) syncProfile(card, m);
    if (openCmds.has(id)) refreshCmd(id);
  });
  card.addEventListener("click", async e => {
    const act = e.target.closest("button")?.dataset.act;
    if (!act) return;
    $("[data-k=msg]", card).textContent = "";
    await (ACTIONS[act] || startStop)(id, card, e.target, act);
  });
}

const showError = (card, err) => { $("[data-k=msg]", card).textContent = err.message; };

async function saveOrDeleteProfile(id, card, button, act) {
  const cur = $("[data-profile]", card).value;
  const name = act === "saveprof" ? prompt(t("ui.card.profile_prompt"), cur) : cur;
  if (!name || (act === "delprof" && !confirm(t("ui.card.profile_delete_confirm", { name })))) return;
  try {
    await api(`/api/profile/${id}`, { name, opts: act === "saveprof" ? chosenOptions(card) : null });
    await emit("reload", id);
    if (act === "saveprof") {
      const c = $("#card-" + id);
      $("[data-profile]", c).value = name;
      applyProfile(c, state.models[id].profiles[name]);
    }
  } catch (err) { showError(card, err); }
}

function toggleLogs(id, card) {
  openLogs.has(id) ? openLogs.delete(id) : openLogs.add(id);
  $("[data-k=log]", card).hidden = !openLogs.has(id);
  if (openLogs.has(id)) refreshLog(id);
}

function toggleCmd(id, card) {
  openCmds.has(id) ? openCmds.delete(id) : openCmds.add(id);
  $("[data-k=cmd]", card).hidden = !openCmds.has(id);
  if (openCmds.has(id)) { previewCache.delete(id); refreshCmd(id); }
}

async function startStop(id, card, button, act) {
  const body = act === "start" ? chosenOptions(card) : confirmStop(id);
  if (!body) return;
  button.disabled = true;
  try {
    await api(`/api/${act}/${id}`, body);
    if (act === "start") { openLogs.add(id); $("[data-k=log]", card).hidden = false; }
  } catch (err) { showError(card, err); }
  emit("poll");
}

async function copyUrl(id, card, button) {
  const b = button.closest("button");
  if (!b) return;
  try {
    await navigator.clipboard.writeText(b.dataset.url);
    b.textContent = t("ui.card.copied");
    setTimeout(() => { b.textContent = t("ui.card.copy"); }, 1500);
  } catch {
    const code = b.previousElementSibling;
    if (code) window.getSelection().selectAllChildren(code);
  }
}

const ACTIONS = {
  edit: id => openModelForm(id),
  saveprof: saveOrDeleteProfile,
  delprof: saveOrDeleteProfile,
  logs: toggleLogs,
  cmd: toggleCmd,
  copy: copyUrl,
};

async function refreshLog(id) {
  const pre = $(`#card-${id} [data-k=log]`);
  if (!pre) return;
  const { log } = await api(`/api/logs/${id}`);
  const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 20;
  const s = state.last?.models[id];
  pre.textContent = log || t(s?.managed === false && s?.pids.length ? "ui.card.external_logs" : "ui.card.no_logs");
  if (atBottom) pre.scrollTop = pre.scrollHeight;
}

function envBlock(env) {
  const entries = Object.entries(env || {});
  return entries.length ? "\n\n" + t("ui.card.cmd_env") + "\n" + entries.map(([k, v]) => `${k}=${v}`).join("\n") : "";
}

async function refreshCmd(id) {
  const card = $("#card-" + id);
  const pre = $("[data-k=cmd]", card);
  if (!pre) return;
  const s = state.last?.models[id];
  const running = !!s?.cmdlines?.length;
  let text;
  if (running) {
    text = t("ui.card.cmd_running") + "\n" + s.cmdlines.map(c => "$ " + c).join("\n") + envBlock(s.env);
  } else {
    const opts = chosenOptions(card);
    const optsJson = JSON.stringify(opts);
    const cache = previewCache.get(id);
    const force = !cache || cache.opts !== optsJson || lastRunning.get(id) === true;
    if (force) {
      try {
        const { argv, env } = await api(`/api/command/${id}`, opts);
        text = t("ui.card.cmd_preview") + "\n$ " + argv + envBlock(env);
      } catch (err) {
        text = err.message;
      }
      previewCache.set(id, { opts: optsJson, text });
    } else {
      text = cache.text;
    }
  }
  lastRunning.set(id, running);
  if (pre.textContent !== text) pre.textContent = text;
}

// refresh a card from /api/status (st) for its model (s)
export function updateCard(id, s, st) {
  const card = $("#card-" + id), m = state.models[id];
  const running = s.pids.length > 0;
  $("[data-k=pill]", card).className = "pill " + s.state;
  card.classList.remove("stopped", "starting", "ready", "stopping", "error");
  card.classList.add(s.state);
  $("[data-k=state]", card).textContent = t("ui.state." + s.state)
    + (s.state === "ready" && !s.managed ? t("ui.state.external") : "");
  updateMetrics(id, card, s, st, running);
  updateEngineMetrics(card, s.metrics);
  updateSessions(card, s.sessions);
  const leases = $("[data-k=leases]", card);
  leases.textContent = leaseText(id, st);
  leases.hidden = !leases.textContent;
  const eb = $("[data-k=engBehind]", card);
  eb.hidden = !s.engine_behind;
  if (s.engine_behind) eb.textContent = t("ui.card.engine_behind", { n: s.engine_behind });
  const el = $("[data-k=endpoint]", card);
  const urls = s.state === "ready" ? [["ui.card.ep_local", `http://127.0.0.1:${m.port}${m.endpoint}`]] : [];
  if (s.state === "ready" && st.lan_ip) urls.push(["ui.card.ep_lan", `http://${st.lan_ip}:${m.port}${m.endpoint}`]);
  const html = urls.map(([k, url]) =>
    `<div class="ep"><span>${esc(t(k))}</span><code>${esc(url)}</code><button class="link" data-act="copy" data-url="${esc(url)}">${esc(t("ui.card.copy"))}</button></div>`).join("");
  if (el.dataset.html !== html) el.innerHTML = el.dataset.html = html;
  el.hidden = !urls.length;
  card.querySelectorAll("[data-opt]").forEach(sel => {
    sel.disabled = running;
    if (running && s.opts) sel.value = s.opts[sel.dataset.opt] ?? sel.value;
  });
  const prof = $("[data-profile]", card);
  if (prof) { prof.disabled = running; if (running) syncProfile(card, m); }
  $("[data-act=start]", card).disabled = running || s.state === "stopping";
  $("[data-act=stop]", card).disabled = !running || s.state === "stopping";
  if (s.error) $("[data-k=msg]", card).textContent = s.error;
  if (openLogs.has(id)) refreshLog(id);
  if (openCmds.has(id)) refreshCmd(id);
}

function updateMetrics(id, card, s, st, running) {
  const g = st.gpu;
  $("[data-k=metrics]", card).classList.toggle("off", !running);
  $("[data-k=vram]", card).textContent = !running ? "–" : s.vram_how === "shared" ? "?" : gb(s.vram_mib);
  $("[data-k=vramHow]", card).textContent = running && s.vram_how ? t("ui.vram." + s.vram_how) : "VRAM";
  $("[data-k=ram]", card).textContent = running ? gb(s.rss_mib) : "–";
  $("[data-k=cpu]", card).textContent = running ? Math.round(s.cpu_machine_pct) + " %" : "–";
  fill($("[data-k=vramM]", card), running && g && s.vram_how !== "shared" ? s.vram_mib / g.total * 100 : 0);
  fill($("[data-k=ramM]", card), running ? s.rss_mib / st.ram.total_mib * 100 : 0);
  const ch = track("cpu-" + id, running ? s.cpu_machine_pct : 0);
  spark($("[data-k=cpuSpark]", card), ch, Math.max(25, ...ch));
  $("[data-k=cpuSub]", card).textContent = running ? t("ui.card.cores", { n: decimal(s.cpu_pct / 100) }) : "CPU";
  $("[data-k=uptime]", card).textContent = running ? dur(s.uptime_s) : "–";
}

// the engine's own counters (Prometheus), when it exposes some
function updateSessions(card, ss) {
  $("[data-k=sessions]", card).hidden = !ss;
  if (!ss) return;
  const tiles = [[ss.peak + (ss.limit ? ` / ${ss.limit}` : ""), "ui.card.sessions_peak"],
    ...(ss.peak_waiting == null ? [] : [[ss.peak_waiting, "ui.card.sessions_queue"]]),
    [ss.share.map(([n, f]) => `${n}: ${Math.round(f * 100)} %`).join(" · "), "ui.card.sessions_share"]];
  $("[data-k=sessionTiles]", card).innerHTML = tiles.map(([v, k]) =>
    `<div class="metric"><b>${esc(String(v))}</b><span>${esc(t(k))}</span></div>`).join("");
}

function updateEngineMetrics(card, items) {
  $("[data-k=engine]", card).hidden = !items?.length;
  $("[data-k=engineTiles]", card).innerHTML = (items || []).map(i =>
    `<div class="metric"><b>${esc(metric(i.value, i.unit))}</b><span>${esc(i.label)}</span></div>`).join("");
}
