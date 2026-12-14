import { describe, expect, it } from "vitest";
import {
  commentStart,
  DISPLAY_MATH_HOVER_ENVIRONMENTS,
  isEscaped,
  isMathEnvironment,
  MATH_ENVIRONMENTS,
  SECTION_LEVELS,
  stripComment,
  VERBATIM_ENVIRONMENTS,
} from "./latex-syntax";
import { skippedLines } from "./panes/spell-scan";
import { mathAt } from "./panes/math-hover";
import { outline } from "./outline";
import { foldRanges } from "./folds";
import { Text } from "@codemirror/state";

describe("latex-syntax shared lexical helpers", () => {
  it("detects escaped characters across odd/even backslash runs", () => {
    expect(isEscaped("\\%", 1)).toBe(true);
    expect(isEscaped("\\\\%", 2)).toBe(false);
    expect(isEscaped("\\\\\\%", 3)).toBe(true);
    expect(isEscaped("%", 0)).toBe(false);
  });

  it("locates and strips unescaped TeX comments while preserving literal percent", () => {
    expect(commentStart("plain text")).toBe(-1);
    expect(commentStart("50\\% gain")).toBe(-1);
    expect(commentStart("50\\% gain % note")).toBe(10);
    expect(stripComment("50\\% gain % note")).toBe("50\\% gain ");
    expect(stripComment("break\\\\% comment")).toBe("break\\\\");
  });

  it("shares verbatim and math environment sets across scanners", () => {
    expect(VERBATIM_ENVIRONMENTS.has("comment")).toBe(true);
    expect(VERBATIM_ENVIRONMENTS.has("verbatim*")).toBe(true);
    expect(MATH_ENVIRONMENTS.has("alignat")).toBe(true);
    expect(isMathEnvironment("align*")).toBe(true);
    expect(isMathEnvironment("itemize")).toBe(false);
    expect(SECTION_LEVELS.section).toBe(2);
    expect(SECTION_LEVELS.subparagraph).toBe(6);
    expect(DISPLAY_MATH_HOVER_ENVIRONMENTS).toContain("alignat*");
    expect(DISPLAY_MATH_HOVER_ENVIRONMENTS).toContain("displaymath");
  });

  it("skips \\begin{comment} blocks during spell scanning", () => {
    const lines = [
      "Real prose.",
      "\\begin{comment}",
      "mispelled wurd inside comment",
      "\\end{comment}",
      "More prose.",
    ];
    const skipped = skippedLines(lines);
    expect(skipped.has(3)).toBe(true);
    expect(skipped.has(1)).toBe(false);
    expect(skipped.has(5)).toBe(false);
  });

  it("recognizes extended math environments in mathAt hover detection without shadowing enclosing display math", () => {
    const text = "\\begin{alignat*}{2}\n  a &= b\n\\end{alignat*}";
    const span = mathAt(text, text.indexOf("a &= b") + 2);
    expect(span).not.toBeNull();
    expect(span?.display).toBe(true);

    const wrapped = "\\[ x + \\begin{aligned} a &= b \\end{aligned} \\]";
    const outer = mathAt(wrapped, wrapped.indexOf("a &= b") + 2);
    expect(outer).not.toBeNull();
    expect(outer?.body).toContain("x +");
  });

  it("tracks verbatim environments in spell-scan so stray tags inside \\begin{comment} do not disable spellcheck", () => {
    const lines = [
      "First prose.",
      "\\begin{comment}",
      "\\begin{itemize}",
      "\\[ unclosed math",
      "% \\end{comment} not closed here",
      "\\end{comment}",
      "Trailing prose after comment.",
    ];
    const skipped = skippedLines(lines);
    expect(skipped.has(1)).toBe(false);
    expect(skipped.has(3)).toBe(true);
    expect(skipped.has(4)).toBe(true);
    expect(skipped.has(7)).toBe(false);
  });

  it("shares verbatim environments and stripComment consistently in outline and folds", () => {
    const src = [
      "\\section{Real 50\\% title} % \\section{Ignored}",
      "\\begin{verbatim*}",
      "\\section{Inside Verbatim Star}",
      "\\end{verbatim*}",
      "Body line.",
    ].join("\n");
    const headings = outline(src);
    expect(headings.map((h) => h.title)).toEqual(["Real 50% title"]);
    const folds = foldRanges(Text.of(src.split("\n")));
    expect(folds.has(1)).toBe(true);
    expect(folds.has(2)).toBe(true);
  });
});
