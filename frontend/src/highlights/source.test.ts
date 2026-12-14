import { annotation } from "./annotation.fixture";
import { EditorSelection, EditorState } from "@codemirror/state";
import { describe, expect, it } from "vitest";
import type { Mark } from "./geometry";
import { presetLabel, presets } from "./Presets";
import { selections, showHighlights, sourceField, sourceMarks } from "./source";

describe("literal source highlights", () => {
  it("round trips UTF-16 ranges, reverse selections, and a trailing newline without expanding them", () => {
    const doc = "% 📝   这里  \n$α+β$\n";
    const state = EditorState.create({
      doc,
      selection: EditorSelection.create([EditorSelection.range(12, 5), EditorSelection.range(13, 14)]),
      extensions: [EditorState.allowMultipleSelections.of(true), sourceField],
    });
    expect(selections(state)).toEqual([
      { line: 1, column: 5, text: "  这里  \n" }, { line: 2, column: 2, text: "α" },
    ]);
    const base = { file: "part.tex", location: "exact", element: { type: "text" } } as const;
    const mark: Mark = { ...annotation, id: "m", author: "user", revision: 1, comment: null, ranges: [
      { ...base, startLine: 1, endLine: 1, startColumn: 5, endColumn: 12 },
      { ...base, startLine: 2, endLine: 2, startColumn: 2, endColumn: 3 },
      { ...base, startLine: 2, endLine: 2, startColumn: 1, endColumn: 20 },
      { ...base, location: "detached" },
      { ...base, file: "other.tex", startLine: 1, startColumn: 1, endLine: 2, endColumn: 1 },
    ] };
    const placed = state.update({ effects: showHighlights.of(sourceMarks(state.doc, base.file, [mark])) }).state;
    const moved = placed.update({ changes: { from: 0, insert: "新\n" } }).state;
    const found: string[] = [];
    moved.field(sourceField).between(0, moved.doc.length, (from, to) => { found.push(moved.sliceDoc(from, to)); });
    expect(found).toEqual(["  这里  \n", "α"]);
    expect(moved.doc.toString()).toBe("新\n" + doc);
  });
});

describe("comment presets", () => {
  it("keeps the complete instruction and shortens only its label", () => {
    const long = "📝" + "文".repeat(105);
    const [item] = presets([long]);
    expect(Array.from(item)).toHaveLength(100);
    expect(presetLabel(item)).toBe("📝" + "文".repeat(6) + "…");
    expect(presetLabel("改写这一段")).toBe("改写这一段");
  });

  it("ignores blank, corrupt, and duplicate entries before applying the 20 instruction limit", () => {
    const list = Array.from({ length: 25 }, (_, i) => String(i));
    expect(presets({})).toEqual([]);
    expect(presets([null, 1, "   ", " 0 ", ...list])).toEqual(list.slice(0, 20));
  });
});

describe("source annotations on a fresh file state", () => {
  it("can install and reinstall the gutter after a file swap", async () => {
    const { Compartment } = await import("@codemirror/state");
    const { commentGutter } = await import("../panes/comment-marks");
    const layer = new Compartment();
    let state = EditorState.create({ doc: "hello", extensions: layer.of([]) });
    for (let i = 0; i < 2; i++) {
      state = state.update({ effects: layer.reconfigure([sourceField, commentGutter]) }).state;
      expect(state.field(sourceField).size).toBe(0);
      state = state.update({ effects: layer.reconfigure([]) }).state;
    }
  });

  it.each(["文", " ", "📝", "\n", "%", "$", "\\"])("preserves a single selected %j", text => {
    const state = EditorState.create({ doc: "📌" + text + "end",
      selection: { anchor: 2 + text.length, head: 2 } });
    expect(selections(state)).toEqual([{ line: 1, column: 2, text }]);
  });

  it("keeps the identities and purposes of overlapping marks", () => {
    const state = EditorState.create({ doc: "first second" });
    const range = { file: "main.tex", location: "exact", element: { type: "text" },
      startLine: 1, endLine: 1, startColumn: 1, endColumn: 6 } as const;
    const marks = sourceMarks(state.doc, "main.tex", [
      { ...annotation, id: "one", ranges: [range] },
      { ...annotation, id: "two", purpose: "discussion", ranges: [{ ...range, endColumn: 10 }] },
    ]);
    const found: Record<string, string> = {};
    marks.between(0, 4, (_, __, value) => {
      const attrs = value.spec.attributes;
      found[attrs["data-highlight"]] = attrs["data-purpose"];
    });
    expect(found).toEqual({ one: "revision", two: "discussion" });
  });
});
