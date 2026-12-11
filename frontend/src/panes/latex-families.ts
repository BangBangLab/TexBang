// Which family a control sequence belongs to.
//
// The `stex` mode hands back one token type for every command in the
// document -- `\section`, `\cite` and `\usepackage` are all a "tag" -- so a
// highlight style keyed on token types cannot tell them apart however many
// colours it is given.  Telling them apart is the whole point of colouring
// them, so the family is decided here, by name, and applied as a decoration
// over the visible lines.
//
// The lists are deliberately finite.  Anything not named falls through to
// the ordinary command styling, which is what every package-specific macro
// in a real preamble should do: guessing a family from the shape of a name
// would put `\mycommand` in a colour that means something it does not.

export type Family = "structure" | "env" | "math" | "cite" | "preamble";

/** Where you are in the document. */
const STRUCTURE = [
  "part", "chapter", "section", "subsection", "subsubsection",
  "paragraph", "subparagraph", "title", "author", "date", "thanks",
  "maketitle", "tableofcontents", "listoffigures", "listoftables",
  "appendix", "frontmatter", "mainmatter", "backmatter",
];

/** Environments, and the things that only ever appear inside one. */
const ENV = [
  "begin", "end", "item", "caption", "captionsetup", "includegraphics",
  "hline", "cline", "toprule", "midrule", "bottomrule", "multicolumn",
  "multirow", "centering", "raggedright", "raggedleft", "rowcolor",
  "cellcolor", "resizebox", "subfloat", "subfigure", "adjustbox",
  "centerline", "columnwidth", "textwidth", "linewidth", "tabularnewline",
];

/** Mathematics: the operators, the accents and the Greek. */
const MATH = [
  "frac", "dfrac", "tfrac", "sqrt", "sum", "prod", "int", "iint", "iiint",
  "oint", "lim", "limits", "nolimits", "infty", "partial", "nabla",
  "cdot", "cdots", "ldots", "dots", "vdots", "ddots", "times", "div",
  "pm", "mp", "leq", "geq", "neq", "approx", "equiv", "sim", "simeq",
  "propto", "ll", "gg", "subset", "supset", "in", "notin", "forall",
  "exists", "rightarrow", "leftarrow", "leftrightarrow", "Rightarrow",
  "Leftarrow", "Leftrightarrow", "to", "mapsto", "langle", "rangle",
  "lvert", "rvert", "lVert", "rVert", "left", "right", "big", "Big",
  "bigg", "Bigg", "mathrm", "mathbf", "mathcal", "mathbb", "mathit",
  "mathsf", "mathtt", "mathfrak", "operatorname", "hat", "vec", "bar",
  "tilde", "dot", "ddot", "overline", "underline", "overbrace",
  "underbrace", "quad", "qquad", "nonumber", "notag", "substack",
  "alpha", "beta", "gamma", "delta", "epsilon", "varepsilon", "zeta",
  "eta", "theta", "vartheta", "iota", "kappa", "lambda", "mu", "nu",
  "xi", "pi", "varpi", "rho", "varrho", "sigma", "varsigma", "tau",
  "upsilon", "phi", "varphi", "chi", "psi", "omega",
  "Gamma", "Delta", "Theta", "Lambda", "Xi", "Pi", "Sigma", "Upsilon",
  "Phi", "Psi", "Omega",
];

/** Everything that points somewhere else. */
const CITE = [
  "cite", "citep", "citet", "citealp", "citealt", "citeauthor", "citeyear",
  "citenum", "textcite", "parencite", "autocite", "footcite", "supercite",
  "ref", "eqref", "autoref", "cref", "Cref", "vref", "pageref", "nameref",
  "label", "bibliography", "bibliographystyle", "printbibliography",
  "addbibresource", "footnote", "footnotemark", "footnotetext",
  "url", "href", "doi", "hyperref",
];

/** Setup: the part of the file that is not the writing. */
const PREAMBLE = [
  "documentclass", "usepackage", "RequirePackage", "newcommand",
  "renewcommand", "providecommand", "DeclareMathOperator", "newenvironment",
  "renewenvironment", "newtheorem", "setlength", "addtolength",
  "definecolor", "geometry", "input", "include", "includeonly",
  "graphicspath", "pagestyle", "thispagestyle", "newcolumntype",
  "setcounter", "addtocounter", "numberwithin", "AtBeginDocument",
  "makeatletter", "makeatother", "usetikzlibrary", "hypersetup",
  "bibliographystyle", "linespread", "pagenumbering", "newpage",
  "clearpage", "cleardoublepage", "pagebreak",
];

const BY_NAME = new Map<string, Family>();
for (const [family, names] of [
  ["structure", STRUCTURE], ["env", ENV], ["math", MATH],
  ["cite", CITE], ["preamble", PREAMBLE],
] as [Family, string[]][]) {
  // First list wins, so a name in two lists keeps the family it was given
  // first rather than silently depending on declaration order later.
  for (const name of names) if (!BY_NAME.has(name)) BY_NAME.set(name, family);
}

/** Environments whose contents are mathematics, so `\begin{align}` reads as
 *  an equation rather than as any other environment. */
const MATH_ENVIRONMENTS = new Set([
  "equation", "align", "alignat", "gather", "multline", "split", "cases",
  "eqnarray", "displaymath", "math", "aligned", "gathered", "alignedat",
  "IEEEeqnarray", "dmath", "array", "smallmatrix", "matrix", "pmatrix",
  "bmatrix", "vmatrix", "Vmatrix", "Bmatrix",
]);

/** The family of a command, by name and without its backslash, or null when
 *  it is not one of the ones worth colouring. */
export function familyOf(command: string): Family | null {
  // `\section*` is `\section`; the star is not part of the name.
  const name = command.endsWith("*") ? command.slice(0, -1) : command;
  return BY_NAME.get(name) ?? null;
}

/** The family of an environment named in `\begin{...}` or `\end{...}`. */
export function familyOfEnvironment(name: string): Family {
  const bare = name.endsWith("*") ? name.slice(0, -1) : name;
  return MATH_ENVIRONMENTS.has(bare) ? "math" : "env";
}

export function isMathEnvironment(name: string): boolean {
  const bare = name.endsWith("*") ? name.slice(0, -1) : name;
  return MATH_ENVIRONMENTS.has(bare);
}

/** Structural landmarks that receive bold emphasis when emphasis is enabled.
 *  Regular inline commands stay at normal prose weight and rely on colour so
 *  dense LaTeX passages remain crisp rather than heavy. */
export const STRUCTURAL_BOLD = new Set([
  "part", "chapter", "section", "subsection", "subsubsection",
  "paragraph", "subparagraph", "title", "begin", "end", "documentclass",
]);

/** Commands whose first braced argument is a heading, and so is worth
 *  colouring along with the command: it is the line you scan for when you
 *  are looking for where you are. */
export const TITLED = new Set([
  "part", "chapter", "section", "subsection", "subsubsection",
  "paragraph", "subparagraph", "title",
]);

/** Commands whose first braced argument carries a semantic identifier
 *  (citations, labels, package names, inputs, graphics paths) coloured with
 *  the command's family. */
export const ARG_COLORED = new Set([
  ...TITLED,
  "cite", "citep", "citet", "citealp", "citealt", "citeauthor", "citeyear",
  "citenum", "textcite", "parencite", "autocite", "footcite", "supercite",
  "ref", "eqref", "autoref", "cref", "Cref", "vref", "pageref", "nameref",
  "label", "bibliography", "bibliographystyle", "printbibliography",
  "addbibresource", "url", "href", "doi",
  "documentclass", "usepackage", "RequirePackage", "input", "include",
  "includeonly", "graphicspath", "usetikzlibrary",
  "includegraphics",
]);

/** Where a comment starts on this line, or -1.  A `%` escaped with a
 *  backslash is a literal percent sign and does not start one, and a
 *  doubled backslash is a line break rather than an escape. */
export function commentStart(line: string): number {
  // Most lines hold no `%`, and a `%` with no backslash before it on the
  // line cannot be escaped; the walk below is for the rest. Spelling asks
  // this of every line of the file after a structural keystroke.
  const first = line.indexOf("%");
  if (first < 0) return -1;
  if (line.lastIndexOf("\\", first) < 0) return first;
  for (let i = 0; i < line.length; i += 1) {
    if (line[i] === "\\") { i += 1; continue; }
    if (line[i] === "%") return i;
  }
  return -1;
}

/** The balanced `[...]` optional argument beginning right at or after `from`,
 *  or null when none immediately follows the command. */
export function optionalBracketAfter(
  text: string,
  from: number,
): { open: number; close: number } | null {
  let i = from;
  while (i < text.length && (text[i] === " " || text[i] === "\t")) i += 1;
  if (text[i] !== "[") return null;
  let depth = 0;
  for (let j = i; j < text.length; j += 1) {
    if (text[j] === "\\") { j += 1; continue; }
    if (text[j] === "[") depth += 1;
    else if (text[j] === "]") {
      depth -= 1;
      if (depth === 0) return { open: i, close: j };
    }
  }
  return null;
}

/** The balanced `{...}` beginning at or after `from`, skipping an optional
 *  `[...]` in between, or null when the line does not hold one. */
export function braceAfter(
  text: string,
  from: number,
): { open: number; close: number } | null {
  let i = from;
  while (i < text.length && (text[i] === " " || text[i] === "\t")) i += 1;
  if (text[i] === "[") {
    const opt = optionalBracketAfter(text, i);
    if (!opt) return null;
    i = opt.close + 1;
    while (i < text.length && (text[i] === " " || text[i] === "\t")) i += 1;
  }
  if (text[i] !== "{") return null;
  let depth = 0;
  for (let j = i; j < text.length; j += 1) {
    if (text[j] === "\\") { j += 1; continue; }
    if (text[j] === "{") depth += 1;
    else if (text[j] === "}") {
      depth -= 1;
      if (depth === 0) return { open: i, close: j };
    }
  }
  return null;
}

/** The `$...$`, `$$...$$` and `\[...\]` spans on one line.
 *
 *  Inline mathematics carries no control sequence at all -- `$S_1$` is three
 *  ordinary characters between two delimiters -- so it is the one part of an
 *  equation that colouring commands by name would miss entirely, and it is
 *  the form most of the mathematics in a paragraph takes.
 *
 *  A `$` opening a span that does not close on the same line is dropped
 *  rather than guessed at: a display that runs over several lines would
 *  otherwise colour everything after it, and being wrong about where the
 *  mathematics ends is worse than leaving it plain.
 */
export function inlineMath(text: string): { from: number; to: number }[] {
  const spans: { from: number; to: number }[] = [];
  let open = -1;
  // Which delimiter opened the span: only its own kind can close it, so a
  // lone `$` inside a display does not end it and a `\]` does not end a `$`.
  let kind: "$" | "$$" | "[" | null = null;
  for (let i = 0; i < text.length; i += 1) {
    if (text[i] === "\\") {
      const next = text[i + 1];
      if (next === "[" && open < 0) {
        open = i;
        kind = "[";
        i += 1;
        continue;
      }
      if (next === "]" && kind === "[") {
        spans.push({ from: open, to: i + 2 });
        open = -1;
        kind = null;
        i += 1;
        continue;
      }
      i += 1; // an escaped character, whatever it is
      continue;
    }
    if (text[i] !== "$") continue;
    const double = text[i + 1] === "$";
    if (open < 0) {
      open = i;
      kind = double ? "$$" : "$";
      if (double) i += 1;
    } else if (kind === "[") {
      continue;
    } else if (kind === "$$") {
      if (!double) continue;
      spans.push({ from: open, to: i + 2 });
      open = -1;
      kind = null;
      i += 1;
    } else {
      // Closing a single-`$` span only consumes ONE `$`, so adjacent spans
      // such as `$a$$b$` close `$a$` at index `i` and let index `i + 1` open `$b$`.
      spans.push({ from: open, to: i + 1 });
      open = -1;
      kind = null;
    }
  }
  return spans;
}

export type DisplayMathSpan = {
  /** 1-based line number. */
  line: number;
  /** 0-based column start (inclusive). */
  from: number;
  /** 0-based column end (exclusive). */
  to: number;
};

const MAX_DISPLAY_MATH_LOOKAHEAD = 100;
const SECTION_BOUNDARY_RE = /\\(?:part|chapter|section|subsection|end\{document\})\b/;
const BEGIN_RE = /\\begin\s*\{([^{}\s]+)\}/g;

function stripComment(line: string): string {
  const cut = commentStart(line);
  return cut < 0 ? line : line.slice(0, cut);
}

function hasClosingToken(
  codeLines: readonly string[],
  startIdx: number,
  matcher: (code: string) => number,
): number {
  const limit = Math.min(codeLines.length, startIdx + MAX_DISPLAY_MATH_LOOKAHEAD);
  for (let i = startIdx; i < limit; i += 1) {
    const pos = matcher(codeLines[i]);
    if (pos >= 0) return i;
    if (i > startIdx && SECTION_BOUNDARY_RE.test(codeLines[i])) return -1;
  }
  return -1;
}

function unescapedIndexOf(text: string, needle: string, from = 0): number {
  for (let i = from; i <= text.length - needle.length; i += 1) {
    if (text[i] === "\\") {
      if (needle.startsWith("\\") && text.startsWith(needle, i)) return i;
      i += 1;
      continue;
    }
    if (text.startsWith(needle, i)) return i;
  }
  return -1;
}

/** Find display-math spans across multiple lines (`\begin{align}...\end{align}`,
 *  multi-line `\[...\]`, and multi-line `$$...$$`).
 *
 *  Comments on lines inside a display-math block are excluded so `% ...` notes
 *  retain their comment colour. Unclosed delimiters are ignored so typing an
 *  opening `\[` never colours the rest of the file.
 */
export function scanDisplayMathSpans(lines: readonly string[]): DisplayMathSpan[] {
  const codeLines = lines.map(stripComment);
  const spans: DisplayMathSpan[] = [];
  let i = 0;

  while (i < codeLines.length) {
    const code = codeLines[i];

    // 1. Check for math environments `\begin{equation}`, `\begin{align*}`, etc.
    let handledEnv = false;
    for (const match of code.matchAll(BEGIN_RE)) {
      const envName = match[1];
      if (!isMathEnvironment(envName)) continue;
      const openEnd = (match.index ?? 0) + match[0].length;
      const endNeedle = `\\end{${envName}}`;

      // Single-line math environment: `\begin{equation} E=mc^2 \end{equation}`
      const sameLineEnd = code.indexOf(endNeedle, openEnd);
      if (sameLineEnd >= 0) {
        if (sameLineEnd > openEnd) {
          spans.push({ line: i + 1, from: openEnd, to: sameLineEnd });
        }
        continue;
      }

      // Multi-line math environment: require a matching `\end{envName}` ahead.
      const closeIdx = hasClosingToken(codeLines, i + 1, (c) => c.indexOf(endNeedle));
      if (closeIdx < 0) continue;

      if (openEnd < code.length) {
        spans.push({ line: i + 1, from: openEnd, to: code.length });
      }
      for (let k = i + 1; k < closeIdx; k += 1) {
        if (codeLines[k].length > 0) {
          spans.push({ line: k + 1, from: 0, to: codeLines[k].length });
        }
      }
      const closePos = codeLines[closeIdx].indexOf(endNeedle);
      if (closePos > 0) {
        spans.push({ line: closeIdx + 1, from: 0, to: closePos });
      }
      i = closeIdx;
      handledEnv = true;
      break;
    }
    if (handledEnv) {
      i += 1;
      continue;
    }

    // 2. Multi-line `\[ ... \]`
    const openBracket = unescapedIndexOf(code, "\\[");
    if (openBracket >= 0 && unescapedIndexOf(code, "\\]", openBracket + 2) < 0) {
      const closeIdx = hasClosingToken(codeLines, i + 1, (c) => unescapedIndexOf(c, "\\]"));
      if (closeIdx >= 0) {
        spans.push({ line: i + 1, from: openBracket, to: code.length });
        for (let k = i + 1; k < closeIdx; k += 1) {
          if (codeLines[k].length > 0) {
            spans.push({ line: k + 1, from: 0, to: codeLines[k].length });
          }
        }
        const closePos = unescapedIndexOf(codeLines[closeIdx], "\\]");
        spans.push({ line: closeIdx + 1, from: 0, to: closePos + 2 });
        i = closeIdx + 1;
        continue;
      }
    }

    // 3. Multi-line `$$ ... $$`
    const openDollar = unescapedIndexOf(code, "$$");
    if (openDollar >= 0 && unescapedIndexOf(code, "$$", openDollar + 2) < 0) {
      const closeIdx = hasClosingToken(codeLines, i + 1, (c) => unescapedIndexOf(c, "$$"));
      if (closeIdx >= 0) {
        spans.push({ line: i + 1, from: openDollar, to: code.length });
        for (let k = i + 1; k < closeIdx; k += 1) {
          if (codeLines[k].length > 0) {
            spans.push({ line: k + 1, from: 0, to: codeLines[k].length });
          }
        }
        const closePos = unescapedIndexOf(codeLines[closeIdx], "$$");
        spans.push({ line: closeIdx + 1, from: 0, to: closePos + 2 });
        i = closeIdx + 1;
        continue;
      }
    }

    i += 1;
  }

  return spans;
}
