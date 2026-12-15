import { describe, expect, test } from "vitest";
import {
  computeDropTarget,
  labelForAgentWindow,
  nextActiveAfterClose,
  reorderList,
} from "./agent-windows";

describe("agent-windows pure helpers", () => {
  test("reorderList moves items cleanly and leaves invalid indices untouched", () => {
    expect(reorderList(["a", "b", "c", "d"], 0, 2)).toEqual(["b", "c", "a", "d"]);
    expect(reorderList(["a", "b", "c", "d"], 3, 1)).toEqual(["a", "d", "b", "c"]);
    expect(reorderList(["a", "b"], 1, 1)).toEqual(["a", "b"]);
    expect(reorderList(["a", "b"], -1, 1)).toEqual(["a", "b"]);
    expect(reorderList(["a", "b"], 0, 5)).toEqual(["a", "b"]);
  });

  test("labelForAgentWindow appends stable seq only when duplicate providers exist", () => {
    const distinct = [
      { provider: "claude" as const, seq: 1 },
      { provider: "codex" as const, seq: 1 },
      { provider: "dsh" as const, seq: 1 },
    ];
    expect(labelForAgentWindow(distinct[0], distinct)).toBe("Claude Code");
    expect(labelForAgentWindow(distinct[1], distinct)).toBe("CodeX");
    expect(labelForAgentWindow(distinct[2], distinct)).toBe("DSH");

    // Reordering duplicate Claude windows preserves their stable seq labels.
    const dupes = [
      { provider: "claude" as const, seq: 2 },
      { provider: "codex" as const, seq: 1 },
      { provider: "claude" as const, seq: 1 },
    ];
    expect(labelForAgentWindow(dupes[0], dupes)).toBe("Claude Code 2");
    expect(labelForAgentWindow(dupes[1], dupes)).toBe("CodeX");
    expect(labelForAgentWindow(dupes[2], dupes)).toBe("Claude Code 1");
  });

  test("nextActiveAfterClose preserves active tab when closing another and picks neighbor when closing active", () => {
    const wins = [{ id: "w1" }, { id: "w2" }, { id: "w3" }];
    expect(nextActiveAfterClose(wins, "w1", "w2")).toBe("w1");
    expect(nextActiveAfterClose(wins, "w2", "w2")).toBe("w3");
    expect(nextActiveAfterClose(wins, "w3", "w3")).toBe("w2");
    expect(nextActiveAfterClose([{ id: "w1" }], "w1", "w1")).toBeNull();
  });

  test("computeDropTarget calculates insertion slots and treats adjacent no-op drops as null", () => {
    const rects = [
      { left: 0, right: 100 },
      { left: 100, right: 200 },
      { left: 200, right: 300 },
    ];
    // Dragging index 0 within its own slot or immediately after itself is a no-op.
    expect(computeDropTarget(rects, 20, 0)).toBeNull();
    expect(computeDropTarget(rects, 120, 0)).toBeNull();

    // Dragging index 0 past midpoint of index 1 inserts before index 2 (targetIndex 1).
    expect(computeDropTarget(rects, 160, 0)).toEqual({
      targetIndex: 1,
      indicatorIndex: 2,
      edge: "before",
    });

    // Dragging index 0 past midpoint of last card inserts after index 2 (targetIndex 2).
    expect(computeDropTarget(rects, 280, 0)).toEqual({
      targetIndex: 2,
      indicatorIndex: 2,
      edge: "after",
    });

    // Dragging index 2 before midpoint of index 0 inserts before index 0 (targetIndex 0).
    expect(computeDropTarget(rects, 25, 2)).toEqual({
      targetIndex: 0,
      indicatorIndex: 0,
      edge: "before",
    });
  });
});
