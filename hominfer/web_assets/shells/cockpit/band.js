// The machine strip, on every page: GPU busy, VRAM split by model, temperature, power, RAM, CPU, and the
// global state light. Numbers are big enough to read from across the room.
import { $, esc } from "../../js/dom.js";
import { decimal, gb } from "../../js/format.js";
import { t } from "../../js/i18n.js";
import { state } from "../../js/state.js";
import { vramSegments } from "../../js/views/dashboard.js";

const RECENT_S = 600;  // an alarm event counts for ten minutes
const POWER_MAX_W = 600;  // scale of the power reading when the card reports no limit
const TEMP_MAX_C = 100;  // top of the temperature meter: nvidia-smi reports no absolute limit
const RED_AT = 80;  // the two top segments of a meter are red (shell.css)

// ok / warn / err from a value and its two thresholds (exceeded, not just reached)
const level = (v, warn, err) => v > err ? "err" : v > warn ? "warn" : "ok";

// the global light: alarm = a model crashed or an alarm event in the last ten minutes;
// warning = Windows reserves more GPU memory than the card has, or VRAM above 90 %
export function globalState(st) {
  const g = st.gpu;
  if (Object.values(st.models).some(m => m.state === "error")
    || state.events.some(e => e.level === "alarm" && st.time - e.t < RECENT_S)) return "alarm";
  const win = (g?.processes || []).reduce((n, p) => n + p.bytes, 0) / 2 ** 20;
  return g && (win > g.total || g.used / g.total > 0.9) ? "warn" : "ok";
}

const stat = (value, unit, label, lvl = "ok", cls = "") =>
  `<div class="ck-stat ${cls} ${lvl}"><div class="ck-v">${esc(value)}<small>${esc(unit)}</small></div>`
  + `<div class="ck-k">${esc(label)}</div></div>`;

// a reading with a known maximum: a ten-segment level meter beside the number, one segment per started 10 %
const meter = (value, unit, label, pct, cls = "") =>
  `<div class="ck-stat ck-metered ${cls} ${level(pct, RED_AT, RED_AT)}">`
  + `<div class="ck-meter" style="--lit:${Math.min(10, Math.max(0, Math.ceil(pct / 10)))}"></div>`
  + `<div><div class="ck-v">${esc(value)}<small>${esc(unit)}</small></div>`
  + `<div class="ck-k">${esc(label)}</div></div></div>`;

function vram(st) {
  const g = st.gpu;
  const segs = vramSegments(st);
  const lvl = level(g.used / g.total * 100, 80, 95);
  return `<div class="ck-stat ck-vram ${lvl}">
    <div class="ck-vtop"><span>VRAM <b>${esc(decimal(g.used / 1024))}</b> / ${esc(gb(g.total))}</span><span>${esc(t("ui.ck.free"))} <b>${esc(gb(g.total - g.used))}</b></span></div>
    <div class="ck-vbar" style="--lit:${Math.min(20, Math.ceil(g.used / g.total * 20))}"></div>
    <div class="ck-vsplit" role="img" aria-label="${esc(segs.map(([n, v]) => `${n} ${gb(v)}`).join(", "))}">${
      segs.map(([, v, c]) => `<span style="width:${v / g.total * 100}%;background:${c}"></span>`).join("")}</div>
    <div class="ck-vlegend">${segs.map(([n, v, c]) =>
      `<span><i style="background:${c}"></i>${esc(n)} <b>${esc(decimal(v / 1024))}</b></span>`).join("")
      }</div>
  </div>`;
}

export function updateBand(st) {
  const g = st.gpu, ram = st.ram, cpu = Math.round(st.cpu.pct);
  const parts = [];
  if (g) {
    const name = g.name.replace("NVIDIA GeForce ", "").replace(" Graphics", "");
    parts.push(stat(g.util != null ? String(Math.round(g.util)) : "–", "%", t("ui.ck.gpu_busy", { name }), "ok", "ck-hero"));
    parts.push(vram(st));
    if (g.temp != null) parts.push(meter(String(Math.round(g.temp)), "°C", t("ui.ck.gpu_temp"), g.temp / TEMP_MAX_C * 100));
    if (g.power != null) {
      const max = g.power_max || POWER_MAX_W;
      parts.push(meter(String(Math.round(g.power)), "W", t("ui.ck.power_of", { max: Math.round(max) }), g.power / max * 100));
    }
  } else {
    parts.push(`<div class="ck-stat"><div class="ck-k">${esc(t("ui.sys.no_gpu"))}</div></div>`);
  }
  parts.push(meter(decimal(ram.used_mib / 1024), "GB", t("ui.ck.ram_of", { total: gb(ram.total_mib) }),
    ram.used_mib / ram.total_mib * 100, "ck-opt"));
  parts.push(meter(String(cpu), "%", t("ui.ck.cpu_of", { n: st.cpu.count }), cpu, "ck-opt"));
  $("#ckMachine").innerHTML = parts.join("");
  const s = globalState(st);
  $("#ckLight").className = "ck-light " + s;
  $("#ckStateText").textContent = t("ui.ck.state." + s);
}
