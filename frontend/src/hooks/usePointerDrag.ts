/** Shared pointer-drag lifecycle for horizontal and vertical pane dividers.
 *
 *  Centralizes `onFrame` throttling, zoomed `uiScale()` delta conversion,
 *  clamp-limit anchor resetting, `window.blur` and unmount cleanup, and
 *  `pointerup`-only commits so right-column and bottom-docked terminal
 *  resizers share one leak-free state machine.
 */

import { useCallback, useLayoutEffect, useRef, type PointerEvent as ReactPointerEvent } from "react";
import { onFrame } from "../timing";
import { uiScale } from "../viewport";

export type PointerDragSession = {
  /** Axis to track (`"x"` for column dividers, `"y"` for row dividers). */
  axis: "x" | "y";
  /** Class added to `document.body` while dragging (disables selection/transitions/iframes). */
  bodyClass: string;
  /** Called at most once per animation frame with shell-pixel delta from the anchor.
   *  Return `true` when the target hit a clamp limit so the anchor resets immediately. */
  onDelta: (deltaShellPx: number) => boolean;
  /** Called only when the drag finishes cleanly via `pointerup`. */
  onCommit?: () => void;
  /** Called whenever the drag ends (pointerup, pointercancel, blur, restart, or unmount). */
  onEnd?: () => void;
};

export function usePointerDrag(resetKey?: unknown) {
  const cancelRef = useRef<(() => void) | null>(null);

  useLayoutEffect(() => {
    return () => {
      cancelRef.current?.();
    };
  }, [resetKey]);

  const start = useCallback(
    (event: ReactPointerEvent, session: PointerDragSession) => {
      event.preventDefault();
      cancelRef.current?.();

      const coordOf = (e: { clientX: number; clientY: number }) =>
        session.axis === "x" ? e.clientX : e.clientY;
      let anchor = coordOf(event);

      const apply = (e: PointerEvent) => {
        const coord = coordOf(e);
        if (!Number.isFinite(coord)) return;
        const clamped = session.onDelta((coord - anchor) / uiScale());
        if (clamped) anchor = coord;
      };

      const move = onFrame(apply);
      let ended = false;

      const finish = (e?: PointerEvent) => {
        if (ended) return;
        ended = true;
        move.cancel();
        const committed = e?.type === "pointerup";
        if (committed) apply(e);
        document.body.classList.remove(session.bodyClass);
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", finish);
        window.removeEventListener("pointercancel", finish);
        window.removeEventListener("blur", onBlur);
        if (cancelRef.current === onBlur) cancelRef.current = null;
        if (committed) session.onCommit?.();
        session.onEnd?.();
      };

      const onBlur = () => finish();
      cancelRef.current = onBlur;
      document.body.classList.add(session.bodyClass);
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", finish);
      window.addEventListener("pointercancel", finish);
      window.addEventListener("blur", onBlur);
    },
    [],
  );

  const cancel = useCallback(() => {
    cancelRef.current?.();
  }, []);

  return { start, cancel };
}
