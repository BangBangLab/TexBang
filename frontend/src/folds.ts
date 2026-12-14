/** What a fold at a line covers: a section down to the next heading of the
 *  same or a higher level, or an environment down to its `\end`.
 *
 *  A chapter is read as its headings by folding the sections, and a
 *  forty-line table is closed while the prose around it is written.  The
 *  ranges are computed from the text rather than from a syntax tree,
 *  because the LaTeX mode is a stream parser with no tree, and the outline
 *  parser already knows what a heading is.  Folding is a view decoration:
 *  the shared document and its undo history are untouched.
 *
 *  Both kinds are found in `foldRanges` and kept in a state field, since
 *  the gutter asks about every visible line on every redraw; an edit that
 *  can only have moved them carries them through instead of finding them
 *  again (`reshapes`).
 */

import { foldEffect, foldService, foldedRanges } from "@codemirror/language";
import { StateField } from "@codemirror/state";
import type { ChangeSet, EditorState, Extension, Text } from "@codemirror/state";
import type { Command } from "@codemirror/view";
import { SECTION_LEVELS, stripComment, VERBATIM_ENVIRONMENTS } from "./latex-syntax";

/** Depth of each sectioning command, LaTeX's own order.  `\part` folds to
 *  the next part; `\paragraph` to the next anything. */
const LEVELS = SECTION_LEVELS;

/** Environments whose contents are not LaTeX.  A `\end{itemize}` inside a
 *  verbatim block is text, not a closing. */
const VERBATIM = VERBATIM_ENVIRONMENTS;

/** A line's fold, as offsets into the document. */
export type Fold = { from: number; to: number };

type Open = { name: string; line: number; lineEnd: number };

/** Every foldable range in the text, keyed by the 1-based line the fold
 *  starts on.  A heading's range runs from the end of its own line to the
 *  end of the line before the next heading of its level or above, the
 *  `\end{document}`, or the end of the text, trailing blank lines left
 *  out so the fold ends where the prose does; an environment's runs from
 *  the end of its `\begin` line to the end of the line before its `\end`,
 *  the `\end` line staying visible so the fold reads as a closed box.  A
 *  `\begin` and `\end` on one line fold nothing. */
export function foldRanges(doc: Text): Map<number, Fold> {
  const out = new Map<number, Fold>();
  const headings: { level: number; line: number; lineEnd: number }[] = [];
  const stack: Open[] = [];
  let verbatim: string | null = null;
  let endDocument: number | null = null;

  // Walked in order rather than asked for by number: `doc.line(n)` is a
  // descent through the text's tree, once per line of a long file.
  let n = 0;
  let from = 0;
  for (const iter = doc.iterLines(); !iter.next().done; ) {
    n += 1;
    const raw = iter.value;
    const line = { from, to: from + raw.length };
    from = line.to + 1;
    const text = stripComment(raw);
    if (verbatim) {
      if (text.includes(`\\end{${verbatim}}`)) {
        close(verbatim, n, line, stack, out);
        verbatim = null;
      }
      continue;
    }
    // Every line that opens, closes or heads something has a backslash,
    // and most prose does not; the regular expressions below are the
    // expensive part of this loop.
    if (!text.includes("\\")) continue;
    // Environments first, since a heading line rarely opens one and a
    // line can close one environment and open another.
    const opens: string[] = [];
    const closes: string[] = [];
    const call = /\\(begin|end)\s*\{([^}]*)\}/g;
    for (let m = call.exec(text); m; m = call.exec(text)) {
      (m[1] === "begin" ? opens : closes).push(m[2].trim());
    }
    for (const name of closes) close(name, n, line, stack, out);
    for (const name of opens) {
      if (name === "document") continue;
      stack.push({ name, line: n, lineEnd: line.to });
      if (VERBATIM.has(name)) {
        verbatim = name;
        break;
      }
    }
    if (closes.includes("document")) endDocument = n;

    const heading = /\\(part|chapter|section|subsection|subsubsection|paragraph|subparagraph)\*?\s*(?:\[[^\]]*\])?\s*\{/.exec(text);
    if (heading && heading.index === text.search(/\S/)) {
      headings.push({ level: LEVELS[heading[1]], line: n, lineEnd: line.to });
    }
  }

  // A heading folds to the line before the next heading of its level or
  // above, or to the end of the document body.
  const last = endDocument ?? doc.lines + 1;
  for (let i = 0; i < headings.length; i++) {
    const here = headings[i];
    let until = last;
    for (let j = i + 1; j < headings.length; j++) {
      if (headings[j].level <= here.level) {
        until = headings[j].line;
        break;
      }
    }
    // The line before the next heading, minus trailing blank lines.
    let endLine = until - 1;
    while (endLine > here.line && !doc.line(endLine).text.trim()) endLine -= 1;
    if (endLine <= here.line) continue;
    const range = { from: here.lineEnd, to: doc.line(endLine).to };
    // An environment that opens on the heading's own line is not a thing
    // that happens; the heading's fold wins where both would start there.
    out.set(here.line, range);
  }
  return out;
}

/** An `\end{name}` on line `n`: the innermost open environment of that
 *  name folds down to the line before.  An unmatched `\end` is ignored,
 *  and an `\end` of an outer name closes the inner ones too, which is
 *  what LaTeX itself does, with a complaint. */
function close(
  name: string, n: number, line: { from: number; to: number },
  stack: Open[], out: Map<number, Fold>,
) {
  for (let i = stack.length - 1; i >= 0; i--) {
    if (stack[i].name !== name) continue;
    const open = stack[i];
    stack.length = i;
    // The `\end` line stays visible, so the fold reads as a closed box; a
    // begin on line 3 and an end on line 4 have nothing between them.
    if (n - 1 > open.line && !out.has(open.line)) {
      out.set(open.line, { from: open.lineEnd, to: line.from - 1 });
    }
    return;
  }
}

/** The fold that starts on the line holding `lineStart`, or null. */
export function foldAt(state: EditorState, lineStart: number, cache: Map<number, Fold>): Fold | null {
  const n = state.doc.lineAt(lineStart).number;
  return cache.get(n) ?? null;
}

/** Whether an edit could change what folds, judged from the lines it
 *  touched before and after.  A fold starts on a line with a backslash,
 *  and a section's fold stops short of trailing blank lines, so an edit
 *  that keeps every line it touches free of backslashes, `%` and
 *  blankness, and adds or removes no line, moves the folds' ends and
 *  changes nothing else.  That is ordinary typing in a paragraph. */
export function reshapes(changes: ChangeSet, before: Text, after: Text): boolean {
  let reshaped = false;
  const plain = (doc: Text, from: number, to: number) => {
    const first = doc.lineAt(from).number;
    const last = doc.lineAt(to).number;
    if (first !== last) return false;
    const text = doc.line(first).text;
    return text.trim() !== "" && !text.includes("\\") && !text.includes("%");
  };
  changes.iterChanges((fromA, toA, fromB, toB) => {
    if (reshaped) return;
    if (!plain(before, fromA, toA) || !plain(after, fromB, toB)) reshaped = true;
  });
  return reshaped;
}

/** Each fold's ends carried through an edit that `reshapes` says moved
 *  them and nothing else. */
function mapped(ranges: Map<number, Fold>, changes: ChangeSet): Map<number, Fold> {
  const out = new Map<number, Fold>();
  for (const [line, fold] of ranges) {
    out.set(line, { from: changes.mapPos(fold.from, 1), to: changes.mapPos(fold.to, 1) });
  }
  return out;
}

/** Every fold in the document, kept with the state.  It was computed
 *  afresh for each new document, which is each keystroke, by a pass over
 *  every line: in a 12,000-line file that was a fifth of the time typing
 *  took.  Typing in a paragraph now carries the folds through the edit. */
const foldsField = StateField.define<Map<number, Fold>>({
  create: (state) => foldRanges(state.doc),
  update(ranges, tr) {
    if (!tr.docChanged) return ranges;
    return reshapes(tr.changes, tr.startState.doc, tr.state.doc)
      ? foldRanges(tr.state.doc)
      : mapped(ranges, tr.changes);
  },
});

/** The CodeMirror service, answered per line from the field. */
export function latexFolding(): Extension {
  return [
    foldsField,
    foldService.of((state, lineStart) => foldAt(state, lineStart, state.field(foldsField))),
  ];
}

/** Fold the section or environment the caret is in: the innermost range
 *  that starts at or above the caret's line and reaches it.  The
 *  library's `foldCode` folds only a range starting on the caret's own
 *  line, which is never where a writer is when they want a section out
 *  of the way. */
export const foldEnclosing: Command = (view) => {
  const { state } = view;
  const ranges = foldRanges(state.doc);
  const head = state.selection.main.head;
  const line = state.doc.lineAt(head).number;
  let best: Fold | null = null;
  for (let n = line; n >= 1; n--) {
    const fold = ranges.get(n);
    if (!fold) continue;
    // Starting on the caret's line counts; otherwise the fold must reach
    // the caret.  The first hit walking upward is the innermost.
    if (n === line || fold.to >= head) {
      best = fold;
      break;
    }
  }
  if (!best) return false;
  const chosen = best;
  let already = false;
  foldedRanges(state).between(chosen.from, chosen.to, (from, to) => {
    if (from === chosen.from && to === chosen.to) already = true;
  });
  if (already) return false;
  view.dispatch({ effects: foldEffect.of(chosen) });
  return true;
};
