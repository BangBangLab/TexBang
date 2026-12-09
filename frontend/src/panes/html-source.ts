import { lineContext, matchingLine, wordAt, type HtmlSourceMap, type PreviewIntent, type SourceJump } from "../preview-navigation";
import { quickInputTextAnchor, type QuickInputTextAnchor } from "../quick-input-preview";
import { asTextCaret, caretAt, selectionCaret, type TextCaret } from "./preview-caret";

/** LaTeXML columns are 1-based Unicode scalar positions; a range ends just after its last scalar. */
type Span = { tag: string; line: number; column: number; endLine: number; endColumn: number };
type Block = Span & { element: Element };
const LOCATOR = /^(\d+):(\d+):(\d+)(?:-(\d+):(\d+):(\d+))?$/;
export function sourceSpan(value: string): Span | null {
  const match = LOCATOR.exec(value);
  if (!match || (match[4] && match[1] !== match[4])) return null;
  const [, tag, l, c, , last = l, right = c] = match;
  const line = Number(l), column = Number(c), endLine = Number(last), endColumn = Number(right);
  if (line < 1 || column < 1 || endLine < line || endColumn < 1 || (endLine === line && endColumn < column)) return null;
  return { tag, line, column, endLine, endColumn };
}

const PAPER_BLOCK = 'p,h1,h2,h3,h4,h5,h6,li,figcaption,figure,.ltx_equation,.ltx_equationgroup,math,table';
const ignore = 'head,nav,.ltx_page_navbar,.ltx_page_footer';
const HEADING = 'h1,h2,h3,h4,h5,h6';
function sourceElement(element: Element) {
  if (element.matches('html,body,article,main') || element.closest(ignore)) return null;
  // A section locator belongs to its title. Highlighting the containing
  // section would span the whole chapter, including nested sections.
  return element.matches('section') ? element.querySelector(':scope > :is(h1,h2,h3,h4,h5,h6)') : element;
}

export function indexPaper(doc: Document) {
  const tags = new Map<string, Block[]>();
  for (const element of doc.querySelectorAll('[data-sourcepos]')) {
    const target = sourceElement(element);
    if (!target) continue;
    const span = sourceSpan(element.getAttribute('data-sourcepos')!);
    if (!span) continue;
    let blocks = tags.get(span.tag);
    if (!blocks) tags.set(span.tag, blocks = []);
    blocks.push({ ...span, element: target });
  }
  return tags;
}

/** Resolve only inside the exact relative source path. Positional markup on paragraph,
 * equation and caption nodes is often coarse; use local text to break near ties. */
export function findPaperTarget(index: ReturnType<typeof indexPaper>, map: HtmlSourceMap, intent: PreviewIntent): Element | null {
  if (map.document !== intent.document) return null;
  const word = intent.word?.toLowerCase();
  const content = (intent.text ?? '').replace(/\\[a-zA-Z@]+\*?/g, ' ').normalize('NFKC').toLowerCase();
  const letters = content.replace(/[^\p{L}\p{N}]/gu, '');
  let best = Infinity, target: Element | null = null;
  for (const [tag, file] of Object.entries(map.sources)) {
    if (file.path !== intent.path) continue;
    const line = matchingLine(file.lines, intent.line, intent.context);
    if (line === null) continue;
    const fingerprint = intent.context?.lines[intent.line - intent.context.start];
    const changed = fingerprint !== undefined && file.lines[line - 1] !== fingerprint;
    const col = intent.scalar ?? intent.column + 1;
    for (const block of index.get(tag) ?? []) {
      const outside = Math.max(block.line - line, line - block.endLine, 0);
      if (outside > 6) continue;
      const sameLine = line === block.line && line === block.endLine;
      const columns = sameLine ? Math.max(block.column - col, col - block.endColumn, 0) : 0;
      const distance = outside * 8 + Math.min(6, columns / 12) + Math.min(8, block.endLine - block.line) / 4;
      if (distance - 13 >= best) continue;
      const rendered = block.element.textContent?.toLowerCase() ?? '';
      const contains = word && rendered.includes(word);
      if (changed && !(contains && content.includes(word))) {
        // An inserted section or a deleted paragraph may have the very same
        // neighbours as something in the old build. Require surviving words
        // from this line inside the actual rendered block before settling.
        const width = Math.min(12, letters.length);
        if (width < 3) continue;
        const body = rendered.normalize('NFKC').replace(/[^\p{L}\p{N}]/gu, '');
        const centre = Math.floor((letters.length - width) / 2);
        if (![0, centre, letters.length - width].some((at) => body.includes(letters.slice(at, at + width)))) continue;
      }
      const score = distance - (contains ? 12 : 0) - (block.element.matches(PAPER_BLOCK) ? 0.5 : 0);
      if (score < best || (score === best && target?.contains(block.element))) { best = score; target = block.element; }
    }
  }
  return target;
}

/** Capture the native caret at the time of the gesture. The map can arrive
 * later, after the selection or the point under these coordinates has moved. */
export type PaperPoint = { spans: { span: Span; hasText: boolean }[]; word: string; before?: string; after?: string };

const INTERACTIVE = 'a[href],input,button,select,textarea,[contenteditable=true]';
const MATH = 'math,.ltx_equation,.ltx_equationgroup';

function paperCaret(doc: Document, event: MouseEvent) {
  const element = event.target as Element | null;
  if (!element?.closest || element.closest(INTERACTIVE) || element.closest(ignore)) return null;
  const caret = element.closest(MATH) ? null : asTextCaret(caretAt(doc, event.clientX, event.clientY));
  return { element, caret };
}

function paperPoint(element: Element, caret: TextCaret | null): PaperPoint | null {
  const text = caret?.node ?? null;
  const spans: PaperPoint['spans'] = [];
  let marked = element.closest('[data-sourcepos]');
  while (marked) {
    const span = sourceSpan(marked.getAttribute('data-sourcepos')!);
    const block = sourceElement(marked);
    if (span && block && (block === marked || element.closest(HEADING) === block)) {
      spans.push({ span, hasText: text !== null && block.contains(text) });
    }
    marked = marked.parentElement?.closest('[data-sourcepos]') ?? null;
  }
  if (!spans.length) return null;
  const raw = text?.textContent ?? '';
  const hit = caret && text ? wordAt(raw, caret.offset) : null;
  if (!hit) return { spans, word: '' };
  const end = hit.index + hit.word.length;
  return { spans, word: hit.word, before: raw.slice(Math.max(0, hit.index - 80), hit.index), after: raw.slice(end, end + 80) };
}

export function capturePaperPoint(doc: Document, event: MouseEvent): PaperPoint | null {
  const hit = paperCaret(doc, event);
  return hit ? paperPoint(hit.element, hit.caret) : null;
}

export type PaperEditPoint = { point: PaperPoint; text: QuickInputTextAnchor | null };

function paperEditPoint(element: Element, caret: TextCaret | null, affinity: "left" | "right"): PaperEditPoint | null {
  const point = paperPoint(element, caret);
  if (!point) return null;
  const spans = point.spans.filter((position) => position.hasText);
  const text = caret && spans.length ? quickInputTextAnchor(caret.node.data, caret.offset, affinity) : null;
  if (!text || !caret) return { point, text: null };

  // Keep nearby words when a styled span holds only the word under the
  // caret. The word itself stays inside its text node, so it can match a
  // contiguous, literal range of the TeX source.
  const block = caret.node.parentElement?.closest(PAPER_BLOCK);
  if (block) {
    const head = block.ownerDocument.createRange();
    head.selectNodeContents(block);
    head.setEnd(caret.node, 0);
    const at = head.toString().length;
    const body = block.textContent ?? "";
    const next = at + caret.node.length;
    text.before = (body.slice(Math.max(0, at - 100), at) + text.before).slice(-120);
    text.after = (text.after + body.slice(next, next + 100)).slice(0, 120);
  }

  return { point: { spans, word: text.word, before: text.before, after: text.after }, text };
}

export function capturePaperEdit(doc: Document, event: MouseEvent): PaperEditPoint | null {
  const hit = paperCaret(doc, event);
  return hit ? paperEditPoint(hit.element, hit.caret, "right") : null;
}

export function capturePaperSelection(range: Range) {
  const boundary = (edge: "start" | "end") => {
    const caret = selectionCaret(range, edge);
    const element = caret?.node.parentElement;
    return element && !element.closest(ignore) ? paperEditPoint(
      element, element.closest(MATH) ? null : caret, edge === "start" ? "right" : "left",
    ) : null;
  };
  const start = boundary("start");
  const end = boundary("end");
  return start && end ? { start, end } : null;
}

export function sourceAt(point: PaperPoint, map: HtmlSourceMap): SourceJump | null {
  for (const { span, hasText } of point.spans) {
    const file = map.sources[span.tag];
    if (!file || span.line > file.lines.length) continue;
    return { document: map.document, path: file.path, line: span.line, hint: {
      word: hasText ? point.word : '', before: hasText ? point.before : undefined, after: hasText ? point.after : undefined,
      html: { column: span.column, endLine: span.endLine, context: lineContext(file.lines, span.line) },
    } };
  }
  return null;
}

/** Flash a unique word in its own source-mapped element; mathematics and
 * ambiguous text keep the rendered equation or paragraph as the target. */
export function revealPaper(element: Element, intent: PreviewIntent): () => void {
  const doc = element.ownerDocument, root = doc.scrollingElement ?? doc.documentElement;
  let target: Element | Range = element;
  if (intent.word && element.textContent && element.textContent.indexOf(intent.word) === element.textContent.lastIndexOf(intent.word)) {
    const walker = doc.createTreeWalker(element, 4);
    while (walker.nextNode()) {
      const node = walker.currentNode, start = node.textContent?.indexOf(intent.word) ?? -1;
      if (start < 0) continue;
      const range = doc.createRange(); range.setStart(node, start); range.setEnd(node, start + intent.word.length);
      if (typeof range.getBoundingClientRect === 'function') target = range;
      break;
    }
  }
  let box = target.getBoundingClientRect();
  if (!intent.gentle || box.bottom <= 0 || box.top >= root.clientHeight) {
    root.scrollTo({ top: root.scrollTop + box.top - root.clientHeight / 3, behavior: 'instant' });
    box = target.getBoundingClientRect();
  }
  const flash = doc.createElement('span');
  flash.setAttribute('aria-hidden', 'true'); flash.dataset.omnitexSourceHit = '';
  Object.assign(flash.style, { position: 'fixed', pointerEvents: 'none', zIndex: '2147483646', left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`, height: `${box.height}px`, outline: '2px solid Highlight', backgroundColor: 'color-mix(in srgb, Highlight 18%, transparent)' });
  doc.body.appendChild(flash);
  const timer = window.setTimeout(() => flash.remove(), 780);
  return () => { window.clearTimeout(timer); flash.remove(); };
}
