// Cockpit home: live panels of the running models (left), Launch and events (right), engine log (bottom drawer).
import { api } from "../../js/api.js";
import { eventItems, pollEvents } from "../../js/components/event-log.js";
import { $, esc } from "../../js/dom.js";
import { emit } from "../../js/events.js";
import { t } from "../../js/i18n.js";
import { confirmStop } from "../../js/leases.js";
import { state } from "../../js/state.js";
import { renderWindowsGpu } from "../../js/views/dashboard.js";
import { updateBand } from "./band.js";
import { bindLaunch, openRestart, renderLaunch } from "./launch.js";
import { addLive, bindLive, isLive, liveSince, renderCharts, renderLive } from "./live.js";
import { parseLogLine } from "./logline.js";

const EVENTS_SHOWN = 200, LOG_LINES = 500, LIVE_MS = 1000;
const onHome = () => !!$("#ckLive");
let level = "", logId = null, logPicked = false, logBusy = false, logShown = null;

export function build() {
  if (!onHome()) return;
  const ids = Object.keys(state.models);
  if (!state.models[logId]) { logId = ids[0] ?? null; logPicked = false; }
  $("#ckLogPick").innerHTML = ids.map(id => `<option value="${esc(id)}"${id === logId ? " selected" : ""}>${esc(state.models[id].name)}</option>`).join("");
  $("#ckLive").innerHTML = "";  // rebuilt by the next render with the new config
  if (state.last) render(state.last);
}

// engine output of one model: the last line in the bar, the whole tail when the drawer is open
async function refreshLog() {
  const id = logId, box = $("#ckProcLog");
  if (!id || logBusy) return;
  $("#ckLogName").textContent = state.models[id].name;
  logBusy = true;
  try {
    const { log } = await api(`/api/logs/${id}`);
    if (id !== logId) return;
    const lines = log.split("\n").filter(l => l.trim());
    $("#ckLast").textContent = lines.length ? parseLogLine(lines.at(-1)).msg : "";
    const key = id + "\0" + log;
    if (key === logShown) return;  // unchanged: keep the DOM and the scroll position
    logShown = key;
    const s = state.last?.models[id];
    const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 20;
    let prev = "";
    box.innerHTML = lines.length ? lines.slice(-LOG_LINES).map(l => {
      const p = parseLogLine(l, prev);
      prev = p.level;
      return `<li class="ev${p.level ? " ev-" + p.level : ""}"><time>${esc(p.time)}</time><span class="ev-mark"></span><span>${esc(p.msg)}</span></li>`;
    }).join("") : `<li class="meta">${esc(t(s?.managed === false && s?.pids.length ? "ui.card.external_logs" : "ui.card.no_logs"))}</li>`;
    if (atBottom) box.scrollTop = box.scrollHeight;
  } catch { /* the header reports a dead launcher */ }
  finally { logBusy = false; }
}

function render(st) {
  state.last = st;
  updateBand(st);
  if (!onHome()) return;
  if (!logPicked) {  // follow a running model until one is picked by hand
    const live = Object.keys(state.models).find(id => st.models[id] && isLive(st.models[id]));
    if (live && live !== logId) { logId = live; $("#ckLogPick").value = live; }
  }
  renderLive(st);
  renderLaunch(st);
  if (st.gpu) renderWindowsGpu(st.gpu); else $("#winGpu").hidden = true;
  if (logId && (st.models[logId]?.pids.length || $("#ckLogbar").open)) refreshLog();
}

function renderEvents() {
  $("#ckEvents").innerHTML = eventItems(EVENTS_SHOWN, level) || `<li class="meta">${esc(t("ui.events.empty"))}</li>`;
}

// the header only says something when the launcher stops answering
export async function poll() {
  try {
    const [st] = await Promise.all([api("/api/status"), pollEvents()]);
    $("#conn").textContent = "";
    if (onHome()) renderEvents();
    if (st.ready) render(st);
  } catch {
    $("#conn").textContent = t("ui.conn.down");
  }
}

async function copy(button) {
  try {
    await navigator.clipboard.writeText(button.dataset.copy);
    const was = button.innerHTML;
    button.textContent = t("ui.card.copied");
    setTimeout(() => { button.innerHTML = was; }, 1500);
  } catch { /* no clipboard (plain http on the LAN): the URL stays visible */ }
}

async function runAction(id, act, button) {
  if (act === "restart") return openRestart(id);
  const body = confirmStop(id);
  if (!body) return;
  button.disabled = true;
  try { await api(`/api/stop/${id}`, body); } catch (err) { $("#conn").textContent = err.message; }
  emit("poll");
}

// the per-second series: only what is new since the last point (the first call gets the last 15 minutes)
let liveBusy = false;
async function pollLive() {
  if (liveBusy || document.hidden) return;
  liveBusy = true;
  try {
    addLive(await api(`/api/live?since=${liveSince()}`));
    renderCharts();
  } catch { /* the header reports a dead launcher */ }
  finally { liveBusy = false; }
}

if (onHome()) {
  bindLaunch();
  bindLive();
  pollLive();
  setInterval(pollLive, LIVE_MS);
  $("#ckLive").addEventListener("click", e => {
    const ep = e.target.closest("[data-copy]");
    if (ep) return copy(ep);
    const b = e.target.closest("[data-run-act]");
    if (b) runAction(b.closest("[data-run]").dataset.run, b.dataset.runAct, b);
  });
  $("#ckFilters").addEventListener("click", e => {
    const b = e.target.closest("[data-level]");
    if (!b) return;
    level = b.dataset.level;
    document.querySelectorAll("#ckFilters button").forEach(x => x.setAttribute("aria-pressed", x === b));
    renderEvents();
  });
  $("#ckLogPick").addEventListener("change", e => {
    logId = e.target.value;
    logPicked = true;
    logShown = null;
    refreshLog();
  });
  $("#ckLogbar").addEventListener("toggle", () => { if ($("#ckLogbar").open) { logShown = null; refreshLog(); } });
}
