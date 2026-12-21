// The small "i" next to a figure: its explanation shows on hover, on keyboard focus and on tap. One bubble for the
// whole page, outside the blocks that are redrawn or that scroll, so it is neither wiped nor clipped.
import { esc } from "../../js/dom.js";
import { t } from "../../js/i18n.js";

// not a <button>: it triggers nothing, and every theme restyles buttons
export const info = text => text ? `<span class="ck-i" role="img" tabindex="0" aria-label="${esc(text)}">i</span>` : "";
// same from a locale key; nothing while the running launcher does not know the key yet
export const hint = key => info(t(key) === key ? "" : t(key));

const bubble = document.createElement("div");
bubble.className = "ck-bubble";
bubble.hidden = true;
bubble.setAttribute("aria-hidden", "true");  // the "i" label already says it
document.body.append(bubble);

const hide = () => { bubble.hidden = true; };
function show(e) {
  const i = e.target.closest?.(".ck-i");
  if (!i) return hide();
  bubble.textContent = i.getAttribute("aria-label");
  bubble.hidden = false;
  const r = i.getBoundingClientRect(), w = bubble.offsetWidth, h = bubble.offsetHeight;
  bubble.style.left = Math.max(8, Math.min(r.left - 12, innerWidth - w - 8)) + "px";
  bubble.style.top = (r.bottom + 8 + h > innerHeight ? r.top - 8 - h : r.bottom + 8) + "px";
}
document.addEventListener("mouseover", show);
document.addEventListener("focusin", show);
document.addEventListener("focusout", hide);
document.documentElement.addEventListener("mouseleave", hide);
document.addEventListener("scroll", hide, true);
document.addEventListener("keydown", e => { if (e.key === "Escape") hide(); });
