/** Lightweight BibTeX stream mode for CodeMirror.
 *
 *  Separates `@entryType`, citation keys, field names (`author`, `title`,
 *  `year`), numbers, strings, braces, and `%` comments so `.bib` files read
 *  with the same structural clarity as `.tex` sources.
 */

import type { StreamParser } from "@codemirror/language";

type BibState = {
  /** True right after `@type{` until the citation key's trailing comma. */
  expectKey: boolean;
  /** Depth of nested `{...}` inside a field value (0 = top-level entry body). */
  braceDepth: number;
  /** True when inside a quoted field value `"..."`. */
  inQuote: boolean;
};

export const bibtexMode: StreamParser<BibState> = {
  name: "bibtex",
  startState(): BibState {
    return { expectKey: false, braceDepth: 0, inQuote: false };
  },
  copyState(state: BibState): BibState {
    return { ...state };
  },
  token(stream, state): string | null {
    if (state.inQuote) {
      while (!stream.eol()) {
        const ch = stream.next();
        if (ch === "\\") {
          stream.next();
        } else if (ch === '"') {
          state.inQuote = false;
          break;
        }
      }
      return "string";
    }

    if (stream.eatSpace()) return null;

    const ch = stream.peek();
    if (ch === "%") {
      stream.skipToEnd();
      return "comment";
    }

    // Entry header: `@article`, `@inproceedings`, `@book`, etc.
    if (ch === "@" && state.braceDepth === 0) {
      if (stream.match(/^@[A-Za-z]+/)) {
        state.expectKey = true;
        return "keyword";
      }
    }

    if (ch === "{" || ch === "(") {
      stream.next();
      state.braceDepth += 1;
      return "bracket";
    }
    if (ch === "}" || ch === ")") {
      stream.next();
      state.braceDepth = Math.max(0, state.braceDepth - 1);
      if (state.braceDepth === 0) state.expectKey = false;
      return "bracket";
    }

    if (state.expectKey && state.braceDepth === 1) {
      if (stream.match(/^[^,\s{}()]+/)) {
        state.expectKey = false;
        return "def";
      }
      state.expectKey = false;
    }

    if (ch === '"') {
      stream.next();
      state.inQuote = true;
      return "string";
    }

    if (ch === "=" || ch === "#" || ch === ",") {
      stream.next();
      return ch === "," ? "punctuation" : "operator";
    }

    // Field name at entry depth 1 followed by optional spaces and `=`.
    if (state.braceDepth === 1 && stream.match(/^[A-Za-z][A-Za-z0-9_-]*(?=\s*=)/)) {
      return "propertyName";
    }

    // Inside field value `{...}`: keep braces balanced and colour nested commands lightly.
    if (state.braceDepth >= 2) {
      if (ch === "\\") {
        if (stream.match(/^\\(?:[A-Za-z@]+\*?|.)/)) return "atom";
      }
      stream.match(/^[^\\{}]+/) || stream.next();
      return "string";
    }

    // Bare numeric values such as `year = 2025` or `month = jan`.
    if (stream.match(/^\d+\b/)) return "number";
    if (stream.match(/^[A-Za-z_][A-Za-z0-9_-]*/)) return "atom";

    stream.next();
    return null;
  },
};
