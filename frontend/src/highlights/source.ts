import { StateEffect, StateField, type EditorState, type Text } from "@codemirror/state";
import { Decoration, EditorView, type DecorationSet } from "@codemirror/view";
import type { Mark } from "./geometry";

/** CodeMirror counts UTF-16 units, while LaTeX positions count Unicode
 * code points. Keep the conversion local to the boundary lines. */
export function selections(state: EditorState) {
  return state.selection.ranges.filter(range => !range.empty).map(({ from, to }) => {
    const line = state.doc.lineAt(from);
    return {
      line: line.number, column: Array.from(line.text.slice(0, from-line.from)).length + 1,
      text: state.doc.sliceString(from, to),
    };
  });
}

function position(doc: Text, row: number | undefined, column: number | undefined) {
  if (!row || !column || row > doc.lines) return;
  const line = doc.line(row);
  let offset = 0, count = 1;
  for (const char of line.text) {
    if (count === column) break;
    offset += char.length;
    count++;
  }
  if (count === column) return line.from + offset;
  // An exclusive end immediately after a selected newline is described
  // as one past the line terminator on the last included line.
  if (count+1 === column && row < doc.lines) return line.to+1;
}

export function sourceMarks(doc: Text, file: string, highlights: Mark[], open?: string) {
  const marks = highlights.flatMap(mark => mark.ranges.flatMap((range, index) => {
    if (range.location !== "exact" || range.file !== file) return [];
    const from = position(doc, range.startLine, range.startColumn);
    const to = position(doc, range.endLine, range.endColumn);
    if (from === undefined || to === undefined || to <= from) return [];
    return [Decoration.mark({
      class: "nx-source-highlight nx-comment" + (open === mark.id ? " nx-comment-open" : ""),
      attributes: { "data-highlight": mark.id, "data-fragment": String(index), "data-author": mark.author,
        "data-purpose": mark.purpose },
    }).range(from, to)];
  }));
  return Decoration.set(marks, true);
}

export const showHighlights = StateEffect.define<DecorationSet>();
export const sourceField = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(value, tr) {
    for (const effect of tr.effects) if (effect.is(showHighlights)) return effect.value;
    return tr.docChanged ? value.map(tr.changes) : value;
  },
  provide: field => EditorView.decorations.from(field),
});
