import { annotation } from "./annotation.fixture";
import { describe, expect, it } from "vitest";
import { htmlSurface, placement, restore, turned } from "./adapters";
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

  it("distinguishes grazing a neighbouring character from including its centre", () => {
    const line = Array.from("前文字，后", (_, index) =>
      ({ ...box, left: index*10, width: 10, index, page: 1 }));
    expect(capture({ ...box, left: 7, width: 26 }, line)).toEqual({ hits: [1, 2] });
    expect(capture({ ...box, left: 7, width: 29 }, line)).toEqual({ hits: [1, 2, 3] });
    // A short drag inside one glyph and a partial word remain selectable.
    expect(capture({ ...box, left: 30, width: 3 }, line)).toEqual({ hits: [3] });
    expect(capture({ ...box, left: 0, width: 52 }, [line[1], hits[0]])).toEqual({ hits: [1, 0] });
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
    const mark: Mark = { ...annotation, id: "m", author: "user", revision: 1, comment: null, ranges: [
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
    const mark: Mark = { ...annotation, id: "test", author: "user", revision: 1, comment: null, ranges: [
      { location: "exact", element: { type: "text" }, file: "main.tex", hits: [0, 1, 2, 3] },
      { location: "exact", element: { type: "table" }, file: "main.tex", hits: [0, 1, 2, 3] },
    ] };
    expect(project([mark], hits).map(b => b.hits)).toEqual([[0, 1], [2], [3], [0, 1, 2], [3]]);
    expect(project([mark], [])).toEqual([]);
  });

  it("joins interleaved formulas and wrapped Agent ranges while keeping gutters and deletion points", () => {
    const mark: Mark = { ...annotation, id: "m", author: "agent", revision: 1, comment: null, ranges: [
      { location: "exact", element: { type: "text" }, file: "p.tex", hits: [3, 0, 2, 1] },
      { location: "exact", element: { type: "equation" }, file: "p.tex", hits: [4] },
      { location: "exact", element: { type: "text" }, file: "p.tex", hits: [5, 6, 7] },
      { location: "exact", element: { type: "gap", side: "after" }, file: "p.tex", hits: [8] },
    ] };
    const printed: Hit[] = [
      { ...box, index: 0, page: 1 },
      { ...box, index: 1, page: 1, left: 102, top: 23, width: 16, height: 7 },
      { ...box, index: 2, page: 1, left: 120 },
      { ...box, index: 3, page: 1, left: 112, top: 17, width: 5, height: 7 },
      { ...box, index: 4, page: 1, left: 183, width: 14 },
      { ...box, index: 5, page: 1, top: 37 },
      { ...box, index: 6, page: 1, left: 260 },
      { ...box, index: 7, page: 2 },
      { ...box, index: 8, page: 1, top: 37 },
    ];
    const result = project([mark], printed);
    expect(result).toHaveLength(4);
    expect(result[0]).toMatchObject({ left: 38, top: 15, width: 161, height: 34, fragments: [0, 1, 2] });
    expect(result[0].hits.sort()).toEqual([0, 1, 2, 3, 4, 5]);
    expect(result.slice(1).map(r => r.hits)).toEqual([[6], [7], [8]]);
    expect(result.at(-1)?.height).toBe(5);
  });

  it("uses the inner paragraph locator for framed lists and keeps word boundaries around math", () => {
    const frame = document.createElement("iframe");
    document.body.append(frame);
    try {
      const paper = frame.contentDocument!;
      paper.body.innerHTML = '<p data-sourcepos="1:170:1"><span class="ltx_p" data-sourcepos="1:165:12">' +
        'gain<math data-sourcepos="1:165:17"><mi>x</mi></math>later</span></p>';
      expect(htmlSurface(paper, "")!.payload).toMatchObject({ blocks: [
        { line: 165, kind: "text", text: "gain later" }, { line: 165, kind: "equation", text: "x" },
      ] });
    } finally { frame.remove(); }
  });

  it("keeps a user's mixed sentence in one resizable outline after reflow", () => {
    const mark: Mark = { ...annotation, id: "h", author: "user", revision: 1, comment: null, ranges: [
      { location: "exact", element: { type: "text" }, file: "p.tex", hits: [0, 2, 1] },
    ] };
    const withMath = [hits[0], { ...hits[1], top: 23, width: 20, height: 7 }, { ...hits[2], left: 129 }];
    expect(project([mark], withMath)).toMatchObject([{ left: 38, width: 153, hits: [0, 1, 2] }]);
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
