/** Viewport-bounded display-math decoration plugin for CodeMirror.
 *
 *  Scans only the visible viewport plus a lookbehind/lookahead margin so
 *  multi-line `$$...$$`, `\[...\]`, and `\begin{equation}...\end{equation}`
 *  blocks stay highlighted with O(viewport) cost per keystroke instead of
 *  scanning the entire file on every edit.
 */

import { RangeSetBuilder, type Extension, type Text } from "@codemirror/state";
import { Decoration, type DecorationSet, EditorView, ViewPlugin, type ViewUpdate } from "@codemirror/view";
import { scanDisplayMathSpans, type DisplayMathSpan } from "./latex-families";

const DISPLAY_MATH_MARK = Decoration.mark({ class: "nx-syn-inline-math" });

/** Extra lines scanned above and below each visible range so display-math
 *  blocks opening just above the viewport are still detected cleanly. */
export const DISPLAY_MATH_MARGIN_LINES = 120;

export function displayMathSpansInRange(
  doc: Text,
  startLine: number,
  endLine: number,
): DisplayMathSpan[] {
  const fromLine = Math.max(1, startLine);
  const toLine = Math.min(doc.lines, endLine);
  if (fromLine > toLine) return [];
  const slice: string[] = [];
  for (let lineNo = fromLine; lineNo <= toLine; lineNo += 1) {
    slice.push(doc.line(lineNo).text);
  }
  const localSpans = scanDisplayMathSpans(slice);
  if (fromLine === 1) return localSpans;
  const offset = fromLine - 1;
  return localSpans.map((span) => ({
    line: span.line + offset,
    from: span.from,
    to: span.to,
  }));
}

function buildVisibleDisplayMath(view: EditorView): DecorationSet {
  const doc = view.state.doc;
  const ranges = view.visibleRanges;
  if (!ranges.length || doc.lines === 0) return Decoration.none;

  // Merge expanded line windows across visibleRanges so lines are never added twice.
  const windows: { from: number; to: number }[] = [];
  for (const range of ranges) {
    const startLine = Math.max(1, doc.lineAt(range.from).number - DISPLAY_MATH_MARGIN_LINES);
    const endLine = Math.min(doc.lines, doc.lineAt(range.to).number + DISPLAY_MATH_MARGIN_LINES);
    const prev = windows[windows.length - 1];
    if (prev && startLine <= prev.to + 1) {
      prev.to = Math.max(prev.to, endLine);
    } else {
      windows.push({ from: startLine, to: endLine });
    }
  }

  const builder = new RangeSetBuilder<Decoration>();
  for (const win of windows) {
    const spans = displayMathSpansInRange(doc, win.from, win.to);
    for (const span of spans) {
      const line = doc.line(span.line);
      if (span.to > span.from) {
        builder.add(line.from + span.from, line.from + span.to, DISPLAY_MATH_MARK);
      }
    }
  }
  return builder.finish();
}

export function displayMathHighlighting(): Extension {
  return ViewPlugin.fromClass(
    class {
      decorations: DecorationSet;
      constructor(view: EditorView) {
        this.decorations = buildVisibleDisplayMath(view);
      }
      update(update: ViewUpdate) {
        if (update.docChanged || update.viewportChanged) {
          this.decorations = buildVisibleDisplayMath(update.view);
        }
      }
    },
    { decorations: (plugin) => plugin.decorations },
  );
}
