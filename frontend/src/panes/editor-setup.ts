// CodeMirror wiring kept apart from React.  The view is created once and
// swapped between documents with `setState`, which is what makes tab
// switching land in the same frame and keeps per-file undo history intact.

import {
  Compartment,
  EditorState,
  RangeSetBuilder,
  StateEffect,
  StateField,
  type Extension,
} from "@codemirror/state";
import {
  Decoration,
  type DecorationSet,
  EditorView,
  ViewPlugin,
  type ViewUpdate,
  crosshairCursor,
  drawSelection,
  highlightActiveLine,
  highlightActiveLineGutter,
  highlightSpecialChars,
  keymap,
  lineNumbers,
  rectangularSelection,
} from "@codemirror/view";
import {
  addCursorAbove,
  addCursorBelow,
  defaultKeymap,
  history,
  historyKeymap,
  indentWithTab,
} from "@codemirror/commands";
import { acceptCompletion, type CompletionSource } from "@codemirror/autocomplete";
import { search, searchKeymap, highlightSelectionMatches } from "@codemirror/search";
import { createFindPanel } from "./find-panel";
import {
  HighlightStyle,
  bracketMatching,
  codeFolding,
  foldGutter,
  foldKeymap,
  indentUnit,
  StreamLanguage,
  syntaxHighlighting,
} from "@codemirror/language";
import { foldEnclosing, latexFolding } from "../folds";
import { tags } from "@lezer/highlight";
import type { StreamParser } from "@codemirror/language";
import { stex } from "@codemirror/legacy-modes/mode/stex";
import { python } from "@codemirror/legacy-modes/mode/python";
import { closeBrackets, closeBracketsKeymap } from "@codemirror/autocomplete";
import type { Diagnostic, Symbols } from "../api";
import { latexCompletions } from "./latex-complete";
import type { CiteScope } from "./cite-match";
import { bibCompletions } from "./bib-complete";
import { environmentToClose, indentOf, opensEnvironment } from "./close-environment";
import { isEscaped } from "./escaping";
import { extensionOf, isBib, isCode, isMarkdown, isScript, isTeXFamily } from "./file-kinds";
import { markdownMode } from "./markdown-mode";
import { bibtexMode } from "./bibtex-mode";
import { environmentMatching } from "./env-matching";
import { indentGuides } from "./indent-guides";
import { inputTarget, labelTarget, linkAt, sourceTarget } from "./latex-links";
import { mac } from "./math-hover";
import { mathHover, type FigureFacts, type OnEquation, type OnSymbol } from "./math-hover";
import { afterEndOfDocument } from "./after-end";
import { conflictBars } from "./conflicts";
import {
  ARG_COLORED,
  braceAfter,
  commentStart,
  familyOf,
  familyOfEnvironment,
  inlineMath,
  optionalBracketAfter,
  scanDisplayMathSpans,
  STRUCTURAL_BOLD,
} from "./latex-families";

/** One language instance, because the closing-bracket set is attached to
 *  it: a second `StreamLanguage.define(stex)` would be a different
 *  language and would not carry it.  Defined ahead of the highlight styles
 *  because each style is scoped to its language. */
const LATEX = StreamLanguage.define(stex);

/** The figure scripts the agent writes, and any other `.py` in the
 *  project.  The legacy mode names `self` as a token type of its own, and
 *  that is not a tag `@lezer/highlight` knows, so without the table here
 *  the console warned "Unknown highlighting tag self" once per page and
 *  the word took no style at all. */
const PYTHON = StreamLanguage.define({
  ...python,
  tokenTable: { self: tags.special(tags.variableName) },
});

/** A Markdown file's own language; see `markdown-mode.ts`. */
const MARKDOWN = StreamLanguage.define(markdownMode);

/** A BibTeX file's own language; see `bibtex-mode.ts`. */
const BIBTEX = StreamLanguage.define(bibtexMode);

/** LaTeX highlight style.
 *
 *  Comments use the dedicated `--syn-comment` moss-green token in upright type
 *  so CJK and Latin notes read with equal clarity. Regular commands fall back
 *  to `--nx-syn-keyword` (`--syn-command` in colour strategies) at
 *  `--nx-weight-cmd`, while structural landmarks (`\section`, `\begin`, `\end`,
 *  `\documentclass`) receive `--nx-weight-strong` through `.nx-syn-bold`. */
const latexHighlight = HighlightStyle.define([
  { tag: tags.comment, color: "var(--syn-comment, var(--ink-3))" },
  {
    tag: tags.keyword,
    color: "var(--nx-syn-keyword, var(--ink))",
    fontWeight: "var(--nx-weight-cmd, var(--nx-weight-strong, 600))",
  },
  {
    tag: tags.tagName,
    color: "var(--nx-syn-keyword, var(--ink))",
    fontWeight: "var(--nx-weight-cmd, var(--nx-weight-strong, 600))",
  },
  { tag: tags.atom, color: "var(--ink-2)" },
  { tag: tags.string, color: "var(--ink-2)" },
  { tag: tags.bracket, color: "var(--syn-bracket, var(--ink-3))" },
  { tag: tags.number, color: "var(--ink-2)" },
  { tag: tags.variableName, color: "var(--ink-2)" },
  { tag: tags.typeName, color: "var(--ink-2)" },
  { tag: tags.emphasis, fontStyle: "italic" },
  { tag: tags.strong, fontWeight: "var(--nx-weight-strong, 600)" },
], { scope: LATEX });

const bibtexHighlight = HighlightStyle.define([
  { tag: tags.comment, color: "var(--syn-comment, var(--ink-3))" },
  {
    tag: tags.keyword,
    color: "var(--nx-py-keyword, var(--nx-syn-keyword, var(--ink)))",
    fontWeight: "var(--nx-weight-strong, 600)",
  },
  {
    tag: tags.definition(tags.variableName),
    color: "var(--nx-py-string, var(--ink))",
    fontWeight: "var(--nx-weight-strong, 600)",
  },
  { tag: tags.propertyName, color: "var(--nx-py-name, var(--ink-2))" },
  { tag: tags.string, color: "var(--ink)" },
  { tag: tags.number, color: "var(--nx-py-number, var(--ink-2))" },
  { tag: tags.atom, color: "var(--nx-py-builtin, var(--ink-2))" },
  { tag: tags.bracket, color: "var(--syn-bracket, var(--ink-3))" },
  { tag: tags.operator, color: "var(--syn-bracket, var(--ink-3))" },
  { tag: tags.punctuation, color: "var(--syn-bracket, var(--ink-3))" },
], { scope: BIBTEX });

/** Script highlight style sharing the same code display tokens. */
const scriptRules = [
  { tag: tags.comment, color: "var(--syn-comment, var(--ink-3))" },
  {
    tag: tags.keyword,
    color: "var(--nx-py-keyword, var(--nx-syn-keyword, var(--ink)))",
    fontWeight: "var(--nx-weight-strong, 600)",
  },
  {
    tag: tags.definition(tags.variableName),
    color: "var(--nx-py-name, var(--ink))",
    fontWeight: "var(--nx-weight-strong, 600)",
  },
  { tag: tags.standard(tags.variableName), color: "var(--nx-py-builtin, var(--ink-2))" },
  { tag: tags.meta, color: "var(--nx-py-builtin, var(--ink-2))" },
  { tag: tags.string, color: "var(--nx-py-string, var(--ink-2))" },
  { tag: tags.number, color: "var(--nx-py-number, var(--ink-2))" },
  { tag: tags.variableName, color: "var(--ink)" },
  { tag: tags.propertyName, color: "var(--ink-2)" },
  { tag: tags.special(tags.variableName), color: "var(--nx-py-builtin, var(--ink-2))" },
  { tag: tags.bracket, color: "var(--syn-bracket, var(--ink-3))" },
  { tag: tags.operator, color: "var(--ink)" },
];
const pythonHighlight = HighlightStyle.define(scriptRules, { scope: PYTHON });

/** Markdown highlight style sharing the same calm comment and structure tokens. */
const markdownHighlight = HighlightStyle.define([
  { tag: tags.heading, color: "var(--nx-py-keyword, var(--nx-syn-keyword, var(--ink)))", fontWeight: "var(--nx-weight-strong, 600)" },
  { tag: tags.strong, fontWeight: "var(--nx-weight-strong, 600)" },
  { tag: tags.emphasis, fontStyle: "italic" },
  { tag: tags.monospace, color: "var(--nx-py-number, var(--ink-2))" },
  { tag: tags.link, color: "var(--nx-py-name, var(--ink-2))" },
  { tag: tags.url, color: "var(--nx-py-string, var(--ink-2))" },
  { tag: tags.meta, color: "var(--syn-bracket, var(--ink-3))" },
  { tag: tags.contentSeparator, color: "var(--syn-bracket, var(--ink-3))" },
  { tag: tags.comment, color: "var(--syn-comment, var(--ink-3))" },
], { scope: MARKDOWN });

/** The same look for every other language, so a Fortran source or a shell
 *  script reads like a figure script and takes the same colour switch.
 *  Unscoped, because it is only ever installed beside one code language;
 *  the type and the atom are what a mode for a typed language adds. */
const codeHighlight = HighlightStyle.define([
  ...scriptRules,
  { tag: tags.typeName, color: "var(--nx-py-builtin, var(--ink-2))" },
  { tag: tags.atom, color: "var(--nx-py-number, var(--ink-2))" },
]);

/** The languages a code file is drawn in, by extension, each fetched the
 *  first time a file of it is opened.  Fetched rather than bundled because
 *  the editor is in the first paint and its budget has no room for twenty
 *  modes nobody may open; a file whose language is still on its way, or is
 *  not here, is shown as plain text, which for a program's input or output
 *  (`.inp`, `.gjf`, `.out`, `.xyz`) is what it is anyway. */
const CODE_MODES: Record<string, () => Promise<StreamParser<unknown>>> = {};
const mode = (
  extensions: string[],
  load: () => Promise<StreamParser<unknown>>,
) => {
  for (const extension of extensions) CODE_MODES[extension] = load;
};
mode([".c", ".h"], () => import("@codemirror/legacy-modes/mode/clike").then((m) => m.c));
mode([".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx", ".cu"],
  () => import("@codemirror/legacy-modes/mode/clike").then((m) => m.cpp));
mode([".java"], () => import("@codemirror/legacy-modes/mode/clike").then((m) => m.java));
mode([".cs"], () => import("@codemirror/legacy-modes/mode/clike").then((m) => m.csharp));
mode([".kt"], () => import("@codemirror/legacy-modes/mode/clike").then((m) => m.kotlin));
mode([".scala"], () => import("@codemirror/legacy-modes/mode/clike").then((m) => m.scala));
mode([".f", ".for", ".f77", ".f90", ".f95", ".f03", ".f08", ".fpp"],
  () => import("@codemirror/legacy-modes/mode/fortran").then((m) => m.fortran));
mode([".sh", ".bash", ".zsh", ".slurm", ".sbatch", ".pbs"],
  () => import("@codemirror/legacy-modes/mode/shell").then((m) => m.shell));
mode([".jl"], () => import("@codemirror/legacy-modes/mode/julia").then((m) => m.julia));
mode([".r"], () => import("@codemirror/legacy-modes/mode/r").then((m) => m.r));
mode([".m"], () => import("@codemirror/legacy-modes/mode/octave").then((m) => m.octave));
mode([".js", ".mjs", ".cjs"],
  () => import("@codemirror/legacy-modes/mode/javascript").then((m) => m.javascript));
mode([".ts"], () => import("@codemirror/legacy-modes/mode/javascript").then((m) => m.typescript));
mode([".json"], () => import("@codemirror/legacy-modes/mode/javascript").then((m) => m.json));
mode([".toml"], () => import("@codemirror/legacy-modes/mode/toml").then((m) => m.toml));
mode([".yml", ".yaml"], () => import("@codemirror/legacy-modes/mode/yaml").then((m) => m.yaml));
mode([".xml"], () => import("@codemirror/legacy-modes/mode/xml").then((m) => m.xml));
mode([".html", ".htm"], () => import("@codemirror/legacy-modes/mode/xml").then((m) => m.html));
mode([".rs"], () => import("@codemirror/legacy-modes/mode/rust").then((m) => m.rust));
mode([".go"], () => import("@codemirror/legacy-modes/mode/go").then((m) => m.go));
mode([".lua"], () => import("@codemirror/legacy-modes/mode/lua").then((m) => m.lua));
mode([".pl", ".pm"], () => import("@codemirror/legacy-modes/mode/perl").then((m) => m.perl));
mode([".rb"], () => import("@codemirror/legacy-modes/mode/ruby").then((m) => m.ruby));
mode([".sql"], () => import("@codemirror/legacy-modes/mode/sql").then((m) => m.standardSQL));
mode([".css"], () => import("@codemirror/legacy-modes/mode/css").then((m) => m.css));
mode([".diff", ".patch"], () => import("@codemirror/legacy-modes/mode/diff").then((m) => m.diff));
mode([".ini", ".cfg", ".conf", ".properties"],
  () => import("@codemirror/legacy-modes/mode/properties").then((m) => m.properties));
mode([".wl", ".nb"],
  () => import("@codemirror/legacy-modes/mode/mathematica").then((m) => m.mathematica));
mode([".cmake"], () => import("@codemirror/legacy-modes/mode/cmake").then((m) => m.cmake));

/** Each code language once it has arrived, by extension. */
const codeLanguages = new Map<string, StreamLanguage<unknown>>();

/** Fetch the language `path` is drawn in, if it has one and it is not here
 *  yet.  The editor awaits this before it builds a file's state, so the
 *  file is drawn in its language from its first paint; a fetch that fails
 *  leaves it plain, which is still the file. */
export async function languageReady(path: string): Promise<void> {
  const extension = extensionOf(path);
  const load = CODE_MODES[extension];
  if (!load || codeLanguages.has(extension) || isScript(path) || !isCode(path)) return;
  try {
    codeLanguages.set(extension, StreamLanguage.define(await load()));
  } catch {
    /* plain text, which is what it is */
  }
}

/** Colour by family, over the lines actually on screen.
 *
 *  A `ViewPlugin` rather than a `HighlightStyle` because the family cannot
 *  be read off the token: `stex` reports `\\section`, `\\cite` and
 *  `\\usepackage` all as the same thing.  Only the visible ranges are
 *  scanned, and only on a change to the document or the viewport, so a
 *  10,000-line chapter costs the same as a short one.
 *
 *  The decorations are added whatever the setting says.  In the subtle mode
 *  every `--syn-*` token resolves to the ordinary ink, so the marks are
 *  there and invisible, and the switch is a change of two CSS variables
 *  rather than a reconfiguration of the editor.
 */
function commandFamilies(view: EditorView): DecorationSet {
  const mark = (family: string, structural: boolean) =>
    Decoration.mark({
      class: structural ? `nx-syn-${family} nx-syn-bold` : `nx-syn-${family}`,
    });
  const argument = (family: string) =>
    Decoration.mark({ class: `nx-syn-arg-${family}` });
  const optMark = Decoration.mark({ class: "nx-syn-opt" });
  const found: { from: number; to: number; deco: Decoration }[] = [];
  const add = (from: number, to: number, deco: Decoration) => {
    if (to > from) found.push({ from, to, deco });
  };
  let lastLine = -1;
  for (const range of view.visibleRanges) {
    let pos = range.from;
    while (pos <= range.to) {
      const line = view.state.doc.lineAt(pos);
      if (line.number === lastLine) { pos = line.to + 1; continue; }
      lastLine = line.number;

      const cut = commentStart(line.text);
      const text = cut < 0 ? line.text : line.text.slice(0, cut);

      // Single-line inline and display math spans (`$...$`, `$$...$$`, `\[...\]`).
      for (const span of inlineMath(text)) {
        add(
          line.from + span.from,
          line.from + span.to,
          Decoration.mark({ class: "nx-syn-inline-math" }),
        );
      }

      for (const hit of text.matchAll(/\\([a-zA-Z@]+\*?)/g)) {
        const name = hit[1];
        const at = hit.index ?? 0;
        const after = at + 1 + name.length;
        let family = familyOf(name);
        const bare = name.endsWith("*") ? name.slice(0, -1) : name;

        const environment =
          bare === "begin" || bare === "end" ? braceAfter(text, after) : null;
        if (environment) {
          family = familyOfEnvironment(
            text.slice(environment.open + 1, environment.close),
          );
        }
        if (!family) continue;

        add(line.from + at, line.from + after, mark(family, STRUCTURAL_BOLD.has(bare)));

        // Optional `[...]` argument directly following a recognized command.
        const opt = optionalBracketAfter(text, after);
        if (opt && opt.close > opt.open + 1) {
          add(line.from + opt.open + 1, line.from + opt.close, optMark);
        }

        if (environment) {
          add(
            line.from + environment.open + 1,
            line.from + environment.close,
            argument(family),
          );
        } else if (ARG_COLORED.has(bare)) {
          const arg = braceAfter(text, after);
          if (arg && arg.close > arg.open + 1) {
            add(
              line.from + arg.open + 1,
              line.from + arg.close,
              argument(family),
            );
          }
        }
      }
      pos = line.to + 1;
    }
  }
  found.sort((a, b) => a.from - b.from || b.to - a.to);
  const builder = new RangeSetBuilder<Decoration>();
  for (const range of found) builder.add(range.from, range.to, range.deco);
  return builder.finish();
}

const DISPLAY_MATH_MARK = Decoration.mark({ class: "nx-syn-inline-math" });

function buildDisplayMath(doc: EditorState["doc"]): DecorationSet {
  const lines: string[] = [];
  for (let i = 1; i <= doc.lines; i += 1) lines.push(doc.line(i).text);
  const spans = scanDisplayMathSpans(lines);
  const builder = new RangeSetBuilder<Decoration>();
  for (const span of spans) {
    const line = doc.line(span.line);
    if (span.to > span.from) {
      builder.add(line.from + span.from, line.from + span.to, DISPLAY_MATH_MARK);
    }
  }
  return builder.finish();
}

const displayMathField = StateField.define<DecorationSet>({
  create(state) {
    return buildDisplayMath(state.doc);
  },
  update(value, tr) {
    return tr.docChanged ? buildDisplayMath(tr.state.doc) : value;
  },
  provide: (field) => EditorView.decorations.from(field),
});

const familyHighlight = ViewPlugin.fromClass(
  class {
    decorations: DecorationSet;
    constructor(view: EditorView) {
      this.decorations = commandFamilies(view);
    }
    update(update: ViewUpdate) {
      if (update.docChanged || update.viewportChanged) {
        this.decorations = commandFamilies(update.view);
      }
    }
  },
  { decorations: (plugin) => plugin.decorations },
);

/** Where the spell checker goes when it is switched on. */
export const spellCompartment = new Compartment();
/** Grammar, likewise: empty until the writer turns it on, and filled from
 *  the grammar chunk, whose Harper is sixteen megabytes of WebAssembly. */
export const grammarCompartment = new Compartment();
/** Where Vim or Emacs goes when one is chosen; `[]` otherwise, so a
 *  session that wants neither pays nothing.  First in the extensions so
 *  its keys are seen before the app's own. */
export const keymapCompartment = new Compartment();
/** Comments' underline, gutter and key, filled by the lazily loaded
 *  `EditorComments` so none of it is in the entry bundle; like the keymap,
 *  re-applied after every swap, since each file's state starts it empty. */
export const commentCompartment = new Compartment();
/** Held shut while a file swap is in flight.
 *
 *  Opening a file is three awaits long: connect, open the shared
 *  document, wait for its first sync.  Until the last of them returns the
 *  view still holds the file the writer was in, so a keystroke in that
 *  window was applied to the previous document and written to the
 *  previous file.  On a fast local server the window is a few
 *  milliseconds; on a slow link it is long enough to type a word into,
 *  and the word lands in a file nobody is looking at.
 *
 *  So the view is made uneditable for the length of the swap.  A dropped
 *  keystroke is a nuisance the writer sees at once; a keystroke saved
 *  into the wrong file is a corruption they find much later, if at all.
 */
export const swapCompartment = new Compartment();
/** Controls whether long lines wrap inside the viewport; reconfigured live
 *  when the user toggles Word Wrap in Settings. */
export const wordWrapCompartment = new Compartment();

export type Mark = {
  line: number;
  severity: "error" | "warning";
  /** 1-based, or null when the tool that found this had no column to give.
   *  A mark without one draws no underline at all -- see `markField`. */
  column: number | null;
};

/** At most this many underlines on one line.  chktex on a dense preamble
 *  finds dozens; past three the underlines are the mess they were brought
 *  in to replace, and the diagnostics drawer still lists every one. */
const MAX_UNDERLINES_PER_LINE = 3;
/** And at most this many marks in one file, for the same reason. */
const MAX_MARKS = 200;
/** How far an underline may run before it stops pointing at a token and
 *  starts highlighting a passage. */
const MAX_TOKEN = 40;
/** Characters that end the token an underline covers.  A leading backslash
 *  is deliberately not one of them, so `\\citep` underlines as one word. */
const TOKEN_BREAK = new Set([" ", "\t", "{", "}", "$", "%", "\\"]);

/** Where the underline for a mark should start and end, or null when there
 *  is nothing worth pointing at.
 *
 *  Column 1 is treated as no column at all: chktex reports it for a large
 *  share of its findings, which is indistinguishable from having nothing
 *  better to say, and the LaTeX log has no column ever.
 */
export function tokenAt(
  text: string,
  column: number | null,
): { from: number; to: number } | null {
  if (column == null || column < 2) return null;
  const start = column - 1;
  if (start >= text.length) return null;
  let end = start;
  // The first character is taken whatever it is -- a backslash starts a
  // command, and a break character on its own is still the thing chktex is
  // pointing at.
  while (end < text.length && end - start < MAX_TOKEN) {
    if (end > start && TOKEN_BREAK.has(text[end])) break;
    end += 1;
  }
  if (end <= start) return null;
  return { from: start, to: end };
}

export const setMarks = StateEffect.define<Mark[]>();
/** Lines that differ from the live file, while an old version is on screen. */
export const setDiff = StateEffect.define<number[]>();
/** A range to flash. `word` flashes the range alone, outlined, for a jump
 *  that selected a word; otherwise the whole line flashes with it. */
export const flashRange = StateEffect.define<{ from: number; to: number; word?: boolean } | null>();
/** Drop the fading highlight once it has finished fading. */
export const clearFlash = StateEffect.define<null>();

/** The selection is the word a double-click on a preview landed on.
 *
 *  Rendered beside its drawing, the jump's selection was the faintest
 *  thing on its line: the editor marks every other copy of a selected word
 *  in green, so a paragraph with the word four times showed three loud
 *  copies and one quiet one, and the selection's Comment row came up over
 *  it. Neither is asked for by a jump, so both wait until the writer
 *  changes the selection or the text. */
export const jumpSelected = StateEffect.define<boolean>();
export const jumpedField = StateField.define<boolean>({
  create: () => false,
  update(value, tr) {
    for (const effect of tr.effects) if (effect.is(jumpSelected)) return effect.value;
    return tr.selection || tr.docChanged ? false : value;
  },
  provide: (field) => EditorView.editorAttributes.from(field, (on): Record<string, string> => (on ? { class: "cm-jumped" } : {})),
});

const markField = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(marks, tr) {
    for (const effect of tr.effects) {
      if (!effect.is(setMarks)) continue;
      const builder: any[] = [];
      // One gutter bar per line, and the error wins where both land on the
      // same one -- the array used to decide that by accident, whichever
      // came first.
      const bars = new Map<number, "error" | "warn">();
      // Underlines are deduplicated on line *and* column, so two findings
      // on one line each point at their own token.  Collapsing them by line
      // was why the drawer's count and the editor never agreed.
      const drawn = new Set<string>();
      const perLine = new Map<number, number>();
      for (const mark of effect.value) {
        if (mark.line < 1 || mark.line > tr.state.doc.lines) continue;
        if (drawn.size >= MAX_MARKS) break;
        const line = tr.state.doc.line(mark.line);
        const cls = mark.severity === "error" ? "error" : "warn";
        if (bars.get(mark.line) !== "error") bars.set(mark.line, cls);

        // No column means no underline.  A dotted rule under a whole line
        // of LaTeX points at nothing the gutter bar has not already said,
        // and it is drawn through text the writer is trying to read; every
        // compile error takes this branch, because the LaTeX log has no
        // columns.
        const span = tokenAt(line.text, mark.column ?? null);
        if (!span) continue;
        const key = `${mark.line}:${mark.column}:${cls}`;
        if (drawn.has(key)) continue;
        const already = perLine.get(mark.line) ?? 0;
        if (already >= MAX_UNDERLINES_PER_LINE) continue;
        drawn.add(key);
        perLine.set(mark.line, already + 1);
        builder.push(
          Decoration.mark({ class: `cm-mark-${cls}` }).range(
            line.from + span.from,
            line.from + span.to,
          ),
        );
      }
      for (const [line, cls] of bars) {
        builder.push(
          Decoration.line({ class: `cm-gutter-${cls}` }).range(
            tr.state.doc.line(line).from,
          ),
        );
      }
      builder.sort((a, b) => a.from - b.from || a.value.startSide - b.value.startSide);
      return Decoration.set(builder, true);
    }
    return tr.docChanged ? marks.map(tr.changes) : marks;
  },
  provide: (field) => EditorView.decorations.from(field),
});

const diffField = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(current, tr) {
    for (const effect of tr.effects) {
      if (!effect.is(setDiff)) continue;
      const marks = effect.value
        .filter((line) => line >= 1 && line <= tr.state.doc.lines)
        .map((line) =>
          Decoration.line({ class: "cm-version-changed" }).range(
            tr.state.doc.line(line).from,
          ),
        );
      return Decoration.set(marks, true);
    }
    return current;
  },
  provide: (field) => EditorView.decorations.from(field),
});

const flashField = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(current, tr) {
    for (const effect of tr.effects) {
      if (!effect.is(flashRange)) continue;
      if (!effect.value) {
        // Swap to the fading class rather than dropping the decoration, so
        // the highlight leaves the way the specification asks -- over
        // 450 ms -- instead of snapping off in one frame.
        const existing: any[] = [];
        current.between(0, tr.state.doc.length, (from, to, value) => {
          const spec = (value as any).spec ?? {};
          const word = spec.class?.includes("cm-word-flash");
          if (!word && !spec.class?.includes("cm-line-flash")) return;
          const fading = word ? "cm-word-fading" : "cm-line-fading";
          existing.push(
            (spec.widget || to === from
              ? Decoration.line({ class: fading })
              : Decoration.mark({ class: fading })
            ).range(from, to === from ? undefined : to) as any,
          );
        });
        return existing.length ? Decoration.set(existing, true) : Decoration.none;
      }
      const { from, to, word } = effect.value;
      if (word && to > from) {
        return Decoration.set([Decoration.mark({ class: "cm-word-flash" }).range(from, to)]);
      }
      return Decoration.set([
        Decoration.line({ class: "cm-line-flash" }).range(
          tr.state.doc.lineAt(from).from,
        ),
        ...(to > from
          ? [Decoration.mark({ class: "cm-line-flash" }).range(from, to)]
          : []),
      ]);
    }
    for (const effect of tr.effects) {
      if (effect.is(clearFlash)) return Decoration.none;
    }
    return tr.docChanged ? current.map(tr.changes) : current;
  },
  provide: (field) => EditorView.decorations.from(field),
});

export function marksFor(
  diagnostics: Diagnostic[],
  path: string,
  show: { errors: boolean; warnings: boolean } = { errors: true, warnings: true },
): Mark[] {
  return diagnostics
    .filter((d) => d.file === path && d.line)
    .filter((d) => (d.severity === "error" ? show.errors : show.warnings))
    .map((d) => ({
      line: d.line as number,
      severity: d.severity === "error" ? ("error" as const) : ("warning" as const),
      column: d.column ?? null,
    }));
}

/** Everything both the live editor and a historical view want.
 *
 *  Not undo.  A live editor's undo belongs to the scoped `Y.UndoManager`
 *  that `collab.ts` builds, which tracks only what this keyboard typed;
 *  CodeMirror's own `history()` tracks every transaction, including the
 *  one that carries the whole file in from the socket.  See `withHistory`.
 */
/** Enter at the end of a `\begin{x}` line writes the block.
 *
 *  The caret lands on the empty line between the two, indented to match,
 *  which is where the writer was going to type anyway.
 */
function closeEnvironment(view: EditorView): boolean {
  const { state } = view;
  if (state.selection.ranges.length !== 1 || !state.selection.main.empty) {
    return false;
  }
  const at = state.selection.main.head;
  const line = state.doc.lineAt(at);
  // At the end of the line, not in the middle of it: pressing Enter to
  // split `\begin{figure}` away from something after it is a different
  // gesture and must stay what it was.
  if (at !== line.to) return false;
  // The line before the document, because `state.doc.toString()` is the
  // whole buffer and this runs on every press of Enter, almost all of
  // which are on lines that open nothing.
  if (!opensEnvironment(line.text)) return false;
  const name = environmentToClose(line.text, state.doc.toString());
  if (!name) return false;
  const pad = indentOf(line.text);
  const insert = `\n${pad}  \n${pad}\\end{${name}}`;
  view.dispatch({
    changes: { from: at, insert },
    selection: { anchor: at + 1 + pad.length + 2 },
    scrollIntoView: true,
    userEvent: "input.complete",
  });
  return true;
}

/** Which language a buffer speaks.
 *
 *  A compartment, because the view is one object swapped between files
 *  with `setState`, and every state carries its own language: a chapter
 *  and a script are open at once and each has to keep its own.  The
 *  LaTeX extensions that make no sense over Python live here too, so a
 *  script does not offer `\section` completions on a backslash, follow
 *  `\ref` links, colour command families or float maths on hover. */
export const languageCompartment = new Compartment();

/** Follow a cross reference under the pointer.
 *
 *  The modifier is Ctrl on Linux and Windows and Cmd on a Mac, which is
 *  what every editor with a go-to-definition uses. CodeMirror reads the
 *  same one for a second cursor, and since the editor allows several
 *  selections a modifier-click that is *not* on a link adds one, which is
 *  CodeMirror's meaning for it and is left alone. The handler claims the
 *  event only when there is a link under the pointer, so a `\ref` costs
 *  one place a second cursor cannot be put by mouse, and nothing else.
 */
function followLinks(
  symbols: () => Symbols | null,
  open: (path: string, line?: number) => void,
) {
  return EditorView.domEventHandlers({
    mousedown(event, view) {
      if (event.button !== 0) return false;
      if (!(mac() ? event.metaKey : event.ctrlKey)) return false;
      const at = view.posAtCoords({ x: event.clientX, y: event.clientY });
      if (at === null) return false;
      const line = view.state.doc.lineAt(at);
      const link = linkAt(line.text, at - line.from);
      // A citation names a paper, not a place in this project, so there
      // is nothing to open and the click stays CodeMirror's.
      if (!link || link.kind === "cite") return false;
      const target = link.kind === "ref"
        ? labelTarget(link.name, symbols())
        : link.kind === "source"
          ? sourceTarget(link.name, symbols())
          : inputTarget(link.name, symbols());
      if (!target) {
        // Not a fall-through to multi-cursor: a click that was aimed at a
        // reference and quietly did something else reads as the editor
        // misbehaving. The hover already says the target is missing.
        event.preventDefault();
        return true;
      }
      event.preventDefault();
      if (typeof target === "string") open(target);
      else open(target.file, target.line);
      return true;
    },
  });
}

/** The gutter's marker: a small chevron that turns when the fold is
 *  closed, in the gutter's own ink, rather than the library's triangle. */
function foldMarker(open: boolean): HTMLElement {
  const span = document.createElement("span");
  span.className = "cm-foldMarker";
  span.textContent = open ? "⌄" : "›";
  span.title = open ? "Fold" : "Unfold";
  return span;
}

/** F2 on a `\label`, a `\ref` or a `\cite`: the rename, the way every
 *  editor with a rename binds it.  Anywhere else the key does nothing. */
function renameKey(onSymbol: OnSymbol): Extension {
  return keymap.of([{
    key: "F2",
    run: (view) => {
      const head = view.state.selection.main.head;
      const line = view.state.doc.lineAt(head);
      const link = linkAt(line.text, head - line.from);
      const kind = link?.kind === "ref" ? "label" : link?.kind === "cite" ? "cite" : null;
      if (!link || !kind) return false;
      onSymbol(kind, link.name, true);
      return true;
    },
  }]);
}

function base(): Extension[] {
  return [
    keymapCompartment.of([]),
    commentCompartment.of([]),
    swapCompartment.of([]),
    lineNumbers(),
    // The fold markers, drawn only where `latexFolding` answers, and a
    // placeholder that says how much is hidden rather than an ellipsis.
    // `foldKeymap` is Mod-Shift-[ and Mod-Shift-] to fold and unfold the
    // section or environment the caret is in, and Mod-Alt-[ and ] for
    // everything at once.
    foldGutter({ markerDOM: foldMarker }),
    codeFolding({
      placeholderDOM: (_view, onclick, prepared) => {
        const span = document.createElement("span");
        span.className = "cm-foldPlaceholder";
        span.textContent = prepared ? `${prepared} lines` : "…";
        span.title = "Unfold";
        span.setAttribute("aria-label", "folded lines");
        span.onclick = onclick;
        return span;
      },
      preparePlaceholder: (state, range) =>
        state.doc.lineAt(range.to).number - state.doc.lineAt(range.from).number,
    }),
    drawSelection(),
    highlightSpecialChars(),
    highlightActiveLine(),
    highlightActiveLineGutter(),
    highlightSelectionMatches(),
    // Several selections at once, which is what a column is.
    // `rectangularSelection()` had been installed for a year and did
    // nothing: without this facet every multi-range selection is reduced
    // to its main range before it is drawn, so an Alt-drag collapsed to a
    // single caret. The crosshair is the cue that Alt is held.
    EditorState.allowMultipleSelections.of(true),
    rectangularSelection(),
    crosshairCursor(),
    bracketMatching(),
    // Ahead of `closeBrackets`, which is the extension it overrules: a
    // dollar with a backslash in front of it is a currency sign and must
    // not be given a closer.  `closeBrackets` decides by what follows the
    // caret and there is nothing after a price at the end of a sentence,
    // so `\$100 in all.` came out with a stray `$` on the end of it.
    EditorView.inputHandler.of((view, from, to, text) => {
      if (text !== "$" || from !== to) return false;
      const line = view.state.doc.lineAt(from);
      if (!isEscaped(line.text, from - line.from)) return false;
      view.dispatch({
        changes: { from, insert: "$" },
        selection: { anchor: from + 1 },
        scrollIntoView: true,
        userEvent: "input.type",
      });
      return true;
    }),
    closeBrackets(),
    // The keymap alone was bound, which meant Ctrl-F installed the search
    // extension and opened nothing: the panel field is added by the same
    // transaction that asks to show it, and a field added in a transaction
    // does not see that transaction's effects.  The second press worked.
    // A LaTeX editor with no find and replace, one line away from having it.
    // The panel is the kit's; the commands and the keys stay the library's.
    search({ top: true, createPanel: createFindPanel }),
    keymap.of([
      ...closeBracketsKeymap,
      // Ahead of the default Enter, and it only claims the key when there
      // is a block to close: everywhere else it returns false and the
      // default runs. A `\begin{figure}` typed by hand never produced its
      // `\end{figure}`; that happened only when the completion list was
      // used, which is the case where the writer already knew the name.
      { key: "Enter", run: closeEnvironment },
      // Without its Mod-Enter, which inserts a blank line: that chord is
      // the app's, reveal on the page or run the script, and the app
      // yields to a key the editor has answered, so the editor's own
      // binding took the key and a script stopped running from the
      // keyboard. Before the app yielded, both ran, and every Ctrl-Enter
      // run left a blank line under the caret that nobody noticed.
      ...defaultKeymap.filter((binding) => binding.key !== "Mod-Enter"),
      ...searchKeymap,
      // Ahead of `indentWithTab`, which would otherwise take the key.
      // `acceptCompletion` returns false when no list is open or nothing
      // in it is selected, so a Tab typed anywhere else still indents.
      // The completion keymap binds Enter alone, and a writer whose hands
      // know Tab from every other editor pressed it and got an indent in
      // front of the half-typed command.
      { key: "Tab", run: acceptCompletion },
      indentWithTab,
      // A second chord for the two cursor commands `defaultKeymap` binds
      // to Ctrl-Alt-Up and Ctrl-Alt-Down: GNOME takes those for switching
      // workspaces on many installs, and some window managers take
      // Alt-drag before the browser sees it, so a table needs a route to
      // a column that no desktop is sitting on.
      { key: "Mod-Shift-Alt-ArrowUp", run: addCursorAbove },
      { key: "Mod-Shift-Alt-ArrowDown", run: addCursorBelow },
      // Ahead of `foldKeymap`'s own binding for the same chord, which
      // folds only a range starting on the caret's line.
      { key: "Mod-Shift-[", run: foldEnclosing },
      ...foldKeymap,
    ]),
    syntaxHighlighting(latexHighlight),
    // Empty until the writer asks for spell checking, and filled by a
    // dynamic import when they do: the checker and its word list are a
    // hundred kilobytes that an editor with the setting off should never
    // pay for, in bytes or in work per keystroke.
    spellCompartment.of([]),
    grammarCompartment.of([]),
    indentGuides(),
    wordWrapCompartment.of(EditorView.lineWrapping),
    // The document is an ARIA textbox; without a name it is announced as an
    // unlabelled input, which is the least useful thing to hear about the
    // one region of this app that holds the writing.
    EditorView.contentAttributes.of({ "aria-label": "The document source" }),
  ];
}

/** What the language compartment holds for a file at `path`.
 *
 *  `complete` is false for the read-only panes, which never offered
 *  completions; `follow` is absent there too, since following a reference
 *  out of a version being read is a jump with no way back. */
export function languageFor(
  path: string,
  symbols: () => Symbols | null,
  options: {
    follow?: (path: string, line?: number) => void;
    complete?: boolean;
    /** The facts for a figure, for the hover on `\includegraphics`. */
    figure?: (path: string) => FigureFacts | null;
    /** The tooltip's Find references and Rename, and F2 on a name. */
    onSymbol?: OnSymbol;
    /** The formula card's Copy as SVG and Save as PNG. */
    onEquation?: OnEquation;
    /** Where the file sits among the documents, so citation completion
     *  offers the bibliography its document reads. */
    citeScope?: () => CiteScope | null;
    quickInput?: CompletionSource;
  } = {},
): Extension[] {
  if (isScript(path)) {
    return [
      PYTHON,
      syntaxHighlighting(pythonHighlight),
      // Four spaces, which is what the seeded helper and every script the
      // agent writes use, and what Tab inserts.
      indentUnit.of("    "),
    ];
  }
  if (isCode(path)) {
    // Anything that is not prose: a source file in its language once
    // `languageReady` has fetched it, and a program's input, output or
    // coordinates as plain text. LaTeX's mode was the default for these,
    // and drew every `%mem=` as a comment and every `$` as maths.
    const language = codeLanguages.get(extensionOf(path));
    return language ? [language, syntaxHighlighting(codeHighlight)] : [];
  }
  if (isMarkdown(path)) {
    // Its own language rather than LaTeX's, which it fell through to:
    // there a `%` began a comment and a `$` began maths.  The spell
    // checker and the preview pane are what a note needs besides.
    return [MARKDOWN, syntaxHighlighting(markdownHighlight)];
  }
  if (!isTeXFamily(path)) {
    // A `.txt`, or a name with no extension, the README it usually is:
    // prose, which the spell checker reads, in no language at all.
    return [];
  }
  if (isBib(path)) {
    return [
      BIBTEX,
      syntaxHighlighting(bibtexHighlight),
      BIBTEX.data.of({ closeBrackets: { brackets: ["(", "[", "{", '"'] } }),
      ...(options.complete ? [bibCompletions()] : []),
    ];
  }
  return [
    LATEX,
    // `$` is the character a LaTeX writer types most after a letter, and
    // `closeBrackets()` reads its set from the language rather than from
    // its own options, so a stock stex mode pairs ( [ { ' " and leaves
    // maths out. The language's own data is where that answer belongs.
    LATEX.data.of({
      closeBrackets: { brackets: ["(", "[", "{", "'", '"', "$"] },
    }),
    displayMathField,
    familyHighlight,
    environmentMatching(),
    // Sections and environments fold; see `folds.ts`.  Here rather than
    // in `base()` so a Python script, which has no sections, gets no
    // gutter, and the read-only version view folds like the live one.
    latexFolding(),
    mathHover(symbols, options.figure, options.onSymbol, options.onEquation),
    afterEndOfDocument(),
    ...(options.onSymbol ? [renameKey(options.onSymbol)] : []),
    ...(options.follow ? [followLinks(symbols, options.follow)] : []),
    ...(options.complete ? [latexCompletions(symbols, options.citeScope, options.quickInput)] : []),
  ];
}

export function extensions(
  /** `local` is false when the change arrived from the shared document
   *  rather than from this keyboard -- a collaborator typing, or the first
   *  sync when a file is opened. The caller needs to tell them apart: a
   *  keystroke here means the preview is behind before the server has heard
   *  about it, and a change from anywhere else is already the server's news
   *  to tell. */
  onChange: (local: boolean) => void,
  onCursor: (
    line: number,
    column: number,
    selection: string,
    /** The lines the selection covers, so a question about it can say
     *  where it is. Null when nothing is selected. */
    span: { fromLine: number; toLine: number } | null,
  ) => void,
  /** The annotation the Yjs binding marks its own transactions with. A ref
   *  rather than a value: the binding is imported on demand, long after
   *  these extensions are built. */
  remote?: { current: unknown },
): Extension[] {
  return [
    ...base(),
    markField,
    flashField,
    jumpedField,
    // Every file type the merge can mark, not only LaTeX, and never the
    // read-only version view, where nothing can be chosen.
    conflictBars(),
    EditorView.updateListener.of((update) => {
      if (update.docChanged) {
        const marker = remote?.current as any;
        const fromElsewhere = Boolean(marker) && update.transactions.some(
          (transaction) => transaction.annotation(marker) !== undefined,
        );
        onChange(!fromElsewhere);
      }
      if (update.selectionSet || update.docChanged) {
        const range = update.state.selection.main;
        const line = update.state.doc.lineAt(range.head);
        // The selection goes with the position: "rewrite this" needs to
        // know what "this" is, and the agent should not have to guess.
        const selection = range.empty
          ? ""
          : update.state.sliceDoc(range.from, range.to).slice(0, 20000);
        const span = range.empty
          ? null
          : {
              fromLine: update.state.doc.lineAt(range.from).number,
              toLine: update.state.doc.lineAt(range.to).number,
            };
        onCursor(line.number, range.head - line.from + 1, selection, span);
      }
    }),
  ];
}

/** For showing an old version.
 *
 *  The update listener is *absent*, not disabled.  That listener is what
 *  arms the autosave, and the one unacceptable failure here is writing
 *  last week's chapter over today's: with no listener in the state, no
 *  dispatch of any kind can start a save.  readOnly and editable are the
 *  second and third locks on the same door.
 */
export function viewExtensions(): Extension[] {
  return [
    ...base(),
    ...withHistory(),
    diffField,
    EditorState.readOnly.of(true),
    EditorView.editable.of(false),
  ];
}

/** CodeMirror's own undo, for the panes that have no shared document
 *  behind them: a version being read, and the read-only fallback a file
 *  gets when it could not be connected.  Nothing in either can be edited,
 *  so this exists to answer Ctrl+Z rather than let the browser have it.
 *
 *  The live editor must not have this.  Its undo arrives with `yCollab`,
 *  which installs the scoped `Y.UndoManager` and, since R-029, the keymap
 *  that reaches it.
 */
function withHistory(): Extension[] {
  return [history(), keymap.of(historyKeymap)];
}

export function freshState(
  text: string,
  ext: Extension[],
  language: Extension[] = [],
): EditorState {
  return EditorState.create({
    doc: text,
    extensions: [...ext, languageCompartment.of(language)],
  });
}
