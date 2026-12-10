/** Source coordinates exchanged by the paired readers. Lines are 1-based;
 * a live editor/PDF column is a 0-based UTF-16 offset, as in CodeMirror. */
export type LineContext = { start: number; lines: string[] };
export type HtmlSourceHint = { context: LineContext; column: number; endLine: number };
export type WordHint = {
  word: string;
  before?: string;
  after?: string;
  plain?: boolean;
  html?: HtmlSourceHint;
};
export type PreviewIntent = {
  document: string; path: string; line: number; column: number;
  text?: string; word?: string; scalar?: number; context?: LineContext;
  pdf?: { line: number; column: number; text: string };
  gentle?: boolean; afterBuild?: boolean; since?: number; pdfBuild?: number; htmlOnly?: boolean;
};
export type SourceJump = { document: string; path: string; line: number; hint?: WordHint };
export type HtmlSourceMap = { version: 1; document: string; build: string;
  sources: Record<string, { path: string; sha256: string; lines: string[] }> };

const encoder = new TextEncoder();
export function lineFingerprint(text: string): string {
  let hash = 0xcbf29ce484222325n;
  for (const byte of encoder.encode(text)) hash = BigInt.asUintN(64, (hash ^ BigInt(byte)) * 0x100000001b3n);
  return hash.toString(16).padStart(16, "0");
}
const EMPTY = "cbf29ce484222325";

/** A small neighbourhood disambiguates equal lines without putting source files on the channel. */
export function lineContext(lines: readonly string[], line: number, hash = false): LineContext {
  const start = Math.max(1, line - 2);
  const slice = lines.slice(start - 1, line + 2);
  return { start, lines: hash ? slice.map(lineFingerprint) : slice };
}

/** Prefer an exact line with its neighbours. A changed line can be located
 * between unchanged neighbours; equally plausible distant matches stay unresolved. */
export function matchingLine(lines: readonly string[], line: number, context?: LineContext): number | null {
  if (!context?.lines.length) return line > 0 && line <= lines.length ? line : null;
  const at = line - context.start;
  if (at < 0 || at >= context.lines.length) return null;
  if (context.lines.every((value, i) => lines[context.start - 1 + i] === value)) return line;
  const current = context.lines[at];
  let best = 0, result: number | null = null;
  for (let i = 0; i < lines.length; i++) {
    const exact = current !== EMPTY && lines[i] === current;
    let neighbours = 0;
    for (let j = 0; j < context.lines.length; j++) {
      if (j !== at && context.lines[j] !== EMPTY && lines[i + j - at] === context.lines[j]) neighbours++;
    }
    if (!exact && !neighbours) continue;
    const score = (exact ? 6 : 0) + neighbours;
    if (score > best) { best = score; result = i + 1; }
    else if (score === best) { result = result === line || i + 1 === line ? line : null; }
  }
  return result;
}

export function sourceWindow(text: string, column: number, limit: number) {
  const at = Math.min(Math.max(column, 0), text.length);
  const start = Math.max(0, Math.min(text.length - limit, at - Math.floor(limit / 2)));
  return { text: text.slice(start, start + limit), column: at - start };
}
export function scalarColumn(text: string, utf16: number): number {
  return Array.from(text.slice(0, utf16)).length + 1;
}
export function utf16Column(text: string, scalar: number): number {
  return Array.from(text).slice(0, Math.max(0, scalar - 1)).join("").length;
}

let segmenter: Intl.Segmenter | undefined;
/** Use native word boundaries for CJK as well as Latin text. Segment only the
 * immediate neighbourhood: a TeX source line can be an entire chapter. */
export function wordAt(text: string, column: number) {
  const window = sourceWindow(text, column, 384);
  const start = Math.max(0, Math.min(column, text.length) - window.column);
  if (typeof Intl.Segmenter === "function") {
    segmenter ??= new Intl.Segmenter(undefined, { granularity: "word" });
    const segments = segmenter.segment(window.text);
    const hit = segments.containing(window.column);
    const word = hit?.isWordLike ? hit : segments.containing(window.column - 1);
    if (word?.isWordLike) return { word: word.segment.slice(0, 128), index: start + word.index };
    return null;
  }
  for (const match of window.text.matchAll(/[\p{L}\p{N}]+/gu)) {
    if (match.index <= window.column && window.column <= match.index + match[0].length) {
      return { word: match[0].slice(0, 128), index: start + match.index };
    }
  }
  return null;
}

export function makePreviewIntent(document: string, path: string, line: number, column: number, live?: string | null): PreviewIntent {
  const intent: PreviewIntent = { document, path, line, column };
  if (live == null) return intent;
  const lines = live.split(/\r\n?|\n/);
  const text = lines[line - 1] ?? "";
  intent.context = lineContext(lines, line, true);
  const bounded = sourceWindow(text, column, 256);
  intent.text = bounded.text;
  // The target source column belongs to LaTeXML's 1-based Unicode scalar grid.
  // Keep the original UTF-16 column on the wire and account for astral text in the prefix.
  intent.scalar = scalarColumn(text, column);
  const hit = wordAt(text, column);
  if (hit) intent.word = hit.word;
  return intent;
}

/** The build's line range in the current buffer, shared by navigation and editing. */
export function htmlSourceLines(lines: readonly string[], line: number, hint: HtmlSourceHint, fingerprints = () => lines.map(lineFingerprint)) {
  const context = hint.context;
  const unchanged = context.lines.length > 0 &&
    context.lines.every((sum, i) => {
      const text = lines[context.start - 1 + i];
      return text !== undefined && sum === lineFingerprint(text);
    });
  const mapped = unchanged ? line : matchingLine(fingerprints(), line, context);
  if (mapped === null || mapped < 1 || mapped > lines.length) return null;
  const end = Math.min(lines.length, mapped + Math.max(0, hint.endLine - line));
  const original = context.lines[line - context.start];
  const exact = lineFingerprint(lines[mapped - 1]) === original && original !== EMPTY;
  return { line: mapped, end, exact };
}

/** Convert an HTML build's source location into the current TeX buffer. Use
 * a unique local occurrence or corroborating text for repeated words. */
export function htmlLanding(live: string, line: number, hint: WordHint) {
  if (!hint.html) return null;
  const lines = live.split(/\r\n?|\n/);
  const place = htmlSourceLines(lines, line, hint.html);
  if (!place) return null;
  const { line: mapped, end, exact } = place;
  const fallback = { line: mapped, end, range: null as { line: number; from: number; to: number } | null };
  if (!hint.word) return exact ? fallback : null;
  const word = hint.word, matches: { line: number; from: number; to: number; score: number }[] = [];
  // Paragraph locations can name the line at either end of wrapped prose.
  const left = Math.max(1, mapped - 4), right = Math.min(lines.length, Math.max(end, mapped + 4));
  for (let n = left; n <= Math.min(right, left + 64); n++) {
    const text = lines[n - 1];
    let offset = text.indexOf(word);
    while (offset >= 0) {
      const before = text.slice(0, offset), after = text.slice(offset + word.length);
      let score = 0;
      for (let k = 1; k <= 32 && k <= (hint.before?.length ?? 0) && before.at(-k) === hint.before!.at(-k); k++) score++;
      for (let k = 0; k < 32 && k < (hint.after?.length ?? 0) && after[k] === hint.after![k]; k++) score++;
      if (n === mapped && offset === utf16Column(text, hint.html.column)) score += 2;
      matches.push({ line: n, from: offset, to: offset + word.length, score });
      offset = text.indexOf(word, offset + word.length);
    }
  }
  matches.sort((a, b) => b.score - a.score);
  const best = matches[0];
  if (best && (!matches[1] || best.score > matches[1].score) &&
      (exact || best.score >= 4 || (best.line >= mapped && best.line <= end))) {
    fallback.range = best;
  }
  // The neighbours can identify where a deleted paragraph used to be.
  // Without its text or the clicked word that is no longer a destination.
  return exact || fallback.range ? fallback : null;
}
