/** Subtle vertical indent guide marks over leading indentation.
 *
 *  Draws crisp 1px guide rails on each indent stop using `box-shadow: inset`
 *  (zero layout shift, zero gradients) over only the visible viewport lines.
 */

import { RangeSetBuilder, type Extension } from "@codemirror/state";
import { Decoration, type DecorationSet, EditorView, ViewPlugin, type ViewUpdate } from "@codemirror/view";
import { getIndentUnit } from "@codemirror/language";

/** Return character offsets within `lineText` where an indent guide belongs. */
export function leadingIndentOffsets(lineText: string, step: number): number[] {
  const unit = Math.max(1, step);
  const offsets: number[] = [];
  let col = 0;
  let i = 0;
  while (i < lineText.length) {
    const ch = lineText[i];
    if (ch === " ") {
      if (col > 0 && col % unit === 0) offsets.push(i);
      col += 1;
      i += 1;
    } else if (ch === "\t") {
      if (col > 0 && col % unit === 0) offsets.push(i);
      // Advance to the next real tab stop rather than adding a fixed `unit`,
      // keeping mixed spaces + tabs aligned with the editor's tab stops.
      col += unit - (col % unit);
      i += 1;
    } else {
      break;
    }
  }
  // Skip whitespace-only lines so blank indented lines stay visually calm.
  if (i === lineText.length) return [];
  // Include the outermost level at column 0 when the line is indented by at least one step.
  if (col >= unit) offsets.unshift(0);
  return offsets;
}

const GUIDE_MARK = Decoration.mark({ class: "nx-indent-guide" });

function buildGuides(view: EditorView): DecorationSet {
  const step = getIndentUnit(view.state) || 2;
  const builder = new RangeSetBuilder<Decoration>();
  let lastLine = -1;
  for (const range of view.visibleRanges) {
    let pos = range.from;
    while (pos <= range.to) {
      const line = view.state.doc.lineAt(pos);
      if (line.number === lastLine) {
        pos = line.to + 1;
        continue;
      }
      lastLine = line.number;
      for (const offset of leadingIndentOffsets(line.text, step)) {
        builder.add(line.from + offset, line.from + offset + 1, GUIDE_MARK);
      }
      pos = line.to + 1;
    }
  }
  return builder.finish();
}

export function indentGuides(): Extension {
  return ViewPlugin.fromClass(
    class {
      decorations: DecorationSet;
      constructor(view: EditorView) {
        this.decorations = buildGuides(view);
      }
      update(update: ViewUpdate) {
        if (update.docChanged || update.viewportChanged) {
          this.decorations = buildGuides(update.view);
        }
      }
    },
    { decorations: (plugin) => plugin.decorations },
  );
}
