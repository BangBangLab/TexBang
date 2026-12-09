import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { lineFingerprint, makePreviewIntent, type HtmlSourceMap } from "../preview-navigation";
import { capturePaperPoint, findPaperTarget, indexPaper, revealPaper, sourceAt, sourceSpan } from "./html-source";

const main = "sub/主稿.tex";
const path = "甲/part.tex";
const lines = ["Heading", "same", "甲😀 Marker 右边", "display", "x=y", "end", "Caption"];
const hashes = lines.map(lineFingerprint);
const map: HtmlSourceMap = { version: 1, document: main, build: "b".repeat(64), sources: {
  "0": { path, lines: hashes, sha256: "" }, "1": { path: "乙/part.tex", lines: hashes, sha256: "" },
} };
let doc: Document;
beforeEach(() => {
  doc = document.implementation.createHTMLDocument();
  doc.body.innerHTML = '<section data-sourcepos="0:1:1"><h2>Heading</h2>' +
    '<p data-sourcepos="0:3:1">甲😀 Marker 右边</p><p data-sourcepos="1:3:1">Other file Marker</p>' +
    '<table class="ltx_equation" data-sourcepos="0:4:1-0:6:4"><tbody><tr><td><math><mi>x</mi></math></td></tr></tbody></table>' +
    '<figcaption data-sourcepos="0:7:1">Caption <a href="#elsewhere">link</a></figcaption></section>';
});
afterEach(() => vi.restoreAllMocks());

it("validates spans, resolves exact relative paths and the displayed root across edits", () => {
  expect(sourceSpan("0:3:1-1:3:4")).toBeNull();
  expect(sourceSpan("0:0:1")).toBeNull();
  expect(sourceSpan("0:4:7-0:4:6")).toBeNull();
  const index = indexPaper(doc);
  const target = makePreviewIntent(main, path, 4, 5, ["insert", ...lines].join("\n"));
  expect(findPaperTarget(index, map, target)).toBe(doc.querySelector("p"));
  expect(findPaperTarget(index, map, { ...target, path: "乙/part.tex" })).toBe(doc.querySelectorAll("p")[1]);
  expect(findPaperTarget(index, map, { ...target, path: "part.tex" })).toBeNull();
  expect(findPaperTarget(index, map, { ...target, document: "another.tex" })).toBeNull();
  expect(findPaperTarget(index, map, makePreviewIntent(main, path, 1, 0, lines.join("\n")))).toBe(doc.querySelector("h2"));
});

it("requires content agreement before using neighbouring lines for an unpublished edit", () => {
  const index = indexPaper(doc);
  const live = [...lines];
  live[2] = "\\section{UnpublishedNewHeading}";
  expect(findPaperTarget(index, map, makePreviewIntent(main, path, 3, 14, live.join("\n")))).toBeNull();
  live[2] = "甲😀 Marker changed in source";
  expect(findPaperTarget(index, map, makePreviewIntent(main, path, 3, 6, live.join("\n")))).toBe(doc.querySelector("p"));
});

function click(selector: string) {
  const point = capturePaperPoint(doc, { target: doc.querySelector(selector), clientX: 8, clientY: 10 } as unknown as MouseEvent);
  return point && sourceAt(point, map);
}
it("returns the exact word hit, keeps ordinary links native and uses an equation's source range", () => {
  const paragraph = doc.querySelector("p")!;
  Object.defineProperty(doc, "caretPositionFromPoint", { value: () => ({ offsetNode: paragraph.firstChild, offset: 6 }) });
  expect(click("p")).toMatchObject({ document: main, path, line: 3, hint: { word: "Marker", html: { column: 1, endLine: 3 } } });
  expect(click("a")).toBeNull();
  expect(click("mi")).toMatchObject({ path, line: 4, hint: { word: "", html: { endLine: 6 } } });
  expect(click("h2")).toMatchObject({ path, line: 1 });
});

it("flashes in-view gentle targets without scrolling, moves for an explicit request and cleans up", () => {
  const target = doc.querySelector("p")!;
  vi.spyOn(target, "getBoundingClientRect").mockReturnValue(new DOMRect(10, 120, 150, 34));
  const scroll = vi.fn();
  Object.defineProperties(doc.documentElement, { scrollTo: { value: scroll }, clientHeight: { value: 400 } });
  const where = makePreviewIntent(main, path, 3, 0);
  const clear = revealPaper(target, { ...where, gentle: true });
  expect(scroll).not.toHaveBeenCalled();
  expect(doc.querySelector("[data-omnitex-source-hit]")).toBeTruthy();
  clear();
  expect(doc.querySelector("[data-omnitex-source-hit]")).toBeNull();
  revealPaper(target, where)();
  expect(scroll).toHaveBeenCalledOnce();
});
