import { useSyncExternalStore } from "react";
import type { Mark } from "./geometry";

type Mode = "off" | "once" | "locked";
let mode: Mode = "off";
const listeners = new Set<() => void>();
let destination: { projectId: string; mark: Mark } | undefined;
let last: (() => void) | undefined;

function subscribe(notify: () => void) {
  listeners.add(notify);
  return () => { listeners.delete(notify); };
}

/** The toolbar arms either pane in this window. Only the pane that
 * finished the last selection should focus its card on unlock. */
export function setMode(next: Mode) {
  last = undefined;
  destination = undefined;
  mode = next;
  listeners.forEach(notify => notify());
}

export function toggleTool(double: boolean) {
  const focus = mode === "locked" && !double ? last : undefined;
  setMode(double ? "locked" : mode === "off" ? "once" : "off");
  focus?.();
}

export function afterSelection(focus: () => void) {
  if (mode === "locked") last = focus;
  else focus();
}

export function useTool() {
  return useSyncExternalStore(subscribe, () => mode);
}

/** The next drag replaces the lost range of this annotation, in either pane. */
export function rebindNext(projectId: string, mark: Mark) {
  setMode("once");
  destination = { projectId, mark };
}

export function binding(projectId: string, name: string) {
  if (destination?.projectId === projectId && destination.mark.document === name) return destination.mark;
}
