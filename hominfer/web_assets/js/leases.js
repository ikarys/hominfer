// Who holds a model (GET /api/status, `leases`), and the confirmation before stopping one
import { t } from "./i18n.js";
import { state } from "./state.js";

const HELD = ["loading", "ready"];
const holdersOf = (id, st) =>
  [...new Set((st?.leases || []).filter(l => l.model === id && HELD.includes(l.state)).map(l => l.holder))].join(", ");

// "In use by a, b · 2 waiting in the queue", "" for a model without a lease (plain text: escape it)
export function leaseText(id, st) {
  const holders = holdersOf(id, st), n = st.leases.filter(l => l.state === "queued").length;
  return !holders ? "" : n ? t("ui.card.leased_queue", { holders, n }) : t("ui.card.leased", { holders });
}

// -> the body of /api/stop, or null when the user gives up. Only leases named in the question are forced.
export function confirmStop(id) {
  const name = state.models[id].name, holders = holdersOf(id, state.last);
  if (!holders) return confirm(t("ui.card.stop_confirm", { name })) ? {} : null;
  return confirm(t("ui.card.stop_leased_confirm", { name, holders })) ? { force: true } : null;
}
