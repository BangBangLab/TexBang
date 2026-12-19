/** Bottom/right Coding Agent terminal dock state, drag-resize, and viewport clamping.
 *
 *  Extracted from `App.tsx` so terminal height persistence and window/zoom
 *  clamping live in one focused hook with zero circular imports.
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type PointerEvent as ReactPointerEvent, type RefObject } from "react";
import { APPEARANCE_CHANGED, applyAppearance, currentAppearance, type TerminalPosition } from "../appearance";
import { MIN_SHELL } from "../layout";
import { keep, recallText } from "../remember";
import { toShell, viewportHeight } from "../viewport";
import { usePointerDrag } from "./usePointerDrag";
import { useViewportSize } from "./useViewport";

export const DEFAULT_TERMINAL_HEIGHT = 280;
export const MIN_TERMINAL_HEIGHT = 150;
// A phone stacks the transcript, request and composer instead of fitting
// them side by side. Leave space for both a decision and the Stop button.
const MIN_PHONE_HEIGHT = 260;
export const MIN_EDITOR_HEIGHT = 120;
export const TERMINAL_HEIGHT_KEY = "texbang.terminal.height";

function terminalHeightBounds(areaHeight: number, width: number): { minH: number; maxH: number; fallback?: number } {
  const minH = width < MIN_SHELL ? MIN_PHONE_HEIGHT : MIN_TERMINAL_HEIGHT;
  if (!Number.isFinite(areaHeight) || areaHeight <= 0) {
    return { minH, maxH: Number.POSITIVE_INFINITY };
  }
  const byRatio = Math.round(areaHeight * 0.72);
  const byRoom = Math.max(0, Math.round(areaHeight - MIN_EDITOR_HEIGHT));
  const maxH = Math.min(byRatio, byRoom);
  if (maxH <= 0) return { minH: 0, maxH: 0, fallback: Math.max(0, Math.round(areaHeight * 0.5)) };
  return { minH: Math.min(minH, maxH), maxH };
}

/** Compute the maximum allowed bottom terminal height for a workspace height,
 *  guaranteeing the editor pane keeps at least `MIN_EDITOR_HEIGHT` pixels. */
export function clampTerminalHeight(wanted: number, areaHeight: number, width = MIN_SHELL): number {
  const bounds = terminalHeightBounds(areaHeight, width);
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
  const { width, height: shellHeight } = useViewportSize();
  const [areaHeight, setAreaHeight] = useState(shellHeight);
  const [preferredHeight, setPreferredHeight] = useState<number>(() => {
    const raw = Number(recallText(TERMINAL_HEIGHT_KEY));
    return Number.isFinite(raw) && raw >= MIN_TERMINAL_HEIGHT ? raw : DEFAULT_TERMINAL_HEIGHT;
  });
  // A temporary zoom or a phone layout must not overwrite the desktop size.
  const terminalHeight = clampTerminalHeight(preferredHeight, areaHeight, width);
  const terminalHeightRef = useRef(terminalHeight);
  terminalHeightRef.current = terminalHeight;
  const { start } = usePointerDrag(projectId);

  const currentAreaHeight = useCallback(() => {
    const rectHeight = workspaceArea.current?.getBoundingClientRect().height;
    return rectHeight && rectHeight > 0 ? toShell(rectHeight) : viewportHeight();
  }, [workspaceArea]);

  useLayoutEffect(() => {
    setAreaHeight(currentAreaHeight());
  }, [currentAreaHeight, shellHeight, terminalPosition, projectId]);

  useEffect(() => {
    const onAppearance = () => {
      const fromDom = document.documentElement.dataset.terminalPosition;
      const nextPos: TerminalPosition =
        fromDom === "bottom" || fromDom === "right" ? fromDom : currentAppearance().terminalPosition;
      setTerminalPosition(nextPos);
    };
    window.addEventListener(APPEARANCE_CHANGED, onAppearance);
    return () => {
      window.removeEventListener(APPEARANCE_CHANGED, onAppearance);
    };
  }, []);

  const toggleTerminalPosition = useCallback(() => {
    const current = currentAppearance();
    const nextPos: TerminalPosition = current.terminalPosition === "bottom" ? "right" : "bottom";
    applyAppearance({ ...current, terminalPosition: nextPos });
  }, []);

  const startTerminalHeightDrag = useCallback(
    (event: ReactPointerEvent) => {
      let anchorHeight = terminalHeightRef.current;
      const bounds = terminalHeightBounds(currentAreaHeight(), width);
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
          setPreferredHeight(settled);
          if (!hitBound) return false;
          anchorHeight = settled;
          return true;
        },
        onCommit: () => {
          keep(TERMINAL_HEIGHT_KEY, String(terminalHeightRef.current));
        },
      });
    },
    [currentAreaHeight, start, width],
  );

  const nudgeTerminalHeight = useCallback(
    (delta: number) => {
      const settled = clampTerminalHeight(
        terminalHeightRef.current - delta,
        currentAreaHeight(), width,
      );
      terminalHeightRef.current = settled;
      setPreferredHeight(settled);
      keep(TERMINAL_HEIGHT_KEY, String(settled));
    },
    [currentAreaHeight, width],
  );

  const resetTerminalHeight = useCallback(() => {
    const settled = clampTerminalHeight(DEFAULT_TERMINAL_HEIGHT, currentAreaHeight(), width);
    terminalHeightRef.current = settled;
    setPreferredHeight(settled);
    keep(TERMINAL_HEIGHT_KEY, String(settled));
  }, [currentAreaHeight, width]);

  return {
    terminalPosition,
    terminalHeight,
    toggleTerminalPosition,
    startTerminalHeightDrag,
    nudgeTerminalHeight,
    resetTerminalHeight,
  };
}
