import { pickedCompletion, type Completion } from "@codemirror/autocomplete";
import { ChangeSet, EditorSelection, StateEffect, StateField, type ChangeDesc, type EditorState, type Text, type TransactionSpec } from "@codemirror/state";
import type { EditorView } from "@codemirror/view";
import type { UndoManager } from "yjs";
import type { QuickInputRule, QuickInputSide } from "../quick-input";

export type QuickInputCompletion = { from: number; to: number; option: Completion };

type InsertOptions = {
  selection?: EditorSelection;
  completion?: QuickInputCompletion;
  latex?: boolean;
  previewKey?: string;
};

const rememberPreview = StateEffect.define<string>();
type PreviewSnapshot = { doc: Text; changes: ChangeDesc };

/** Keep the source as it was when a preview first verified a write. The
 * buffer's own transactions carry those offsets forward, including while
 * the buffer is parked or receives collaborative edits. */
export const quickInputPreviews = StateField.define<ReadonlyMap<string, PreviewSnapshot>>({
  create: () => new Map(),
  update(previous, transaction) {
    const remember = transaction.effects.find((effect) => effect.is(rememberPreview));
    if (!remember && (!transaction.docChanged || !previous.size)) return previous;
    const snapshots = new Map(previous);
    const changes = transaction.changes.desc;
    if (transaction.docChanged) {
      for (const [key, value] of previous) {
        snapshots.set(key, { doc: value.doc, changes: value.changes.composeDesc(changes) });
      }
    }
    if (remember) {
      const key = remember.value;
      const current = snapshots.get(key);
      snapshots.delete(key);
      snapshots.set(key, current ?? { doc: transaction.startState.doc, changes });
      if (snapshots.size > 4) snapshots.delete(snapshots.keys().next().value!);
    }
    return snapshots;
  },
});

type Mark = { text: string; ownLine: boolean; bodyAfter: boolean; end: number };

const STRUCTURE = /^\s*\\(?:(?:begin|end)\s*\{|(?:part|chapter|section|subsection|subsubsection|paragraph|subparagraph|par)(?![a-zA-Z@]))/;
const ITEM = /^\s*\\item(?![a-zA-Z@])/;

function paragraphEdge(doc: Text, pos: number, end: boolean, latex: boolean): number {
  let line = doc.lineAt(pos);
  const separates = (text: string) => !text.trim() || (latex && STRUCTURE.test(text));
  if (!separates(line.text)) {
    const step = end ? 1 : -1;
    while (line.number + step >= 1 && line.number + step <= doc.lines) {
      const next = doc.line(line.number + step);
      if (separates(next.text) || (latex && ITEM.test((end ? next : line).text))) break;
      line = next;
    }
  }
  return end ? line.to : line.from;
}

const leadingBreaks = (text: string) => /^\n*/.exec(text)![0].length;
const trailingBreaks = (text: string) => /\n*$/.exec(text)![0].length;

/** A plan in the current buffer's coordinates. Resolve paragraph edges after
 * deleting the abbreviation so an otherwise empty line stays a boundary. */
export function quickInputTransaction(
  state: EditorState,
  rule: QuickInputRule,
  { selection = state.selection, completion, latex = false, previewKey }: InsertOptions = {},
): TransactionSpec | null {
  if (state.readOnly) return null;
  const prefix = rule.prefix.enabled && rule.prefix.text ? rule.prefix : null;
  const suffix = rule.suffix.enabled && rule.suffix.text ? rule.suffix : null;
  if (!prefix && !suffix) return null;
  const exact = rule.prefix.enabled && rule.suffix.enabled;

  const token = completion && state.doc.sliceString(completion.from, completion.to);
  const removals = selection.ranges.map((range, index) => {
    if (!completion || !token) return null;
    if (index === selection.mainIndex) return { from: completion.from, to: completion.to };
    if (!range.empty) return null;
    const delta = range.head - selection.main.head;
    const from = completion.from + delta, to = completion.to + delta;
    return from >= 0 && to <= state.doc.length && state.doc.sliceString(from, to) === token
      ? { from, to }
      : null;
  });
  if (completion && !token) return null;
  const remove = state.changes(removals.flatMap((range) => range ? [range] : []));
  const doc = remove.apply(state.doc);
  const byPosition = new Map<number, Mark[]>();
  const add = (at: number, side: QuickInputSide, bodyAfter = false) => {
    const marks = byPosition.get(at) ?? [];
    if (!exact && marks.length) return marks[0];
    const mark = { text: state.toText(side.text).toString(), ownLine: side.ownLine, bodyAfter, end: 0 };
    marks.push(mark);
    byPosition.set(at, marks);
    return mark;
  };

  const sites = selection.ranges.map((original, index) => {
    const replacement = removals[index];
    const range = replacement
      ? EditorSelection.cursor(remove.mapPos(replacement.from))
      : original.map(remove);
    if (completion && !replacement) return { range, before: null, after: null };
    const before = prefix && add(
      exact ? range.from : paragraphEdge(doc, range.from, false, latex),
      prefix, range.empty && Boolean(suffix),
    );
    const after = suffix && add(
      exact ? range.to : paragraphEdge(doc, range.empty ? range.to : range.to - 1, true, latex),
      suffix,
    );
    return { range, before, after };
  });

  let lengthAdded = 0;
  const insert = ChangeSet.of([...byPosition.entries()].sort(([a], [b]) => a - b).map(([from, marks]) => {
    let text = "";
    let previous: Mark | undefined;
    for (const mark of marks) {
      if (previous) {
        const breaks = previous.bodyAfter && previous.ownLine && mark.ownLine ? 2
          : previous.ownLine || mark.ownLine ? 1 : 0;
        text += "\n".repeat(Math.max(0, breaks - trailingBreaks(previous.text) - leadingBreaks(mark.text)));
      } else if (mark.ownLine && from > 0 && !mark.text.startsWith("\n") && doc.sliceString(from - 1, from) !== "\n") {
        text += "\n";
      }
      text += mark.text;
      mark.end = from + lengthAdded + text.length;
      previous = mark;
    }
    if (previous?.ownLine && from < doc.length && !previous.text.endsWith("\n") && doc.sliceString(from, from + 1) !== "\n") {
      text += "\n";
    }
    lengthAdded += text.length;
    return { from, insert: text };
  }), doc.length, "\n");

  const ranges = sites.map(({ range, before, after }) => {
    if (before && after && !range.empty) {
      const from = insert.mapPos(range.from, 1), to = insert.mapPos(range.to, -1);
      return range.anchor > range.head ? EditorSelection.range(to, from) : EditorSelection.range(from, to);
    }
    if (before && after) {
      return EditorSelection.cursor(before.end + (before.ownLine && !before.text.endsWith("\n") ? 1 : 0));
    }
    const mark = before ?? after;
    return mark ? EditorSelection.cursor(mark.end) : range.map(insert);
  });
  return {
    changes: remove.compose(insert),
    selection: EditorSelection.create(ranges, selection.mainIndex),
    scrollIntoView: true,
    userEvent: completion ? "input.complete" : "input.quickInput",
    annotations: completion ? pickedCompletion.of(completion.option) : undefined,
    effects: previewKey ? rememberPreview.of(previewKey) : undefined,
  };
}

export function applyQuickInput(view: EditorView, rule: QuickInputRule, undo: UndoManager, options?: InsertOptions): boolean {
  const transaction = quickInputTransaction(view.state, rule, options);
  if (!transaction) return false;
  undo.stopCapturing();
  try {
    view.dispatch(transaction);
  } finally {
    undo.stopCapturing();
  }
  return true;
}
