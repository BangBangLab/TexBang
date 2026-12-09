import { caretAt } from "./preview-caret";
import { previewWheelDelta, scaleWithWheel } from "./preview-zoom";

export function applyHtmlZoom(doc: Document, scale: number) {
  const root = doc.documentElement;
  root.style.setProperty("--nexttex-paper-zoom", String(scale));
  root.toggleAttribute("data-nexttex-reflow", scale !== 1);
}

/** Use a text position when the paper can wrap differently at the next scale. */
function anchorAt(doc: Document, x: number, y: number): Element | Range {
  const element = doc.elementFromPoint(x, y);
  const caret = caretAt(doc, x, y);
  if (caret && caret.node.nodeType === Node.TEXT_NODE && element?.contains(caret.node)) {
    const range = doc.createRange();
    range.setStart(caret.node, caret.offset);
    range.collapse(true);
    const box = range.getBoundingClientRect();
    if (box.height > 0 && y >= box.top && y <= box.bottom) return range;
  }
  return element && element !== doc.documentElement ? element : doc.body;
}

export function bindHtmlZoom(doc: Document, zoom: { current: number }) {
  const view = doc.defaultView;
  if (!view || !doc.body) return;
  const root = doc.scrollingElement ?? doc.documentElement;
  let pending: { delta: number; x: number; y: number } | null = null;
  let frame = 0;

  const apply = () => {
    frame = 0;
    const gesture = pending;
    pending = null;
    if (!gesture) return;
    const { delta, x, y } = gesture;
    const next = scaleWithWheel(zoom.current, delta);
    if (next === zoom.current) return;

    const anchor = anchorAt(doc, x, y);
    const from = anchor.getBoundingClientRect();
    applyHtmlZoom(doc, next);
    zoom.current = next;
    const to = anchor.getBoundingClientRect();
    const atY = to.top + (y - from.top) * (from.height ? to.height / from.height : 1);
    root.scrollBy({ top: atY - y, behavior: "instant" });
  };

  const wheel = (event: WheelEvent) => {
    const delta = previewWheelDelta(event);
    if (delta === null) return;
    event.preventDefault();
    pending = { delta: (pending?.delta ?? 0) + delta, x: event.clientX, y: event.clientY };
    if (!frame) frame = view.requestAnimationFrame(apply);
  };
  // A wheel event inside an iframe never reaches the parent pane.
  doc.addEventListener("wheel", wheel, { passive: false });
  return () => {
    doc.removeEventListener("wheel", wheel);
    if (frame) view.cancelAnimationFrame(frame);
  };
}
