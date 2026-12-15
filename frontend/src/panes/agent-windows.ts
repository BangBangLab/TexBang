/** Pure helpers for VS Code-style multi-window Coding Agent tabs. */

import { agentName } from "../agent-name";
import type { AgentWindow } from "../api";

export const MAX_AGENT_WINDOWS = 4;

export type HorizontalRect = { left: number; right: number };

export type DropTarget = {
  /** Destination index in the array after moving `dragIndex`. */
  targetIndex: number;
  /** Index of the card whose left or right edge draws the drop indicator. */
  indicatorIndex: number;
  edge: "before" | "after";
};

/** Move item at `fromIndex` to `toIndex`, returning a new array. */
export function reorderList<T>(items: readonly T[], fromIndex: number, toIndex: number): T[] {
  if (
    fromIndex === toIndex ||
    fromIndex < 0 ||
    toIndex < 0 ||
    fromIndex >= items.length ||
    toIndex >= items.length
  ) {
    return [...items];
  }
  const next = [...items];
  const [moved] = next.splice(fromIndex, 1);
  next.splice(toIndex, 0, moved);
  return next;
}

/** Label for one agent card: adds its stable sequence number only when
 *  multiple open windows in the project share the same provider. */
export function labelForAgentWindow(
  win: Pick<AgentWindow, "provider" | "seq">,
  allWindows: readonly Pick<AgentWindow, "provider" | "seq">[],
): string {
  const base = agentName(win.provider);
  const duplicates = allWindows.filter((item) => item.provider === win.provider).length;
  return duplicates > 1 ? `${base} ${win.seq}` : base;
}

/** Choose which tab stays active after closing `closedId`. */
export function nextActiveAfterClose(
  windows: readonly { id: string }[],
  activeId: string | null,
  closedId: string,
): string | null {
  const remaining = windows.filter((w) => w.id !== closedId);
  if (remaining.length === 0) return null;
  if (activeId && activeId !== closedId && remaining.some((w) => w.id === activeId)) {
    return activeId;
  }
  const closedIndex = windows.findIndex((w) => w.id === closedId);
  const clamped = Math.max(0, Math.min(closedIndex, remaining.length - 1));
  return remaining[clamped]?.id ?? remaining[0].id;
}

/** Compute where dragging `dragIndex` horizontally to `pointerX` will insert it.
 *  Returns `null` when releasing at `pointerX` would leave the order unchanged. */
export function computeDropTarget(
  rects: readonly HorizontalRect[],
  pointerX: number,
  dragIndex: number,
): DropTarget | null {
  const count = rects.length;
  if (count < 2 || dragIndex < 0 || dragIndex >= count || !Number.isFinite(pointerX)) {
    return null;
  }

  // Insertion slot `slot` in `0..count` means placing before card `slot`
  // (or after the last card when `slot === count`).
  let slot = count;
  for (let i = 0; i < count; i += 1) {
    const mid = (rects[i].left + rects[i].right) / 2;
    if (pointerX < mid) {
      slot = i;
      break;
    }
  }

  // Dropping immediately before or after the dragged item itself is a no-op.
  if (slot === dragIndex || slot === dragIndex + 1) {
    return null;
  }

  const targetIndex = slot > dragIndex ? slot - 1 : slot;
  if (slot < count) {
    return { targetIndex, indicatorIndex: slot, edge: "before" };
  }
  return { targetIndex, indicatorIndex: count - 1, edge: "after" };
}
