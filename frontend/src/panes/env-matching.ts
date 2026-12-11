/** Highlight matching `\begin{env}` / `\end{env}` pairs around the caret.
 *
 *  Pure document scanning lives in `findMatchingEnvironment` so it can be
 *  tested directly without a DOM; `environmentMatching()` wraps it as a
 *  lightweight CodeMirror `ViewPlugin`.
 */

import { RangeSetBuilder, type Extension, type Text } from "@codemirror/state";
import { Decoration, type DecorationSet, EditorView, ViewPlugin, type ViewUpdate } from "@codemirror/view";
import { commentStart } from "./latex-families";

export type TextSpan = { from: number; to: number };

export type EnvMatchResult =
  | { matched: true; open: TextSpan; close: TextSpan }
  | { matched: false; range: TextSpan };

type EnvTag = {
  kind: "begin" | "end";
  name: string;
  from: number;
  to: number;
};

const ENV_TAG_RE = /\\(begin|end)\s*\{([^{}\s]+)\}/g;
const VERBATIM_ENVS = new Set([
  "verbatim",
  "verbatim*",
  "lstlisting",
  "minted",
  "comment",
  "Verbatim",
  "BVerbatim",
]);
const MAX_ENV_SCAN_LINES = 5000;

/** True when index `idx` is preceded by an odd number of backslashes (e.g. `\\begin`). */
function isEscaped(text: string, idx: number): boolean {
  let slashes = 0;
  for (let i = idx - 1; i >= 0 && text[i] === "\\"; i -= 1) slashes += 1;
  return slashes % 2 === 1;
}

/** Collect unescaped `\begin{...}` and `\end{...}` tags on one line outside comments. */
function tagsOnLine(lineText: string, lineFrom: number): EnvTag[] {
  const cut = commentStart(lineText);
  const code = cut < 0 ? lineText : lineText.slice(0, cut);
  if (!code.includes("\\begin") && !code.includes("\\end")) return [];
  const tags: EnvTag[] = [];
  for (const match of code.matchAll(ENV_TAG_RE)) {
    const idx = match.index ?? 0;
    if (isEscaped(code, idx)) continue;
    tags.push({
      kind: match[1] as "begin" | "end",
      name: match[2],
      from: lineFrom + idx,
      to: lineFrom + idx + match[0].length,
    });
  }
  return tags;
}

/** Find the matching `\begin`/`\end` pair when `pos` rests on either tag. */
export function findMatchingEnvironment(doc: Text, pos: number): EnvMatchResult | null {
  const clamped = Math.max(0, Math.min(pos, doc.length));
  const curLine = doc.lineAt(clamped);
  const lineTags = tagsOnLine(curLine.text, curLine.from);
  const anchor = lineTags.find((tag) => clamped >= tag.from && clamped <= tag.to);
  if (!anchor) return null;

  const isVerbatimAnchor = VERBATIM_ENVS.has(anchor.name);

  if (anchor.kind === "begin") {
    let depth = 0;
    let inVerbatim: string | null = null;
    const maxLine = Math.min(doc.lines, curLine.number + MAX_ENV_SCAN_LINES);
    for (let lineNo = curLine.number; lineNo <= maxLine; lineNo += 1) {
      const line = doc.line(lineNo);
      for (const tag of tagsOnLine(line.text, line.from)) {
        if (tag.from < anchor.from) continue;
        if (!isVerbatimAnchor && inVerbatim) {
          if (tag.kind === "end" && tag.name === inVerbatim) inVerbatim = null;
          continue;
        }
        if (!isVerbatimAnchor && tag.kind === "begin" && VERBATIM_ENVS.has(tag.name)) {
          inVerbatim = tag.name;
          continue;
        }
        if (tag.name !== anchor.name) continue;
        if (tag.kind === "begin") depth += 1;
        else {
          depth -= 1;
          if (depth === 0) {
            return {
              matched: true,
              open: { from: anchor.from, to: anchor.to },
              close: { from: tag.from, to: tag.to },
            };
          }
        }
      }
    }
    return { matched: false, range: { from: anchor.from, to: anchor.to } };
  }

  // `anchor.kind === "end"`: scan backward to find the opening `\begin`.
  let depth = 0;
  let inVerbatim: string | null = null;
  const minLine = Math.max(1, curLine.number - MAX_ENV_SCAN_LINES);
  for (let lineNo = curLine.number; lineNo >= minLine; lineNo -= 1) {
    const line = doc.line(lineNo);
    const tags = tagsOnLine(line.text, line.from);
    for (let i = tags.length - 1; i >= 0; i -= 1) {
      const tag = tags[i];
      if (tag.to > anchor.to) continue;
      if (!isVerbatimAnchor && inVerbatim) {
        if (tag.kind === "begin" && tag.name === inVerbatim) inVerbatim = null;
        continue;
      }
      if (!isVerbatimAnchor && tag.kind === "end" && VERBATIM_ENVS.has(tag.name)) {
        inVerbatim = tag.name;
        continue;
      }
      if (tag.name !== anchor.name) continue;
      if (tag.kind === "end") depth += 1;
      else {
        depth -= 1;
        if (depth === 0) {
          return {
            matched: true,
            open: { from: tag.from, to: tag.to },
            close: { from: anchor.from, to: anchor.to },
          };
        }
      }
    }
  }
  return { matched: false, range: { from: anchor.from, to: anchor.to } };
}

const MATCHED_MARK = Decoration.mark({ class: "nx-matching-env" });
const UNMATCHED_MARK = Decoration.mark({ class: "nx-unmatched-env" });

function buildDecorations(view: EditorView): DecorationSet {
  const sel = view.state.selection.main;
  if (!sel.empty) return Decoration.none;
  const result = findMatchingEnvironment(view.state.doc, sel.head);
  if (!result) return Decoration.none;
  const builder = new RangeSetBuilder<Decoration>();
  if (result.matched) {
    const spans = [result.open, result.close].sort((a, b) => a.from - b.from);
    for (const span of spans) builder.add(span.from, span.to, MATCHED_MARK);
  } else {
    builder.add(result.range.from, result.range.to, UNMATCHED_MARK);
  }
  return builder.finish();
}

export function environmentMatching(): Extension {
  return ViewPlugin.fromClass(
    class {
      decorations: DecorationSet;
      constructor(view: EditorView) {
        this.decorations = buildDecorations(view);
      }
      update(update: ViewUpdate) {
        if (update.selectionSet || update.docChanged) {
          this.decorations = buildDecorations(update.view);
        }
      }
    },
    { decorations: (plugin) => plugin.decorations },
  );
}
