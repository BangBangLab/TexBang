import { describe, expect, it } from "vitest";
import { placement, restore, turned } from "./adapters";
import { capture, cardPosition, dragBox, project, type Hit, type Mark } from "./geometry";

const box = { left: 40, top: 20, width: 60, height: 10 };
const hits: Hit[] = [
  { ...box, index: 0, page: 1 },
  { ...box, index: 1, page: 1, left: 105 },
  { ...box, index: 2, page: 1, left: 210 },
  { ...box, index: 3, page: 2 },
];

describe("reading highlights", () => {
  it("moves each side independently, including across the anchor corner", () => {
    const from = { x: 40, y: 20 }, to = { x: 35, y: 5 };
    expect(dragBox(from, to, box, "w")).toEqual({ ...box, left: 35, width: 65 });
    expect(dragBox(from, to, box, "nw")).toEqual({ left: 35, top: 5, width: 65, height: 25 });
    expect(dragBox(from, to, box, "se")).toEqual({ left: 35, top: 5, width: 5, height: 15 });
    expect(dragBox(from, to)).toEqual(dragBox(to, from));
  });

  it("snaps to content, or the nearest gap when a drag touches only whitespace", () => {
    expect(capture(box, hits.slice(0, 3))).toEqual({ hits: [0] });
    expect(capture({ ...box, top: 0 }, hits)).toEqual({ hits: [0], side: "before" });
    expect(capture({ ...box, top: 45 }, hits)).toEqual({ hits: [0], side: "after" });
    expect(capture(box, [])).toEqual({ hits: [] });
  });

  it("never invents a gap in a different column or on a remote page", () => {
    expect(capture({ ...box, top: 510 }, hits)).toEqual({ hits: [] });
    expect(capture({ ...box, left: 300 }, hits)).toEqual({ hits: [] });
    expect(capture({ left: 172, width: 20, top: 16, height: 10 }, hits)).toEqual({ hits: [] });
  });

  it("keeps the original drag through zoom, scroll and rotation but drops it on HTML reflow", () => {
    const frame = { left: 0, top: 0, width: 200, height: 400, size: "", rotation: 0 };
    for (const rotation of [0, 90, 180, 270]) {
      const page = { ...frame, rotation };
      const saved = placement(box, 3, page)!;
      expect(saved.page).toBe(3);
      const shown = restore(saved, { ...page, width: 400, height: 800, top: -35 })!;
      expect(shown.left).toBeCloseTo(80);
      expect(shown.top).toBeCloseTo(5);
      expect(shown.width).toBeCloseTo(120);
      expect(shown.height).toBeCloseTo(20);
      expect(restore(saved, { ...frame, size: "reflow" })).toBeUndefined();
    }
  });

  it("one outline spans adjacent headings and wrapped text while retaining every resize target", () => {
    const mark: Mark = { id: "m", author: "user", revision: 1, comment: null, ranges: [
      { location: "exact", element: { type: "heading" }, file: "a.tex", hits: [0] },
      { location: "exact", element: { type: "text" }, file: "a.tex", hits: [1, 2] },
    ] };
    const lines = hits.slice(0, 3).map((h, i) => ({ ...h, left: 50, top: i*20 }));
    expect(project([mark], lines)).toMatchObject([{ fragments: [0, 1], hits: [0, 1, 2], height: 54 }]);
    mark.placement = { page: 1, size: "", ...box };
    expect(project([mark], lines, () => box)).toMatchObject([{ ...box, fragments: [0, 1], hits: [0, 1, 2] }]);
    expect(project([mark], [], () => box)).toEqual([]);
  });

  it("keeps disjoint fragments, columns and pages separate", () => {
    const mark: Mark = { id: "test", author: "user", revision: 1, comment: null, ranges: [
      { location: "exact", element: { type: "text" }, file: "main.tex", hits: [0, 1, 2, 3] },
      { location: "exact", element: { type: "table" }, file: "main.tex", hits: [0, 1, 2, 3] },
    ] };
    expect(project([mark], hits).map(b => b.hits)).toEqual([[0, 1], [2], [3], [0, 1, 2], [3]]);
    expect(project([mark], [])).toEqual([]);
  });

  it("keeps the card on screen, preferring right, left, then below", () => {
    const area = { left: 100, top: 50, width: 500, height: 200 };
    expect(cardPosition(box, 160, 100, area)).toEqual({ left: 108, top: 20 });
    expect(cardPosition({ ...box, left: 390 }, 160, 100, area)).toEqual({ left: 222, top: 20 });
    expect(cardPosition({ ...box, width: 450 }, 160, 100, area)).toEqual({ left: 40, top: 38 });
  });

  it("projects normalized page rectangles through every quarter turn", () => {
    const rect = [0.125, 0.25, 0.5, 0.125];
    expect(turned(rect, 90)).toEqual([0.625, 0.125, 0.125, 0.5]);
    expect(turned(rect, 180)).toEqual([0.375, 0.625, 0.5, 0.125]);
    expect(turned(rect, 270)).toEqual([0.25, 0.375, 0.125, 0.5]);
  });
});
