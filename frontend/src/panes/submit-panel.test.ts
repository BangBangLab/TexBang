import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { applyLocale } from "../i18n";
import { asText, headline } from "./SubmitPanel";
import type { SubmitReport } from "../api";

const report = (over: Partial<SubmitReport> = {}): SubmitReport => ({
  document: "main.tex",
  pages: 12,
  built: 1_000_000,
  engine: "pdflatex",
  findings: [],
  counts: {},
  ...over,
});

afterEach(() => {
  applyLocale("zh-CN");
});

describe("the headline", () => {
  beforeEach(() => {
    applyLocale("en");
  });

  it("says the pages, when the PDF was written and which engine wrote it", () => {
    const now = (1_000_000 + 3 * 60) * 1000;
    expect(headline(report(), now)).toBe("12 pages, built 3 min ago with pdflatex");
    expect(headline(report({ pages: 1, built: 1_000_000 - 1 }), now)).toBe(
      "1 page, built 3 min ago with pdflatex",
    );
  });

  it("scales the age and leaves out what it does not know", () => {
    expect(headline(report({ built: 1_000_000, engine: "" }), 1_000_000 * 1000 + 5000)).toBe(
      "12 pages, built just now",
    );
    expect(headline(report({ built: 1_000_000 }), (1_000_000 + 7200) * 1000)).toBe(
      "12 pages, built 2 h ago with pdflatex",
    );
    expect(headline(report({ built: 1_000_000 }), (1_000_000 + 3 * 86400) * 1000)).toBe(
      "12 pages, built 3 d ago with pdflatex",
    );
    expect(headline(report({ pages: null, built: null }))).toBe("");
  });

  it("formats Simplified Chinese output when zh-CN is active", () => {
    applyLocale("zh-CN");
    const now = (1_000_000 + 3 * 60) * 1000;
    expect(headline(report(), now)).toBe("12 页，3 分钟前由 pdflatex 编译");
    expect(headline(report({ built: 1_000_000, engine: "" }), 1_000_000 * 1000 + 5000)).toBe(
      "12 页，刚刚编译",
    );
  });
});

describe("copy all", () => {
  it("writes one line per row with its place first in both locales", () => {
    const sample = report({
      findings: [
        { kind: "today", severity: "warning", message: "\\today", file: "main.tex", line: 4, page: null, source: "submit", explain: null },
        { kind: "image", severity: "warning", message: "low", file: null, line: null, page: 2, source: "submit", explain: null },
        { kind: "font", severity: "error", message: "CMR10 is not embedded", file: null, line: null, page: null, source: "submit", explain: null },
      ],
    });
    applyLocale("en");
    expect(asText(sample).split("\n")).toEqual([
      "main.tex:4: \\today",
      "page 2: low",
      "CMR10 is not embedded",
    ]);
    applyLocale("zh-CN");
    expect(asText(sample).split("\n")).toEqual([
      "main.tex:4: \\today",
      "第 2 页：low",
      "CMR10 is not embedded",
    ]);
  });
});
