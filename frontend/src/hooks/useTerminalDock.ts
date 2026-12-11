/** Bottom/right Coding Agent terminal dock state, drag-resize, and viewport clamping.
 *
 *  Extracted from `App.tsx` so terminal height persistence and window/zoom
 *  clamping live in one focused hook with zero circular imports.
 */

import { useCallback, useEffect, useRef, useState, type PointerEvent as ReactPointerEvent, type RefObject } from "react";
import { APPEARANCE_CHANGED, applyAppearance, storedAppearance, type TerminalPosition } from "../appearance";
import { keep, recallText } from "../remember";
import { onFrame } from "../timing";
import { toShell, uiScale } from "../viewport";

export const DEFAULT_TERMINAL_HEIGHT = 280;
export const MIN_TERMINAL_HEIGHT = 150;
export const MIN_EDITOR_HEIGHT = 120;
export const TERMINAL_HEIGHT_KEY = "texbang.terminal.height";

/** Compute the maximum allowed bottom terminal height for a workspace height,
 *  guaranteeing the editor pane keeps at least `MIN_EDITOR_HEIGHT` pixels. */
export function clampTerminalHeight(wanted: number, areaHeight: number): number {
  if (!Number.isFinite(areaHeight) || areaHeight <= 0) {
    return Math.round(Math.max(MIN_TERMINAL_HEIGHT, wanted));
  }
  const byRatio = Math.round(areaHeight * 0.72);
  const byRoom = Math.max(0, Math.round(areaHeight - MIN_EDITOR_HEIGHT));
  const maxH = Math.min(byRatio, byRoom);
  if (maxH <= 0) return Math.max(0, Math.round(areaHeight * 0.5));
  const minH = Math.min(MIN_TERMINAL_HEIGHT, maxH);
  return Math.round(Math.min(Math.max(wanted, minH), maxH));
}

export function useTerminalDock(workspaceArea: RefObject<HTMLDivElement | null>) {
  const [terminalPosition, setTerminalPosition] = useState<TerminalPosition>(
    () => storedAppearance().terminalPosition,
  );
  const [terminalHeight, setTerminalHeight] = useState<number>(() => {
    const raw = Number(recallText(TERMINAL_HEIGHT_KEY));
    const initial = Number.isFinite(raw) && raw >= MIN_TERMINAL_HEIGHT ? raw : DEFAULT_TERMINAL_HEIGHT;
    const areaHeight = typeof window !== "undefined" ? toShell(window.innerHeight) : 900;
    return clampTerminalHeight(initial, areaHeight);
  });
  const terminalHeightRef = useRef(terminalHeight);
  terminalHeightRef.current = terminalHeight;

  const currentAreaHeight = useCallback(() => {
    const rectHeight = workspaceArea.current?.getBoundingClientRect().height;
    const rawHeight = rectHeight && rectHeight > 0 ? rectHeight : window.innerHeight;
    return toShell(rawHeight);
  }, [workspaceArea]);

  const clampNow = useCallback(() => {
    const next = clampTerminalHeight(terminalHeightRef.current, currentAreaHeight());
    if (next !== terminalHeightRef.current) {
      terminalHeightRef.current = next;
      setTerminalHeight(next);
    }
  }, [currentAreaHeight]);

  useEffect(() => {
    const onAppearance = () => {
      setTerminalPosition(storedAppearance().terminalPosition);
      clampNow();
    };
    const onResize = onFrame(() => clampNow());
    window.addEventListener(APPEARANCE_CHANGED, onAppearance);
    window.addEventListener("resize", onResize);
    return () => {
      onResize.cancel();
      window.removeEventListener(APPEARANCE_CHANGED, onAppearance);
      window.removeEventListener("resize", onResize);
    };
  }, [clampNow]);

  useEffect(() => {
    if (terminalPosition === "bottom") clampNow();
  }, [terminalPosition, clampNow]);

  const toggleTerminalPosition = useCallback(() => {
    const current = storedAppearance();
    const nextPos: TerminalPosition = current.terminalPosition === "bottom" ? "right" : "bottom";
    applyAppearance({ ...current, terminalPosition: nextPos });
  }, []);

  const startTerminalHeightDrag = useCallback(
    (event: ReactPointerEvent) => {
      event.preventDefault();
      document.body.classList.add("nx-dragging-row");
      let anchorY = event.clientY;
      let anchorHeight = terminalHeightRef.current;
      const areaHeight = currentAreaHeight();

      const applyY = (clientY: number) => {
        const wanted = anchorHeight + (anchorY - clientY) / uiScale();
        const settled = clampTerminalHeight(wanted, areaHeight);
        if (settled !== wanted) {
          anchorY = clientY;
          anchorHeight = settled;
        }
        terminalHeightRef.current = settled;
        setTerminalHeight(settled);
      };
      const move = onFrame((moveEvent: PointerEvent) => {
        applyY(moveEvent.clientY);
      });

      const up = (upEvent?: PointerEvent) => {
        move.cancel();
        if (upEvent && Number.isFinite(upEvent.clientY)) {
          applyY(upEvent.clientY);
        }
        document.body.classList.remove("nx-dragging-row");
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", up);
        window.removeEventListener("pointercancel", up);
        keep(TERMINAL_HEIGHT_KEY, String(terminalHeightRef.current));
      };
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", up);
      window.addEventListener("pointercancel", up);
    },
    [currentAreaHeight],
  );

  const nudgeTerminalHeight = useCallback(
    (delta: number) => {
      const settled = clampTerminalHeight(
        terminalHeightRef.current - delta,
        currentAreaHeight(),
      );
      terminalHeightRef.current = settled;
      setTerminalHeight(settled);
      keep(TERMINAL_HEIGHT_KEY, String(settled));
    },
    [currentAreaHeight],
  );

  const resetTerminalHeight = useCallback(() => {
    const settled = clampTerminalHeight(DEFAULT_TERMINAL_HEIGHT, currentAreaHeight());
    terminalHeightRef.current = settled;
    setTerminalHeight(settled);
    keep(TERMINAL_HEIGHT_KEY, String(settled));
  }, [currentAreaHeight]);

  return {
    terminalPosition,
    terminalHeight,
    toggleTerminalPosition,
    startTerminalHeightDrag,
    nudgeTerminalHeight,
    resetTerminalHeight,
  };
}
