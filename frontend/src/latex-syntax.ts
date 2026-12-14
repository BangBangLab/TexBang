/** Canonical LaTeX lexical constants and line-scanning helpers shared by
 *  editor syntax coloring, folding, outline parsing, environment matching,
 *  spell scanning, and math hover.
 *
 *  Kept dependency-free so every editor and drawer module can import it
 *  without introducing circular dependencies.
 */

/** Nesting depth of standard LaTeX sectioning commands. */
export const SECTION_LEVELS: Readonly<Record<string, number>> = {
  part: 0,
  chapter: 1,
  section: 2,
  subsection: 3,
  subsubsection: 4,
  paragraph: 5,
  subparagraph: 6,
};

/** Environments whose body is raw text or omitted from LaTeX parsing. */
export const VERBATIM_ENVIRONMENTS: ReadonlySet<string> = new Set([
  "verbatim",
  "verbatim*",
  "lstlisting",
  "minted",
  "comment",
  "Verbatim",
  "BVerbatim",
]);

/** Base (unstarred) LaTeX mathematics environment names. */
export const MATH_ENVIRONMENTS: ReadonlySet<string> = new Set([
  "equation",
  "align",
  "alignat",
  "flalign",
  "gather",
  "multline",
  "split",
  "cases",
  "eqnarray",
  "displaymath",
  "math",
  "aligned",
  "gathered",
  "alignedat",
  "IEEEeqnarray",
  "dmath",
  "array",
  "smallmatrix",
  "matrix",
  "pmatrix",
  "bmatrix",
  "vmatrix",
  "Vmatrix",
  "Bmatrix",
]);

/** Display-math environments eligible for KaTeX hover rendering. */
export const DISPLAY_MATH_HOVER_ENVIRONMENTS: readonly string[] = [
  "equation", "equation*",
  "align", "align*",
  "alignat", "alignat*",
  "flalign", "flalign*",
  "gather", "gather*",
  "multline", "multline*",
  "eqnarray", "eqnarray*",
  "displaymath",
  "dmath", "dmath*",
  "IEEEeqnarray", "IEEEeqnarray*",
  "split", "cases", "aligned", "gathered", "alignedat",
];

/** Return true when `name` (with optional trailing `*`) is a LaTeX math environment. */
export function isMathEnvironment(name: string): boolean {
  const bare = name.endsWith("*") ? name.slice(0, -1) : name;
  return MATH_ENVIRONMENTS.has(bare);
}

/** True when index `pos` is preceded by an odd run of backslashes (e.g. `\%` or `\$`). */
export function isEscaped(text: string, pos: number): boolean {
  let slashes = 0;
  while (pos - slashes > 0 && text[pos - slashes - 1] === "\\") slashes += 1;
  return slashes % 2 === 1;
}

/** Index of the first unescaped `%` comment opener on `line`, or -1 if none. */
export function commentStart(line: string): number {
  const first = line.indexOf("%");
  if (first < 0) return -1;
  if (line.lastIndexOf("\\", first) < 0) return first;
  for (let i = 0; i < line.length; i += 1) {
    if (line[i] === "\\") {
      i += 1;
      continue;
    }
    if (line[i] === "%") return i;
  }
  return -1;
}

/** Return `line` with any unescaped `%` comment removed, keeping `\%` intact. */
export function stripComment(line: string): string {
  const cut = commentStart(line);
  return cut < 0 ? line : line.slice(0, cut);
}
