import type { QuickInputRule } from "./quick-input";
import type { ChangeDesc, Text } from "@codemirror/state";
import { htmlSourceLines, lineFingerprint, sourceWindow, type SourceJump } from "./preview-navigation";
import { foldText, locateWord, project } from "./panes/locate-word";
import { cleanCopy } from "./panes/pdf-select";

export type QuickInputTextAnchor = { word: string; offset: number; before: string; after: string };
export type QuickInputSourceAnchor = { jump: SourceJump; text: QuickInputTextAnchor | null };
export type QuickInputPreviewTarget = {
  document: string;
  version?: string;
  start: QuickInputSourceAnchor;
  end?: QuickInputSourceAnchor;
  selection?: string;
};

export function quickInputPreviewKey(target: QuickInputPreviewTarget) {
  return target.version ? JSON.stringify([target.document, target.version]) : undefined;
}
export type PreviewQuickInput = {
  rules: readonly QuickInputRule[];
  insert(rule: QuickInputRule, target: QuickInputPreviewTarget, isCurrent: () => boolean): void;
};

/** Keep the boundary in UTF-16 units, including punctuation within the
 *  token. Finding a word for navigation alone loses that boundary. */
export function quickInputTextAnchor(
  text: string, offset: number, affinity: "left" | "right" = "right",
): QuickInputTextAnchor | null {
  const nearby = sourceWindow(text, offset, 256);
  const left = nearby.text.slice(0, nearby.column), right = nearby.text.slice(nearby.column);
  let before = /\S+$/u.exec(left)?.[0] ?? "", after = /^\S+/u.exec(right)?.[0] ?? "";
  if (!before && !after) {
    if (affinity === "left") before = /\S+[ \t]+$/u.exec(left)?.[0] ?? "";
    else after = /^[ \t]+\S+/u.exec(right)?.[0] ?? "";
  }
  const word = before + after;
  if (!foldText(word)) return null;
  return { word, offset: before.length, before: left.slice(0, left.length - before.length), after: right.slice(after.length) };
}

const LETTER = /[\p{L}\p{N}\p{M}]/u;
function samePart(left: string, right: string, fromEnd = false) {
  const length = Math.min(left.length, right.length, 60);
  let count = 0;
  while (count < length && (fromEnd ? left.at(-1 - count) === right.at(-1 - count) : left[count] === right[count])) count++;
  return count;
}

/** Resolve against the live buffer. Require visible, literal source for a
 *  character offset, and use context to disambiguate repeated words. A
 *  verified HTML source line alone suffices for paragraph placement. */
export function quickInputRange(
  live: string,
  target: QuickInputPreviewTarget,
  exact: boolean,
  pdfLine: (jump: SourceJump) => number,
): { from: number; to: number } | null {
  const { start, end, document } = target;
  if (start.jump.document !== document || (end && (end.jump.document !== document || end.jump.path !== start.jump.path))) return null;
  const lines = live.split("\n");
  const starts: number[] = [];
  let position = 0;
  for (const line of lines) { starts.push(position); position += line.length + 1; }
  const projections = new Map<number, ReturnType<typeof project>>();
  const projected = (line: number) => {
    let value = projections.get(line);
    if (!value) { value = project(lines[line] ?? ""); projections.set(line, value); }
    return value;
  };
  let hashes: string[] | undefined;

  const locate = ({ jump, text }: QuickInputSourceAnchor) => {
    const html = jump.hint?.html;
    let near = jump.line, spanEnd = near;
    let verifiedLine = false;
    if (html) {
      const place = htmlSourceLines(lines, jump.line, html, () => hashes ??= lines.map(lineFingerprint));
      if (!place) return null;
      near = place.line;
      spanEnd = Math.min(place.end, near + 64);
      verifiedLine = place.exact && Boolean(lines[near - 1].trim());
    } else {
      near = spanEnd = pdfLine(jump);
    }
    if (near < 1 || near > lines.length) return null;
    if (!text) return !exact && !end && verifiedLine ? starts[near - 1] : null;

    const needle = foldText(text.word);
    if (!needle || text.offset < 0 || text.offset > text.word.length) return null;
    const before = foldText(cleanCopy(text.before)), after = foldText(cleanCopy(text.after));
    const scan = (from: number, to: number) => {
      const candidates: { position: number; score: number; line: number }[] = [];
      for (let n = from; n <= to; n++) {
        const line = lines[n - 1];
        for (let i = line.indexOf(text.word); i >= 0; i = line.indexOf(text.word, i + 1)) {
          const stop = i + text.word.length;
          if (LETTER.test(text.word[0]) && LETTER.test(line[i - 1] ?? "") && !LETTER.test(text.before.at(-1) ?? "")) continue;
          if (LETTER.test(text.word.at(-1) ?? "") && LETTER.test(line[stop] ?? "") && !LETTER.test(text.after[0] ?? "")) continue;
          const view = projected(n - 1);
          const first = view.from.findIndex((column) => column >= i);
          if (first < 0) continue;
          let last = first;
          while (last < view.from.length && view.to[last] <= stop) last++;
          if (view.text.slice(first, last) !== needle) continue;

          const left = projected(n - 2).text.slice(-60) + view.text.slice(Math.max(0, first - 60), first);
          const right = view.text.slice(last, last + 60) + projected(n).text.slice(0, 60);
          const score = samePart(before, left, true) + samePart(after, right);
          candidates.push({ position: starts[n - 1] + i + text.offset, score, line: n });
        }
      }
      return candidates;
    };
    const first = Math.max(1, near - 4), last = Math.min(lines.length, Math.max(spanEnd, near + 4));
    let candidates = scan(first, last);
    let suggestion: ReturnType<typeof locateWord> = null;
    if (!candidates.length && !html && (first > 1 || last < lines.length)) {
      // The PDF jump can recover a paragraph that moved well past the old
      // SyncTeX line. Require an independent literal match with unique context
      // before writing at the suggested location.
      const suggested = locateWord((line) => lines[line - 1], lines.length, near, text);
      if (suggested && suggested.to > suggested.from && (suggested.line < first || suggested.line > last)) {
        suggestion = suggested;
        candidates = scan(1, lines.length);
      }
    }
    candidates.sort((a, b) => b.score - a.score);
    const [best, other] = candidates;
    if (best) {
      const within = best.line >= near && best.line <= spanEnd;
      const corroborated = best.score >= 3 && (!other || best.score > other.score);
      const wordColumn = best.position - starts[best.line - 1] - text.offset;
      const agreesWithJump = !suggestion || (suggestion.line === best.line && suggestion.from >= wordColumn &&
        suggestion.to <= wordColumn + text.word.length);
      if (agreesWithJump && (corroborated || (!other && within && (!html || verifiedLine)))) return best.position;
    }
    return !exact && !end && verifiedLine && spanEnd === near ? starts[near - 1] : null;
  };

  const from = locate(start), to = end ? locate(end) : from;
  if (from === null || to === null || to < from || (end && to === from)) return null;
  if (end) {
    if (!target.selection?.trim()) return null;
    const selected = cleanCopy(target.selection);
    const source = live.slice(from, to);
    const compact = (text: string) => text.normalize("NFC").replace(/\s/gu, "");
    if (compact(selected) !== compact(source)) {
      const visible = foldText(selected);
      if (!visible || source.split("\n").map((line) => project(line).text).join("") !== visible) return null;
    }
  }
  return { from, to };
}

/** Carry a verified range into the current buffer. Skip insertions on its
 * edges and decline when an edit removed any of the text it relied on. */
export function remapQuickInputRange(
  doc: Text, changes: ChangeDesc, target: QuickInputPreviewTarget, range: { from: number; to: number },
): { from: number; to: number } | null {
  const { from, to } = range;
  const anchorSpan = (anchor: QuickInputSourceAnchor, at: number) => {
    const text = anchor.text;
    if (text) {
      const start = at - text.offset, end = start + text.word.length;
      if (start >= 0 && end <= doc.length && doc.sliceString(start, end) === text.word) return { from: start, to: end };
    }
    return doc.lineAt(at);
  };
  const first = anchorSpan(target.start, from);
  const last = target.end ? anchorSpan(target.end, to) : first;
  const low = Math.min(from, first.from), high = Math.max(to, last.to);
  let removed = false;
  changes.iterChangedRanges((start, end) => {
    if (end > start && end > low && start < high) removed = true;
  });
  if (removed) return null;
  const movedFrom = changes.mapPos(from, 1);
  const movedTo = from === to ? movedFrom : changes.mapPos(to, -1);
  return movedFrom <= movedTo ? { from: movedFrom, to: movedTo } : null;
}
