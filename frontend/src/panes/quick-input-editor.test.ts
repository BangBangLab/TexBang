import { CompletionContext, pickedCompletion } from "@codemirror/autocomplete";
import { EditorSelection, EditorState } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { beforeAll, describe, expect, test } from "vitest";
import * as Y from "yjs";
import { yCollab } from "y-codemirror.next";
import type { QuickInputRule, QuickInputSide } from "../quick-input";
import { latexSource, quickInputSource } from "./latex-complete";
import { applyQuickInput, quickInputPreviews, quickInputTransaction } from "./quick-input-editor";

const side = (text: string, ownLine = false): QuickInputSide => ({ text, enabled: true, ownLine });
const disabled = { ...side(""), enabled: false };
const ruleOf = (prefix = side("<"), suffix = side(">")): QuickInputRule => ({
  id: "rule", name: "Fix", command: "\\cf", shortcut: "", showInMenu: true, prefix, suffix,
});

function apply(doc: string, selection: EditorSelection, rule: QuickInputRule, latex = false) {
  const state = EditorState.create({ doc, selection, extensions: EditorState.allowMultipleSelections.of(true) });
  return state.update(quickInputTransaction(state, rule, { latex })!).state;
}

describe("quick input placement", () => {
  test("one enabled side uses the source paragraph even inside a selection", () => {
    const doc = "\\begin{document}\nAlpha\nfirst line\n \nSecond line\nmore\n\\end{document}";
    const selection = EditorSelection.single(doc.indexOf("pha"), doc.indexOf("more") + 2);
    expect(apply(doc, selection, ruleOf(side("% @FIX: ", true), disabled), true).doc.toString()).toBe(
      doc.replace("Alpha", "% @FIX: \nAlpha"),
    );
    expect(apply(doc, selection, ruleOf(disabled, side("TAIL")), true).doc.toString()).toBe(doc.replace("more", "moreTAIL"));
  });

  test("a selection ending at the next line starts its search at the last selected character", () => {
    const doc = "First\n\nSecond";
    expect(apply(doc, EditorSelection.single(0, 6), ruleOf(disabled, side("!"))).doc.toString()).toBe("First!\n\nSecond");
  });

  test("an enabled empty companion preserves an exact position", () => {
    const doc = "Before target after";
    const range = EditorSelection.single(7, 13);
    const prefix = apply(doc, range, ruleOf(side("% @FIX: ", true), side("", true)));
    expect(prefix.doc.toString()).toBe("Before \n% @FIX: \ntarget after");
    expect(prefix.selection.main.head).toBe("Before \n% @FIX: ".length);
    expect(apply(doc, range, ruleOf(side(""), side("!"))).doc.toString()).toBe("Before target! after");
  });

  test("a pair wraps the source without replacing it and preserves selection direction", () => {
    const state = apply("pre word end", EditorSelection.single(8, 4), ruleOf());
    expect(state.doc.toString()).toBe("pre <word> end");
    expect([state.selection.main.anchor, state.selection.main.head]).toEqual([9, 5]);
  });

  test("two independent lines leave an input line and respect explicit newlines", () => {
    const state = apply("A\nB", EditorSelection.single(2), ruleOf(side("<\n", true), side(">", true)));
    expect(state.doc.toString()).toBe("A\n<\n\n>\nB");
    expect(state.selection.main.head).toBe(4);
    expect(apply("X", EditorSelection.single(1), ruleOf(side(""), side("!", true))).doc.toString()).toBe("X\n!");
  });

  test("multiple carets insert only one mark at a shared paragraph boundary", () => {
    const found = apply("First row\nMore\n\nOther", EditorSelection.create([
      EditorSelection.cursor(2), EditorSelection.cursor(12), EditorSelection.cursor(19),
    ]), ruleOf(side("^"), disabled));
    expect(found.doc.toString()).toBe("^First row\nMore\n\n^Other");
    expect(found.selection.ranges).toHaveLength(2);
  });

  test("source edits keep the first source snapshot of the displayed version", () => {
    const state = EditorState.create({ doc: "Word again", extensions: [quickInputPreviews] });
    const inserted = state.update(quickInputTransaction(state, ruleOf(), {
      selection: EditorSelection.single(1, 3), previewKey: "pdf:one",
    })!).state;
    const before = inserted.field(quickInputPreviews).get("pdf:one")!;
    expect(before.doc).toBe(state.doc);
    expect(before.changes.mapPos(1, 1)).toBe(2);
    const later = inserted.update({ changes: { from: 0, insert: "\n" } }).state;
    const repeated = later.update(quickInputTransaction(later, ruleOf(), {
      selection: EditorSelection.single(3, 5), previewKey: "pdf:one",
    })!).state;
    const tracked = repeated.field(quickInputPreviews).get("pdf:one")!;
    expect(tracked.doc).toBe(state.doc);
    expect(tracked.changes.mapPos(1, 1)).toBe(4);
    expect(tracked.changes.mapPos(3, -1)).toBe(6);
    expect(repeated.field(quickInputPreviews).get("pdf:two")).toBeUndefined();
  });
});

describe("quick input completions", () => {
  const rule = ruleOf(side("% note", true), disabled);
  const rules = () => [rule, { ...rule, id: "percent", command: "%fix" }];
  const source = quickInputSource(rules, () => undefined);

  function at(doc: string) {
    return new CompletionContext(EditorState.create({ doc }), doc.length, false);
  }
  test("offers both configured triggers alongside normal LaTeX commands", () => {
    expect(source(at("\\c"))).toMatchObject({ from: 0, options: [{ label: "\\cf", detail: "Fix" }] });
    expect(latexSource(() => null)(at("\\c"))?.options.some((option) => option.label === "\\cite")).toBe(true);
    expect(source(at("Text %"))).toMatchObject({ from: 5, options: [{ label: "%fix" }] });
    expect(source(at("Text \\%"))).toBeNull();
    expect(source(at("Text % ordinary comment"))).toBeNull();
  });

  test("removes the abbreviation before finding the paragraph and mirrors matching carets", () => {
    const state = EditorState.create({ doc: "First \\cf\n\n\\cf\n\nLast", selection: EditorSelection.create([
      EditorSelection.cursor(9), EditorSelection.cursor(14), EditorSelection.cursor(19),
    ]), extensions: EditorState.allowMultipleSelections.of(true) });
    const option = { label: "\\cf" };
    const transaction = state.update(quickInputTransaction(state, rule, { completion: { from: 6, to: 9, option } })!);
    expect(transaction.newDoc.toString()).toBe("% note\nFirst \n\n% note\n\nLast");
    expect(transaction.annotation(pickedCompletion)).toBe(option);
  });
});

beforeAll(() => {
  Range.prototype.getClientRects = () => Object.assign([], { item: () => null });
  Range.prototype.getBoundingClientRect = () => new DOMRect();
});

test("one Yjs undo removes both marks and leaves earlier typing in place", () => {
  const doc = new Y.Doc();
  const text = doc.getText("source");
  text.insert(0, "before target");
  const undo = new Y.UndoManager(text);
  const view = new EditorView({ doc: text.toString(), extensions: [yCollab(text, null, { undoManager: undo })] });
  try {
    view.dispatch({ changes: { from: 13, insert: "!" } });
    expect(applyQuickInput(view, ruleOf(), undo, { selection: EditorSelection.single(7, 13) })).toBe(true);
    expect(text.toString()).toBe("before <target>!");
    undo.undo();
    expect(text.toString()).toBe("before target!");
  } finally {
    view.destroy();
    doc.destroy();
  }
});
