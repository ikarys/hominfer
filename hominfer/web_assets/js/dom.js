export const $ = (s, el = document) => el.querySelector(s);

export const esc = s => String(s ?? "").replace(/[&<>"']/g,
  c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// Redraw a block in place: only the nodes that changed are touched, so a hover or the keyboard focus survives
export function repaint(el, html) {
  const fresh = el.cloneNode(false);
  fresh.innerHTML = html;
  sync(el, fresh);
}
function sync(a, b) {
  if (a.isEqualNode(b)) return;
  if (a.nodeType !== 1 || a.nodeName !== b.nodeName) return a.replaceWith(b);
  for (const { name } of [...a.attributes]) if (!b.hasAttribute(name)) a.removeAttribute(name);
  for (const { name, value } of b.attributes) if (a.getAttribute(name) !== value) a.setAttribute(name, value);
  if (a.childNodes.length !== b.childNodes.length) return a.replaceChildren(...b.childNodes);
  const next = [...b.childNodes];
  [...a.childNodes].forEach((n, i) => sync(n, next[i]));
}
