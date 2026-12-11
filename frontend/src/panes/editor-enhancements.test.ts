import { Text } from "@codemirror/state";
import { StreamLanguage, ensureSyntaxTree } from "@codemirror/language";
import { EditorState } from "@codemirror/state";
import { describe, expect, it } from "vitest";

import { bibtexMode } from "./bibtex-mode";
import { findMatchingEnvironment } from "./env-matching";
import { leadingIndentOffsets } from "./indent-guides";
import {
  ARG_COLORED,
  STRUCTURAL_BOLD,
  optionalBracketAfter,
  scanDisplayMathSpans,
} from "./latex-families";

describe("environment pair matching", () => {
  it("matches nested same-name environments and ignores commented tags", () => {
    const src = [
      "\\begin{itemize}",
      "  \\item outer",
      "  \\begin{itemize}",
      "    % \\end{itemize} commented out",
      "    \\item inner",
      "  \\end{itemize}",
      "\\end{itemize}",
    ].join("\n");
    const doc = Text.of(src.split("\n"));

    // Cursor on outer `\begin{itemize}` matches line 7, not line 6.
    const outerMatch = findMatchingEnvironment(doc, 3);
    expect(outerMatch?.matched).toBe(true);
    if (outerMatch?.matched) {
      expect(doc.lineAt(outerMatch.open.from).number).toBe(1);
      expect(doc.lineAt(outerMatch.close.from).number).toBe(7);
    }

    // Cursor on inner `\end{itemize}` matches line 3, skipping commented line 4.
    const line6 = doc.line(6);
    const innerMatch = findMatchingEnvironment(doc, line6.from + 4);
    expect(innerMatch?.matched).toBe(true);
    if (innerMatch?.matched) {
      expect(doc.lineAt(innerMatch.open.from).number).toBe(3);
      expect(doc.lineAt(innerMatch.close.from).number).toBe(6);
    }
  });

  it("reports unmatched environment tags cleanly", () => {
    const doc = Text.of(["\\begin{figure}", "  \\centering", "\\end{table}"]);
    const res = findMatchingEnvironment(doc, 2);
    expect(res?.matched).toBe(false);
  });
});

describe("indent guides", () => {
  it("computes offsets for spaces and tabs while skipping blank lines", () => {
    expect(leadingIndentOffsets("plain", 2)).toEqual([]);
    expect(leadingIndentOffsets("    ", 2)).toEqual([]);
    expect(leadingIndentOffsets("  \\item a", 2)).toEqual([0]);
    expect(leadingIndentOffsets("      \\item deep", 2)).toEqual([0, 2, 4]);
    expect(leadingIndentOffsets("        x = 1", 4)).toEqual([0, 4]);
    expect(leadingIndentOffsets("\t\tx = 1", 4)).toEqual([0, 1]);
  });
});

describe("display math block scanner and LaTeX helpers", () => {
  it("finds multi-line math environments and brackets while excluding comments", () => {
    const lines = [
      "\\begin{align}",
      "  a &= b + c \\\\ % inline note",
      "  d &= e",
      "\\end{align}",
      "\\[",
      "  x^2 + y^2 = z^2",
      "\\]",
    ];
    const spans = scanDisplayMathSpans(lines);
    expect(spans).toEqual([
      { line: 2, from: 0, to: 16 },
      { line: 3, from: 0, to: 8 },
      { line: 5, from: 0, to: 2 },
      { line: 6, from: 0, to: 17 },
      { line: 7, from: 0, to: 2 },
    ]);
  });

  it("does not colour the rest of the file for an unclosed delimiter", () => {
    const lines = ["\\[", "  a + b", "\\section{Next}", "Plain prose."];
    expect(scanDisplayMathSpans(lines)).toEqual([]);
  });

  it("extracts optional bracket arguments and marks structural commands", () => {
    expect(optionalBracketAfter("\\usepackage[margin=1in]{geometry}", 11)).toEqual({
      open: 11,
      close: 22,
    });
    expect(STRUCTURAL_BOLD.has("section")).toBe(true);
    expect(STRUCTURAL_BOLD.has("begin")).toBe(true);
    expect(STRUCTURAL_BOLD.has("textbf")).toBe(false);
    expect(ARG_COLORED.has("cite")).toBe(true);
    expect(ARG_COLORED.has("usepackage")).toBe(true);
  });
});

describe("BibTeX stream mode", () => {
  it("tokenizes entry types, citation keys, fields, numbers, and comments", () => {
    const lang = StreamLanguage.define(bibtexMode);
    const src = [
      "% Bib comment",
      "@article{knuth1984,",
      "  author = {Donald E. Knuth},",
      "  year = 1984",
      "}",
    ].join("\n");
    const state = EditorState.create({ doc: src, extensions: [lang] });
    const tree = ensureSyntaxTree(state, src.length, 1000);
    const names: string[] = [];
    tree?.iterate({ enter: (node) => { names.push(node.name); } });
    expect(names).toContain("comment");
    expect(names).toContain("keyword");
    expect(names).toContain("variableName.definition");
    expect(names).toContain("propertyName");
    expect(names).toContain("number");
  });
});
