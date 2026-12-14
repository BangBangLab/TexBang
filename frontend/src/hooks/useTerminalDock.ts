/** Bottom/right Coding Agent terminal dock state, drag-resize, and viewport clamping.
 *
 *  Extracted from `App.tsx` so terminal height persistence and window/zoom
 *  clamping live in one focused hook with zero circular imports.
 */

import { useCallback, useEffect, useRef, useState, type PointerEvent as ReactPointerEvent, type RefObject } from "react";
import { APPEARANCE_CHANGED, applyAppearance, currentAppearance, type TerminalPosition } from "../appearance";
import { keep, recallText } from "../remember";
import { toShell, viewportHeight } from "../viewport";
import { usePointerDrag } from "./usePointerDrag";
import { useViewportHeight } from "./useViewport";

export const DEFAULT_TERMINAL_HEIGHT = 280;
export const MIN_TERMINAL_HEIGHT = 150;
export const MIN_EDITOR_HEIGHT = 120;
export const TERMINAL_HEIGHT_KEY = "texbang.terminal.height";

function terminalHeightBounds(areaHeight: number): { minH: number; maxH: number; fallback?: number } {
  if (!Number.isFinite(areaHeight) || areaHeight <= 0) {
    return { minH: MIN_TERMINAL_HEIGHT, maxH: Number.POSITIVE_INFINITY };
  }
  const byRatio = Math.round(areaHeight * 0.72);
  const byRoom = Math.max(0, Math.round(areaHeight - MIN_EDITOR_HEIGHT));
  const maxH = Math.min(byRatio, byRoom);
  if (maxH <= 0) return { minH: 0, maxH: 0, fallback: Math.max(0, Math.round(areaHeight * 0.5)) };
  return { minH: Math.min(MIN_TERMINAL_HEIGHT, maxH), maxH };
}

/** Compute the maximum allowed bottom terminal height for a workspace height,
 *  guaranteeing the editor pane keeps at least `MIN_EDITOR_HEIGHT` pixels. */
export function clampTerminalHeight(wanted: number, areaHeight: number): number {
  const bounds = terminalHeightBounds(areaHeight);
  if (bounds.fallback !== undefined) return bounds.fallback;
  return Math.round(Math.min(Math.max(wanted, bounds.minH), bounds.maxH));
}

export function useTerminalDock(
  workspaceArea: RefObject<HTMLDivElement | null>,
  projectId?: string | null,
) {
  const [terminalPosition, setTerminalPosition] = useState<TerminalPosition>(
    () => currentAppearance().terminalPosition,
  );
  const [terminalHeight, setTerminalHeight] = useState<number>(() => {
    const raw = Number(recallText(TERMINAL_HEIGHT_KEY));
    const initial = Number.isFinite(raw) && raw >= MIN_TERMINAL_HEIGHT ? raw : DEFAULT_TERMINAL_HEIGHT;
    const areaHeight = typeof window !== "undefined" ? viewportHeight() : 900;
    return clampTerminalHeight(initial, areaHeight);
  });
  const terminalHeightRef = useRef(terminalHeight);
  terminalHeightRef.current = terminalHeight;
  const shellHeight = useViewportHeight();
  const { start } = usePointerDrag(projectId);

  const currentAreaHeight = useCallback(() => {
    const rectHeight = workspaceArea.current?.getBoundingClientRect().height;
    return rectHeight && rectHeight > 0 ? toShell(rectHeight) : viewportHeight();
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
      const fromDom = document.documentElement.dataset.terminalPosition;
      const nextPos: TerminalPosition =
        fromDom === "bottom" || fromDom === "right" ? fromDom : currentAppearance().terminalPosition;
      setTerminalPosition(nextPos);
      clampNow();
    };
    window.addEventListener(APPEARANCE_CHANGED, onAppearance);
    return () => {
      window.removeEventListener(APPEARANCE_CHANGED, onAppearance);
    };
  }, [clampNow]);

  useEffect(() => {
    clampNow();
  }, [shellHeight, clampNow]);

  useEffect(() => {
    if (terminalPosition === "bottom") clampNow();
  }, [terminalPosition, clampNow]);

  const toggleTerminalPosition = useCallback(() => {
    const current = currentAppearance();
    const nextPos: TerminalPosition = current.terminalPosition === "bottom" ? "right" : "bottom";
    applyAppearance({ ...current, terminalPosition: nextPos });
  }, []);

  const startTerminalHeightDrag = useCallback(
    (event: ReactPointerEvent) => {
      let anchorHeight = terminalHeightRef.current;
      const areaHeight = currentAreaHeight();
      const bounds = terminalHeightBounds(areaHeight);
      start(event, {
        axis: "y",
        bodyClass: "nx-dragging-row",
        onDelta: (deltaY) => {
          const wanted = anchorHeight - deltaY;
          const unrounded =
            bounds.fallback !== undefined
              ? bounds.fallback
              : Math.min(Math.max(wanted, bounds.minH), bounds.maxH);
          const hitBound = unrounded !== wanted;
          const settled = Math.round(unrounded);
          terminalHeightRef.current = settled;
          setTerminalHeight(settled);
          if (!hitBound) return false;
          anchorHeight = settled;
          return true;
        },
        onCommit: () => {
          keep(TERMINAL_HEIGHT_KEY, String(terminalHeightRef.current));
        },
      });
    },
    [currentAreaHeight, start],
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
