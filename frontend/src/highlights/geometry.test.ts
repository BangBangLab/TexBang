import { describe, expect, it } from "vitest";
import { turned } from "./adapters";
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
