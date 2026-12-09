import { ChangeSet, Text } from "@codemirror/state";
import { expect, test } from "vitest";
import { lineContext } from "./preview-navigation";
import { quickInputRange, quickInputTextAnchor, remapQuickInputRange, type QuickInputSourceAnchor } from "./quick-input-preview";

const document = "main.tex";
const target = (line: number, text: string, offset: number, path = "chapters/one.tex"): QuickInputSourceAnchor => ({
  jump: { document, path, line }, text: quickInputTextAnchor(text, offset),
});
const pdfLine = ({ line }: { line: number }) => line;

test("a preview caret carries punctuation and its exact UTF-16 offset", () => {
  const text = "We have 甲😀乙, and more.";
  const at = text.indexOf("乙");
  expect(quickInputRange(text, { document, start: target(1, text, at) }, true, pdfLine)).toEqual({ from: at, to: at });
  const punctuation = text.indexOf(",");
  expect(quickInputRange(text, { document, start: target(1, text, punctuation) }, true, pdfLine))
    .toEqual({ from: punctuation, to: punctuation });
});

test("rendered context distinguishes repeated words and ignores comments", () => {
  const live = "A target near the start. Here a target ends. % target copied";
  const shown = live.split("%")[0];
  const at = shown.lastIndexOf("target") + 2;
  expect(quickInputRange(live, { document, start: target(1, shown, at) }, true, pdfLine)).toEqual({ from: at, to: at });
  expect(quickInputRange(live, { document, start: target(1, "target", 1) }, true, pdfLine)).toBeNull();
  expect(quickInputRange("Source. % a removed target", { document, start: target(1, "target", 1) }, true, pdfLine)).toBeNull();
});

test("selection endpoints are ordered in the same file and corroborated by selected text", () => {
  const text = "Start this useful test.\nSecond line ends here.";
  const from = text.indexOf("this"), to = text.indexOf("ends") + 4;
  const start = target(1, text, from), end = target(2, text, to);
  const selection = text.slice(from, to);
  expect(quickInputRange(text, { document, start, end, selection }, true, pdfLine)).toEqual({ from, to });
  expect(quickInputRange(text, { document, start: end, end: start, selection }, true, pdfLine)).toBeNull();
  expect(quickInputRange(text, { document, start, end, selection: "different" }, true, pdfLine)).toBeNull();
  expect(quickInputRange(text, { document, start, end: target(2, text, to, "other/one.tex"), selection }, true, pdfLine)).toBeNull();
});

test("an HTML build may identify the paragraph without a writable character offset", () => {
  const text = "\\section{Examples}\nA sentence with no captured caret.\n\nLater";
  const start: QuickInputSourceAnchor = { text: null, jump: { document, path: document, line: 2,
    hint: { word: "", html: { context: lineContext(text.split("\n"), 2, true), column: 1, endLine: 2 } },
  } };
  expect(quickInputRange(text, { document, start }, false, pdfLine))
    .toEqual({ from: text.indexOf("A sentence"), to: text.indexOf("A sentence") });
  expect(quickInputRange(text, { document, start }, true, pdfLine)).toBeNull();
  expect(quickInputRange(text.replace("A sentence with no captured caret.", "Different paragraph"), { document, start }, false, pdfLine))
    .toBeNull();
});

test("the PDF word locator finds moved prose before the first write and writing still checks for ties", () => {
  const line = "These lake records show reliable depths today.";
  const at = line.indexOf("reliable") + 3;
  const start = target(1, line, at);
  const other = "An earlier chapter was edited.\n".repeat(12);
  expect(quickInputRange(other + line, { document, start }, true, pdfLine))
    .toEqual({ from: other.length + at, to: other.length + at });
  expect(quickInputRange(other + line + "\n" + line, { document, start }, true, pdfLine)).toBeNull();
});

test("remapping skips earlier insertions at a selection's edges and rejects removed source text", () => {
  const line = "Precision token wraps reliably.";
  const doc = Text.of([line]);
  const from = line.indexOf("oke"), to = from + 3;
  const selection = { document, start: target(1, line, from), end: target(1, line, to), selection: "oke" };
  const insert = ChangeSet.of([{ from, insert: "[begin]" }, { from: to, insert: "[end]" }], doc.length);
  expect(quickInputRange(insert.apply(doc).toString(), selection, true, pdfLine)).toBeNull();
  expect(remapQuickInputRange(doc, insert.desc, selection, { from, to }))
    .toEqual({ from: from + 7, to: to + 7 });
  const deleteFirstLetter = ChangeSet.of([{ from: from - 1, to: from }], doc.length);
  expect(remapQuickInputRange(doc, deleteFirstLetter.desc, selection, { from, to })).toBeNull();
});

test("a tracked caret follows a standalone comment inserted inside the same rendered word", () => {
  const line = "Old paragraph first.";
  const from = line.indexOf("paragraph") + 4;
  const doc = Text.of([line]);
  const insert = "\n% @FIX: \n";
  const changes = ChangeSet.of([{ from, insert }], doc.length);
  const preview = { document, start: target(1, line, from) };
  expect(remapQuickInputRange(doc, changes.desc, preview, { from, to: from }))
    .toEqual({ from: from + insert.length, to: from + insert.length });
});
