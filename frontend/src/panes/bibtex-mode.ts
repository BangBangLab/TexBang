/** Lightweight BibTeX stream mode for CodeMirror.
 *
 *  Separates `@entryType`, citation keys, field names (`author`, `title`,
 *  `year`), numbers, strings, braces, and `%` comments so `.bib` files read
 *  with the same structural clarity as `.tex` sources.
 *
 *  Field values inside `{...}` (`braceDepth >= 2`) take precedence over `%`,
 *  `"`, `(`, and `)` so titles/venues containing parentheses, percentages, or
 *  quotes never desynchronize highlighting for the rest of the file.
 */

import type { StreamParser } from "@codemirror/language";

type BibState = {
  /** True right after `@type{` or `@type(` until the citation key ends. */
  expectKey: boolean;
  /** Depth of nested `{...}`: 0 = outside entry, 1 = entry body, >=2 = inside `{...}` field value. */
  braceDepth: number;
  /** Closing delimiter of the active top-level entry (`}` or `)`), or null outside entries. */
  entryClose: "}" | ")" | null;
  /** True when inside a `"..."` quoted field value at entry depth 1. */
  inQuote: boolean;
  /** Nested `{...}` depth inside a `"..."` quoted field value. */
  quoteBraceDepth: number;
};

export const bibtexMode: StreamParser<BibState> = {
  name: "bibtex",
  startState(): BibState {
    return {
      expectKey: false,
      braceDepth: 0,
      entryClose: null,
      inQuote: false,
      quoteBraceDepth: 0,
    };
  },
  copyState(state: BibState): BibState {
    return { ...state };
  },
  token(stream, state): string | null {
    // 1. Inside a `"..."` quoted field value (respects `\"` and nested `{...}`).
    if (state.inQuote) {
      const ch = stream.peek();
      if (ch === "\\") {
        if (stream.match(/^\\(?:[A-Za-z@]+\*?|.)/)) return "atom";
      }
      while (!stream.eol()) {
        const next = stream.next();
        if (next === "\\") {
          stream.next();
        } else if (next === "{") {
          state.quoteBraceDepth += 1;
        } else if (next === "}") {
          state.quoteBraceDepth = Math.max(0, state.quoteBraceDepth - 1);
        } else if (next === '"' && state.quoteBraceDepth === 0) {
          state.inQuote = false;
          break;
        }
      }
      return "string";
    }

    // 2. Inside a `{...}` field value (`braceDepth >= 2`): ONLY braces and LaTeX
    //    commands have syntactic meaning; `(`, `)`, `%`, and `"` are ordinary text.
    if (state.braceDepth >= 2) {
      const ch = stream.peek();
      if (ch === "{") {
        stream.next();
        state.braceDepth += 1;
        return "bracket";
      }
      if (ch === "}") {
        stream.next();
        state.braceDepth -= 1;
        return "bracket";
      }
      if (ch === "\\") {
        if (stream.match(/^\\(?:[A-Za-z@]+\*?|.)/)) return "atom";
      }
      stream.match(/^[^\\{}]+/) || stream.next();
      return "string";
    }

    if (stream.eatSpace()) return null;

    const ch = stream.peek();
    if (ch === "%") {
      stream.skipToEnd();
      return "comment";
    }

    // 3. Top-level outside any entry (`braceDepth === 0`).
    if (state.braceDepth === 0) {
      if (ch === "@" && stream.match(/^@[A-Za-z]+/)) {
        state.expectKey = true;
        return "keyword";
      }
      if (ch === "{" || ch === "(") {
        stream.next();
        state.braceDepth = 1;
        state.entryClose = ch === "(" ? ")" : "}";
        return "bracket";
      }
      stream.next();
      return null;
    }

    // 4. Entry body (`braceDepth === 1`).
    if (ch === state.entryClose) {
      stream.next();
      state.braceDepth = 0;
      state.entryClose = null;
      state.expectKey = false;
      return "bracket";
    }

    if (ch === "{") {
      stream.next();
      state.braceDepth = 2;
      return "bracket";
    }

    if (ch === "}") {
      stream.next();
      state.braceDepth = 0;
      state.entryClose = null;
      state.expectKey = false;
      return "bracket";
    }

    if (state.expectKey) {
      if (stream.match(/^[^,\s{}()]+/)) {
        state.expectKey = false;
        return "def";
      }
      state.expectKey = false;
    }

    if (ch === '"') {
      stream.next();
      state.inQuote = true;
      state.quoteBraceDepth = 0;
      return "string";
    }

    if (ch === "=" || ch === "#" || ch === ",") {
      stream.next();
      return ch === "," ? "punctuation" : "operator";
    }

    // Field name followed by optional spaces and `=`.
    if (stream.match(/^[A-Za-z][A-Za-z0-9_-]*(?=\s*=)/)) {
      return "propertyName";
    }

    // Bare numeric values such as `year = 2025` or macro atoms like `month = jan`.
    if (stream.match(/^\d+\b/)) return "number";
    if (stream.match(/^[A-Za-z_][A-Za-z0-9_-]*/)) return "atom";

    stream.next();
    return null;
  },
};
