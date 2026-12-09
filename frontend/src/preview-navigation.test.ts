import { describe, expect, it } from "vitest";
import { htmlLanding, lineContext, lineFingerprint, makePreviewIntent, matchingLine, scalarColumn, sourceWindow, utf16Column, wordAt } from "./preview-navigation";

describe("versioned HTML source locations", () => {
  it("uses the converter's UTF-8 hashes and Unicode scalar columns, including CRLF and astral characters", () => {
    expect(["", "hello", "甲😀乙"].map(lineFingerprint)).toEqual(["cbf29ce484222325", "a430d84680aabd0b", "fcbf431c9906c501"]);
    const target = makePreviewIntent("论文.tex", "章/一.tex", 2, 4, "before\r\n甲😀乙\rafter\n");
    expect(target.context).toEqual(lineContext(["before", "甲😀乙", "after", ""], 2, true));
    expect(target.scalar).toBe(4);
    expect(scalarColumn("普通😀中文", 4)).toBe(4);
    expect(utf16Column("普通😀中文", 4)).toBe(4);
    expect(wordAt("ordinary words", 8)).toEqual({ word: "ordinary", index: 0 });
    expect(wordAt("研究成果", 0)?.word).toBe("研究");
  });

  it("finds old lines by their neighbours across inserted lines, edits and repeated prose", () => {
    const before = ["old", "same prose", "stop", "other", "same prose", "correct context", "end"];
    const live = ["new", "intro", ...before];
    const hashes = before.map(lineFingerprint);
    expect(matchingLine(hashes, 7, lineContext(live, 7, true))).toBe(5);
    live[6] = "edited prose";
    expect(matchingLine(hashes, 7, lineContext(live, 7, true))).toBe(5);
    expect(matchingLine(hashes, 25, { start: 25, lines: [lineFingerprint("same prose")] })).toBeNull();
    expect(matchingLine(hashes, 1, { start: 1, lines: [lineFingerprint("unknown")] })).toBeNull();
  });

  it("maps back against the HTML's own text and selects only a corroborated word", () => {
    const lines = ["intro", "left", "😀 target then target again", "right", "end"];
    const hint = { word: "target", before: "target then ", after: " again", html: {
      column: 1, endLine: 3, context: lineContext(lines, 3, true),
    } };
    const live = ["inserted", ...lines].join("\n");
    expect(htmlLanding(live, 3, hint)?.range).toMatchObject({ line: 4, from: 15, to: 21 });
    expect(htmlLanding(live, 3, { ...hint, before: "", after: "" })?.range).toBeNull();
    expect(htmlLanding(live, 3, { ...hint, word: "", html: { ...hint.html, endLine: 4 } })).toMatchObject({ line: 4, end: 5, range: null });
    expect(htmlLanding("entirely different", 3, hint)).toBeNull();
  });

  it("keeps the word and its column in a bounded snippet from a long line", () => {
    const text = "left ".repeat(512) + "Marker writing";
    const at = text.indexOf("Marker") + 3;
    const intent = makePreviewIntent("paper.tex", "paper.tex", 1, at, text);
    const pdf = sourceWindow(text, at, 512);
    expect(intent.word).toBe("Marker");
    expect(intent.text).toHaveLength(256);
    expect(pdf.text.slice(pdf.column - 3, pdf.column + 3)).toBe("Marker");
    expect(intent.column).toBe(at);
  });

  it("does not jump into the space left by a deleted paragraph in the live editor", () => {
    const original = ["preceding", "", "UniqueTarget originally here.", "", "following"];
    const hint = { word: "UniqueTarget", after: " originally here.", html: {
      column: 1, endLine: 3, context: lineContext(original, 3, true),
    } };
    expect(htmlLanding("preceding\n\n\n\nfollowing", 3, hint)).toBeNull();
    expect(htmlLanding("preceding\n\nWholly rewritten.\n\nfollowing", 3, hint)).toBeNull();
    expect(htmlLanding("preceding\n\nUniqueTarget revised in place.\n\nfollowing", 3, hint)?.range).toMatchObject({ line: 3, from: 0 });
  });
});
