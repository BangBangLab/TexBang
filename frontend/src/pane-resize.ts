import { useLayoutEffect, useRef, type PointerEvent as ReactPointer, type RefObject } from "react";
import { dragBounds, type Divider, type Widths } from "./layout";
import { keep } from "./remember";
import { onFrame } from "./timing";
import { toShell, uiScale } from "./viewport";

export const DEFAULT_WIDTHS: Widths = { rail: 240, editor: 0.5, chat: 380 };

/** Pointer and keyboard movement share bounds, direction and storage units. */
export function resizeStep(which: Divider, widths: Widths, pair: number, settled: number): Widths {
  if (which === "split") return pair > 0 ? { ...widths, editor: settled / pair } : widths;
  return { ...widths, [which]: settled };
}

type Pane = RefObject<HTMLDivElement | null>;

export function usePaneResize(
  projectId: string | null, widths: Widths, setWidths: (next: Widths) => void,
  editor: Pane, pdf: Pane, minPair: number,
) {
  const current = useRef(widths);
  current.current = widths;
  const cancel = useRef<(() => void) | null>(null);
  useLayoutEffect(() => () => cancel.current?.(), [projectId]);

  const save = () => {
    if (projectId) keep(`nexttex.widths.${projectId}`, current.current);
  };
  const update = (next: Widths) => {
    current.current = next;
    setWidths(next);
  };
  const measure = (which: Divider) => {
    const left = toShell(editor.current?.getBoundingClientRect().width ?? 0);
    const pair = left + toShell(pdf.current?.getBoundingClientRect().width ?? 0);
    let anchor = which === "split" ? left : current.current[which];
    const { min, max } = dragBounds(which, { pair, anchorWidth: anchor, minPair });
    return (delta: number) => {
      const wanted = anchor + (which === "chat" ? -delta : delta);
      const settled = Math.min(Math.max(wanted, min), max);
      update(resizeStep(which, current.current, pair, settled));
      // At a limit, reversing direction should move the divider immediately.
      if (settled === wanted) return false;
      anchor = settled;
      return true;
    };
  };
  const startDrag = (which: Divider) => (event: ReactPointer) => {
    event.preventDefault();
    cancel.current?.();
    const step = measure(which);
    let x = event.clientX;
    const apply = (e: PointerEvent) => {
      if (step((e.clientX - x) / uiScale())) x = e.clientX;
    };
    const move = onFrame(apply);
    const end = (e?: PointerEvent) => {
      move.cancel();
      if (e?.type === "pointerup") apply(e);
      document.body.classList.remove("nx-dragging");
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", end);
      window.removeEventListener("pointercancel", end);
      window.removeEventListener("blur", blur);
      cancel.current = null;
      if (e) save();
    };
    const blur = () => end();
    cancel.current = blur;
    document.body.classList.add("nx-dragging");
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", end);
    window.addEventListener("pointercancel", end);
    window.addEventListener("blur", blur);
  };
  const nudge = (which: Divider) => (delta: number) => {
    measure(which)(delta);
    save();
  };
  const resetWidth = (which: keyof Widths) => {
    update({ ...current.current, [which]: DEFAULT_WIDTHS[which] });
    save();
  };
  return { startDrag, nudge, resetWidth };
}
