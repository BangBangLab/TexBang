/** Shared zoomed-shell viewport size subscription.
 *
 *  Maintains a single module-level `resize` (throttled via `onFrame`) and
 *  `APPEARANCE_CHANGED` (immediate, because UI zoom changes shell dimensions
 *  without firing `window.resize`) subscription across all mounted consumers.
 */

import { useSyncExternalStore } from "react";
import { APPEARANCE_CHANGED } from "../appearance";
import { onFrame } from "../timing";
import { viewportHeight, viewportWidth } from "../viewport";

export type ViewportSize = { width: number; height: number };

let cached: ViewportSize = { width: 0, height: 0 };
const listeners = new Set<() => void>();
let detachWindow: (() => void) | null = null;

function readSnapshot(): ViewportSize {
  if (typeof window === "undefined") return cached;
  const width = viewportWidth();
  const height = viewportHeight();
  if (cached.width !== width || cached.height !== height) {
    cached = { width, height };
  }
  return cached;
}

function notify(): void {
  readSnapshot();
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  if (listeners.size === 1 && typeof window !== "undefined") {
    const onResize = onFrame(notify);
    window.addEventListener("resize", onResize);
    window.addEventListener(APPEARANCE_CHANGED, notify);
    detachWindow = () => {
      onResize.cancel();
      window.removeEventListener("resize", onResize);
      window.removeEventListener(APPEARANCE_CHANGED, notify);
    };
  }
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0 && detachWindow) {
      detachWindow();
      detachWindow = null;
    }
  };
}

/** Subscribe to both shell width and shell height (in zoomed shell pixels). */
export function useViewportSize(): ViewportSize {
  return useSyncExternalStore(subscribe, readSnapshot, () => cached);
}

/** Subscribe to shell width only (re-renders only when shell width changes). */
export function useViewportWidth(): number {
  return useSyncExternalStore(
    subscribe,
    () => readSnapshot().width,
    () => cached.width,
  );
}

/** Subscribe to shell height only (re-renders only when shell height changes). */
export function useViewportHeight(): number {
  return useSyncExternalStore(
    subscribe,
    () => readSnapshot().height,
    () => cached.height,
  );
}
