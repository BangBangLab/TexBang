import { uiScale } from "../viewport";

/** The browser's top layer clears scroll containers, sheets and zoomed panes
 *  without adding a wrapper or changing the control's pointer target. */
function place(tip: HTMLElement, anchor: HTMLElement) {
  const scale = tip.currentCSSZoom || uiScale();
  const box = anchor.getBoundingClientRect();
  const pane = anchor.closest(".nx-settings-pane")?.getBoundingClientRect();
  const gap = 8 * scale;
  const left = Math.max(0, pane?.left ?? 0) + gap;
  const right = Math.min(innerWidth, pane?.right ?? innerWidth) - gap;
  tip.style.maxWidth = `${Math.min(300, (right - left) / scale)}px`;
  const { width, height } = tip.getBoundingClientRect();
  const center = (box.left + box.right) / 2;
  const x = Math.max(left, Math.min(center - width / 2, right - width));
  const above = box.top - gap - height;
  const below = box.bottom + gap;
  const down = above < gap || (tip.hasAttribute("data-below") && below + height <= innerHeight - gap);
  const y = Math.max(gap, Math.min(down ? below : above, innerHeight - height - gap));
  tip.dataset.side = down ? "bottom" : "top";
  tip.style.left = `${x / scale}px`;
  tip.style.top = `${y / scale}px`;
  tip.style.setProperty("--tip-anchor", `${(center - x) / scale}px`);
}

/** One listener set covers the shell, menus in portals and newly mounted
 *  controls. Only the active control needs observing. Its title remains
 *  the non-JS fallback and is restored as soon as the pointer leaves. */
export function installTooltips() {
  if (!HTMLElement.prototype.showPopover) return;
  const shared = document.createElement("div");
  shared.id = "nx-control-tip";
  shared.className = "nx-tip";
  shared.popover = "manual";
  shared.role = "tooltip";
  const text = document.createElement("span");
  shared.append(text);
  document.body.append(shared);

  let current: HTMLElement | null = null;
  let tip: HTMLElement = shared;
  let title: string | null = null;
  let timer: number | undefined;
  let warmUntil = 0;
  let keyboard = false;
  let pressed = false;

  function hide() {
    pressed = false;
    clearTimeout(timer);
    if (tip.matches(":popover-open")) {
      tip.hidePopover();
      warmUntil = performance.now() + 450;
    }
    if (current && tip === shared) {
      const ids = current.getAttribute("aria-describedby")?.split(/\s+/) ?? [];
      if (ids.includes(shared.id)) {
        const rest = ids.filter((id) => id !== shared.id).join(" ");
        if (rest) current.setAttribute("aria-describedby", rest);
        else current.removeAttribute("aria-describedby");
      }
    }
  }

  function leave() {
    hide();
    changes.disconnect();
    size.disconnect();
    if (current && title && current.getAttribute("title") === "") current.title = title;
    title = current = null;
  }

  function show() {
    if (!tip.isConnected || !current?.getClientRects().length) return leave();
    if (tip === shared) {
      const message = title || current.getAttribute("aria-label");
      if (!message) return leave();
      text.textContent = message;
      if (message !== current.getAttribute("aria-label")) {
        const ids = current.getAttribute("aria-describedby")?.split(/\s+/) ?? [];
        if (!ids.includes(shared.id)) current.setAttribute("aria-describedby", [...ids, shared.id].join(" "));
      }
    }
    if (!tip.matches(":popover-open")) tip.showPopover();
    place(tip, current);
  }

  const changes = new MutationObserver(() => {
    // React may replace the title while hovered, e.g. when a task ends.
    if (!current) return;
    if (title && !current.hasAttribute("title")) return leave();
    if (current.title) {
      title = current.title;
      current.title = "";
    }
    if (tip.matches(":popover-open")) show();
  });
  const size = new ResizeObserver(() => {
    if (!current?.getClientRects().length) leave();
    else if (tip.matches(":popover-open")) place(tip, current);
  });

  function enter(target: EventTarget | null, focus: boolean) {
    const anchor = target instanceof Element
      ? target.closest<HTMLElement>("[title], button[aria-label], button[aria-describedby]") : null;
    if (anchor === current && keyboard === focus) return;
    leave();
    if (!(anchor instanceof HTMLElement) || anchor instanceof HTMLIFrameElement) return;
    const own = anchor.querySelector<HTMLElement>(":scope > .nx-tip");
    if (!own && !anchor.title && (anchor.textContent?.trim() || !anchor.getAttribute("aria-label"))) return;
    current = anchor;
    keyboard = focus;
    tip = own ?? shared;
    title = anchor.title;
    // An empty title also suppresses an ancestor's native hover bubble.
    if (title) anchor.title = "";
    changes.observe(anchor, { attributes: true, attributeFilter: ["title", "aria-label"] });
    size.observe(anchor);
    timer = window.setTimeout(show, focus ? 0 : performance.now() < warmUntil ? 80 : 350);
  }

  document.addEventListener("pointerover", (event) => {
    if (event.pointerType === "mouse" && !event.buttons) enter(event.target, false);
  }, true);
  document.addEventListener("pointerout", (event) => {
    if (current && !keyboard && !(event.relatedTarget instanceof Node && current.contains(event.relatedTarget))) leave();
  }, true);
  document.addEventListener("focusin", (event) => {
    if (event.target instanceof HTMLElement && event.target.matches(":focus-visible:not(input, textarea)")) {
      enter(event.target, true);
    }
  }, true);
  document.addEventListener("focusout", () => { if (keyboard) leave(); }, true);
  document.addEventListener("pointerdown", () => {
    hide();
    pressed = !!current;
  }, true);
  document.addEventListener("pointermove", (event) => {
    // Moving over a control again after a click need not cross its edge.
    if (!pressed || !current || event.buttons || event.pointerType !== "mouse") return;
    pressed = false;
    if (current.getAttribute("aria-expanded") !== "true") timer = window.setTimeout(show, 350);
  }, true);
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (keyboard && current === event.target && tip.matches(":popover-open")) event.preventDefault();
    hide();
  }, true);
  document.addEventListener("scroll", (event) => {
    if (current && event.target instanceof Node && event.target.contains(current)) leave();
  }, true);
  window.addEventListener("resize", leave);
  window.addEventListener("blur", leave);
}
