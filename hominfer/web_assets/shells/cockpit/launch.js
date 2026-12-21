// Launch panel (the models that are not running, each with its profile and a VRAM verdict) and the
// Adjust drawer (every start setting before a launch, or before restarting a running model).
import { api } from "../../js/api.js";
import { openModelForm } from "../../js/components/model-form.js";
import { $, esc } from "../../js/dom.js";
import { emit } from "../../js/events.js";
import { gb } from "../../js/format.js";
import { t } from "../../js/i18n.js";
import { state } from "../../js/state.js";
import { favButton, favFirst, saveFav } from "../../js/views/dashboard.js";
import { profileOf } from "./live.js";

const chosen = {};   // model id -> option values picked in the launcher or the drawer
export const busy = {};  // model id -> message while a start / swap / restart is under way
let drawer = null;   // {id, mode: "launch" | "restart"} while the drawer is open

const defaults = m => Object.fromEntries(m.options.map(o => [o.key, o.default]));
const firstProfile = m => Object.keys(m.profiles)[0] ?? null;
const optsOf = id => chosen[id] ??= { ...defaults(state.models[id]), ...(state.models[id].profiles[firstProfile(state.models[id])] || {}) };
const choiceLabel = (o, v) => o.choices.find(([x]) => x === v)?.[1] ?? v;

// VRAM the model needs with these options: none when its device param says cpu, else models.json / the estimate
function need(id, opts) {
  const m = state.models[id], dev = state.engines[m.engine_id]?.device_param;
  return dev && opts[dev] === "cpu" ? 0 : m.vram_mib;
}

// what a launch does: start next to the others, or swap out what is in the way (as /api/swap does:
// every model on the GPU, and whatever holds the same port)
export function verdict(id, opts, st) {
  const m = state.models[id], g = st.gpu, n = need(id, opts);
  const others = Object.entries(st.models).filter(([o, s]) => o !== id && s.pids.length && state.models[o]);
  const port = others.filter(([o]) => state.models[o].port === m.port).map(([o]) => o);
  const free = g ? g.total - g.used : 0;
  const tooBig = g && n > free;
  const stops = [...new Set([...port, ...(tooBig ? others.filter(([, s]) => s.on_gpu).map(([o]) => o) : [])])];
  const size = n == null ? t("ui.ck.vram_unknown") : n === 0 ? t("ui.ck.no_vram") : gb(n);
  if (stops.length) return { ok: false, swap: true, stops, text: t("ui.ck.stops", { size, names: stops.map(o => state.models[o].name).join(", ") }) };
  if (tooBig) return { ok: false, swap: false, stops, text: t("ui.ck.too_big", { size, free: gb(free) }) };
  return { ok: true, swap: false, stops, text: t("ui.ck.fits", { size }) };
}

const summary = (m, opts) => m.options.map(o => choiceLabel(o, opts[o.key])).join(" · ");

function row(id, st) {
  const m = state.models[id], opts = optsOf(id), v = verdict(id, opts, st), names = Object.keys(m.profiles);
  const prof = profileOf(m, opts);
  const go = v.swap ? t("ui.ck.swap") : t("ui.card.start");
  return `<div class="ck-lrow" data-launch="${esc(id)}">
    <div><div class="ck-lname">${esc(m.name)}${favButton(id)}</div><div class="ck-note">${esc(m.engine)} · ${esc(state.kinds[m.kind] || m.kind)} · :${esc(m.port)}</div></div>
    <button type="button" class="${v.swap ? "" : "primary"} ck-go" data-go="${esc(id)}"${busy[id] ? " disabled" : ""}>${esc(busy[id] || go)}</button>
    ${names.length || m.options.length ? `<div class="ck-prof">
      ${names.length ? `<select data-prof="${esc(id)}" aria-label="${esc(t("ui.ck.profile_of", { name: m.name }))}">${
        names.map(p => `<option${p === prof ? " selected" : ""}>${esc(p)}</option>`).join("")
        }${prof ? "" : `<option selected value="">${esc(t("ui.card.custom"))}</option>`}</select>` : ""}
      ${m.options.length ? `<button type="button" class="link" data-adjust="${esc(id)}">${esc(t("ui.ck.adjust"))}</button>` : ""}
    </div>` : ""}
    <div class="ck-sum">${m.options.length ? esc(summary(m, opts)) + " · " : esc(t("ui.ck.no_settings")) + " · "}<b class="${v.ok ? "ok" : "warn"}">${esc(v.text)}</b></div>
    <p class="ck-msg" data-k="msg" hidden></p>
  </div>`;
}

export function renderLaunch(st) {
  const ids = favFirst(Object.keys(state.models)).filter(id => st.models[id] && !st.models[id].pids.length);
  const g = st.gpu;
  $("#ckLaunchNote").textContent = g ? t("ui.ck.launch_note", { free: gb(g.total - g.used) }) : "";
  const box = $("#ckLaunch");
  if (box.contains(document.activeElement) && document.activeElement.tagName === "SELECT") return;  // don't close an open menu
  const msgs = Object.fromEntries([...box.querySelectorAll("[data-launch]")].map(r => [r.dataset.launch, $("[data-k=msg]", r).textContent]));
  box.innerHTML = ids.map(id => row(id, st)).join("")
    || `<p class="ck-note">${esc(t(Object.keys(state.models).length ? "ui.ck.all_running" : "ui.ck.empty"))}</p>`;
  for (const [id, text] of Object.entries(msgs)) if (text) showMsg(id, text);
  if (drawer) updateImpact(st);
}

// on each poll the drawer only refreshes what depends on the machine (free VRAM, what a launch stops)
function updateImpact(st) {
  const { id, mode } = drawer, v = verdict(id, optsOf(id), st);
  $("#ckDImpact").textContent = impact(id, mode, st);
  $("#ckDFoot .ck-dgo").textContent = t(mode === "restart" ? "ui.ck.restart_go" : v.swap ? "ui.ck.swap_go" : "ui.ck.launch_go");
}

function showMsg(id, text) {
  const el = $(`[data-launch="${id}"] [data-k=msg]`) || (drawer?.id === id && $("#ckDMsg"));
  if (!el) return;
  el.textContent = text;
  el.hidden = !text;
}

// start, swap or restart; long calls (swap and restart wait until the model answers) show their progress
async function launch(id, mode) {
  const st = state.last, opts = optsOf(id), v = verdict(id, opts, st), m = state.models[id];
  if (mode === "restart") {
    busy[id] = t("ui.ck.restarting");
  } else if (v.swap) {
    if (!confirm(t("ui.ck.swap_confirm", { name: m.name, names: v.stops.map(o => state.models[o].name).join(", ") }))) return;
    busy[id] = t("ui.ck.swapping");
  } else {
    busy[id] = t("ui.state.starting");
  }
  closeDrawer();
  renderLaunch(st);
  emit("poll");
  try {
    await api(`/api/${mode === "restart" ? "restart" : v.swap ? "swap" : "start"}/${id}`, opts);
  } catch (err) {
    delete busy[id];
    renderLaunch(state.last);
    showMsg(id, err.message);
    return;
  }
  delete busy[id];
  emit("poll");
}

// ---- drawer ----

function optionField(m, o, opts, base) {
  const changed = base && opts[o.key] !== base[o.key];
  const note = changed ? t("ui.ck.changed", { value: choiceLabel(o, base[o.key]) })
    : !base && opts[o.key] !== o.default ? t("ui.ck.default", { value: choiceLabel(o, o.default) }) : "";
  return `<label class="${changed ? "ck-changed" : ""}">${esc(o.label)}
    <select data-dopt="${esc(o.key)}">${o.choices.map(([v, l]) => `<option value="${esc(v)}"${v === opts[o.key] ? " selected" : ""}>${esc(l)}</option>`).join("")}</select>
    ${note ? `<span>${esc(note)}</span>` : ""}</label>`;
}

function impact(id, mode, st) {
  const m = state.models[id], opts = optsOf(id);
  if (mode === "restart") return t("ui.ck.restart_impact", { name: m.name });
  return verdict(id, opts, st).text;
}

function renderDrawer(st) {
  const { id, mode } = drawer, m = state.models[id], opts = optsOf(id);
  const prof = profileOf(m, opts), names = Object.keys(m.profiles);
  const base = prof ? { ...defaults(m), ...m.profiles[prof] } : null;
  const body = $("#ckDBody");
  $("#ckDName").textContent = m.name;
  $("#ckDMeta").textContent = `${m.engine} · :${m.port}`;
  body.innerHTML = (names.length ? `<label>${esc(t("ui.card.profile"))}<select data-dprof>${names.map(p =>
    `<option${p === prof ? " selected" : ""}>${esc(p)}</option>`).join("")}${prof ? "" : `<option selected value="">${esc(t("ui.card.custom"))}</option>`}</select></label>` : "")
    + m.options.map(o => optionField(m, o, opts, base)).join("")
    + `<div class="ck-impact"><b id="ckDImpact">${esc(impact(id, mode, st))}</b></div>`
    + `<p class="ck-msg" id="ckDMsg" hidden></p>`
    + `<pre class="ck-cmd" id="ckDCmd" hidden></pre>`;
  const v = verdict(id, opts, st);
  $("#ckDFoot").innerHTML = `<button type="button" class="link" data-dact="cmd">${esc(t("ui.card.command"))}</button>
    <button type="button" class="link" data-dact="edit">${esc(t("ui.card.edit"))}</button>
    <button type="button" data-dact="save">${esc(t("ui.card.save_profile"))}</button>
    ${prof ? `<button type="button" class="link" data-dact="del">${esc(t("ui.card.delete_profile"))}</button>` : ""}
    <button type="button" class="primary ck-dgo" data-dact="go">${esc(t(mode === "restart" ? "ui.ck.restart_go" : v.swap ? "ui.ck.swap_go" : "ui.ck.launch_go"))}</button>`;
}

function openDrawer(id, mode) {
  if (mode === "restart") chosen[id] = { ...defaults(state.models[id]), ...(state.last.models[id].opts || {}) };
  drawer = { id, mode };
  renderDrawer(state.last);
  document.body.classList.add("ck-adjust");
  $("#ckDrawer").setAttribute("aria-hidden", "false");
  $("#ckDBody select, #ckDFoot .ck-dgo")?.focus();
}

export function closeDrawer() {
  if (!drawer) return;
  const id = drawer.id;
  drawer = null;
  document.body.classList.remove("ck-adjust");
  $("#ckDrawer").setAttribute("aria-hidden", "true");
  $(`[data-adjust="${id}"]`)?.focus();
}

export const openRestart = id => openDrawer(id, "restart");

async function command(id) {
  const pre = $("#ckDCmd");
  pre.hidden = !pre.hidden;
  if (pre.hidden) return;
  try {
    const { argv } = await api(`/api/command/${id}`, optsOf(id));
    pre.textContent = "$ " + argv;
  } catch (err) { pre.textContent = err.message; }
}

async function saveProfile(id, del) {
  const m = state.models[id], cur = profileOf(m, optsOf(id));
  const name = del ? cur : prompt(t("ui.card.profile_prompt"), cur || "");
  if (!name || (del && !confirm(t("ui.card.profile_delete_confirm", { name })))) return;
  try {
    await api(`/api/profile/${id}`, { name, opts: del ? null : optsOf(id) });
    await emit("reload");
  } catch (err) { showMsg(id, err.message); }
}

async function toggleFav(id) {
  try {
    await saveFav(id);
    renderLaunch(state.last);
  } catch (err) { showMsg(id, err.message); }
}

export function bindLaunch() {
  $("#ckLaunch").addEventListener("change", e => {
    const id = e.target.dataset.prof;
    if (!id) return;
    const m = state.models[id];
    chosen[id] = { ...defaults(m), ...(m.profiles[e.target.value] || {}) };
    e.target.blur();
    renderLaunch(state.last);
  });
  $("#ckLaunch").addEventListener("click", e => {
    const go = e.target.closest("[data-go]")?.dataset.go;
    if (go) launch(go, "launch");
    const adj = e.target.closest("[data-adjust]")?.dataset.adjust;
    if (adj) openDrawer(adj, "launch");
    const fav = e.target.closest("[data-fav]")?.dataset.fav;
    if (fav) toggleFav(fav);
  });
  $("#ckDBody").addEventListener("change", e => {
    const { id } = drawer, m = state.models[id];
    if (e.target.matches("[data-dprof]")) chosen[id] = { ...defaults(m), ...(m.profiles[e.target.value] || {}) };
    else if (e.target.dataset.dopt) chosen[id] = { ...optsOf(id), [e.target.dataset.dopt]: e.target.value };
    e.target.blur();
    renderDrawer(state.last);
    if (drawer.mode === "launch") renderLaunch(state.last);
  });
  $("#ckDFoot").addEventListener("click", e => {
    const act = e.target.closest("[data-dact]")?.dataset.dact;
    if (!act || !drawer) return;
    const { id, mode } = drawer;
    if (act === "go") launch(id, mode);
    else if (act === "cmd") command(id);
    else if (act === "edit") { closeDrawer(); openModelForm(id); }
    else saveProfile(id, act === "del");
  });
  $("#ckDClose").addEventListener("click", closeDrawer);
  $("#ckScrim").addEventListener("click", closeDrawer);
  addEventListener("keydown", e => { if (e.key === "Escape") closeDrawer(); });
}

