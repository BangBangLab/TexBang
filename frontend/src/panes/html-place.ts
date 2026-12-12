/** Match a few blocks the reader can see, only when a new paper is ready to replace this one. */
const BLOCKS = "p,h1,h2,h3,h4,h5,h6,li,pre,figcaption,figure,table,blockquote,.ltx_para,.ltx_equation";
const normalized = (element: Element) => (element.textContent || "").replace(/\s+/g, " ").trim().toLowerCase();

function quote(text: string): string[] {
  if (text.length <= 72) return text ? [text] : [];
  const middle = Math.floor((text.length - 32) / 2);
  return [text.slice(0, 32), text.slice(middle, middle + 32), text.slice(-32)];
}

function agrees(text: string, fragments: string[]): boolean {
  if (fragments.length === 1) return text === fragments[0];
  return fragments.filter((fragment) => text.includes(fragment)).length >= 2;
}

/** The eye can fall in a paragraph margin where hit-testing reports only the
 * surrounding section. Find the neighbouring visible text in reading order. */
function besideGap(blocks: NodeListOf<Element>, y: number, height: number) {
  let left = 0, right = blocks.length;
  while (left < right) {
    const middle = (left + right) >>> 1;
    if (blocks[middle].getBoundingClientRect().top < y) left = middle + 1;
    else right = middle;
  }
  let best: Element | undefined;
  let distance = Infinity;
  for (const block of [blocks[left - 1], blocks[left]]) {
    if (!block) continue;
    const box = block.getBoundingClientRect();
    if (box.bottom <= 0 || box.top >= height || box.height === 0) continue;
    const gap = Math.max(0, box.top - y, y - box.bottom);
    if (gap < distance) { best = block; distance = gap; }
  }
  return best;
}

function visibleMarks(doc: Document, root: Element) {
  const seen = new Set<Element>();
  const marks = [];
  let blocks: NodeListOf<Element> | undefined;
  for (const y of [Math.min(18, root.clientHeight / 8), root.clientHeight / 3, root.clientHeight * 2 / 3]) {
    const hit = doc.elementFromPoint(root.clientWidth / 2, y);
    let block = hit?.closest(BLOCKS);
    if (!block) {
      const article = doc.querySelector("article.ltx_document,main,article") ?? doc.body;
      blocks ??= article.querySelectorAll(BLOCKS);
      block = besideGap(blocks, y, root.clientHeight) ?? hit?.closest("[id]");
    }
    if (!block || block === doc.body || block === doc.documentElement || seen.has(block)) continue;
    seen.add(block);
    const anchor = block.closest("[id]");
    const text = block.matches(BLOCKS) ? normalized(block) : "";
    marks.push({
      selector: block.matches(".ltx_equation") ? ".ltx_equation" : block.matches("div.ltx_para") ? "div.ltx_para" : block.localName,
      text, fragments: quote(text),
      top: block.getBoundingClientRect().top,
      id: anchor?.id, anchorTop: anchor?.getBoundingClientRect().top,
    });
  }
  return marks;
}

/** LaTeXML generates IDs such as S2.p13 by position. A new section can leave the
 * very same ID on a different paragraph, so corroborate it against the writing. */
function matchingTop(doc: Document, marks: ReturnType<typeof visibleMarks>, expectedTop: number) {
  const anchors = marks.map((mark) => mark.id ? doc.getElementById(mark.id) : null);
  for (const [index, mark] of marks.entries()) {
    const anchor = anchors[index];
    const block = anchor?.matches(mark.selector) ? anchor : anchor?.querySelector(mark.selector);
    if (block && mark.text && normalized(block) === mark.text) return block.getBoundingClientRect().top - mark.top;
  }
  const readable = marks.filter((mark) => mark.fragments.length);
  if (readable.length) {
    const selector = [...new Set(readable.map((mark) => mark.selector))].join(",");
    const exact = readable.map((): Element[] => []);
    const partial = readable.map((): Element[] => []);
    // Only search the paper if the cheap ID lookup failed. Measure matching
    // text alone. For a repeated paragraph, prefer the nearer occurrence.
    for (const block of doc.querySelectorAll(selector)) {
      const text = normalized(block);
      for (const [index, mark] of readable.entries()) {
        if (!block.matches(mark.selector)) continue;
        if (text === mark.text) exact[index].push(block);
        else if (agrees(text, mark.fragments)) partial[index].push(block);
      }
    }
    for (const group of [exact, partial]) {
      const index = group.findIndex((blocks) => blocks.length);
      if (index < 0) continue;
      const tops = group[index].map((block) => block.getBoundingClientRect().top - readable[index].top);
      return tops.reduce((a, b) => Math.abs(a - expectedTop) <= Math.abs(b - expectedTop) ? a : b);
    }
  }
  // An author-named target can survive even a complete rewrite of its text.
  for (const [index, mark] of marks.entries()) {
    if (anchors[index] && mark.id && mark.anchorTop !== undefined && !/(?:^|\.)[a-z]*\d+(?:\.|$)/i.test(mark.id)) {
      return anchors[index]!.getBoundingClientRect().top - mark.anchorTop;
    }
  }
  return expectedTop;
}

export function captureHtmlPlace(doc: Document) {
  const root = doc.scrollingElement ?? doc.documentElement;
  const limit = Math.max(1, root.scrollHeight - root.clientHeight);
  return {
    fraction: Math.min(1, root.scrollTop / limit), left: root.scrollLeft,
    marks: root.scrollTop > 0 ? visibleMarks(doc, root) : [],
  };
}

export type HtmlBookmark = { place?: ReturnType<typeof captureHtmlPlace>; zoom?: number; capture?: () => void };

export function restoreHtmlPlace(doc: Document, place: ReturnType<typeof captureHtmlPlace>) {
  const root = doc.scrollingElement ?? doc.documentElement;
  const limit = Math.max(0, root.scrollHeight - root.clientHeight);
  const top = place.fraction > 0 && limit > 0
    ? root.scrollTop + matchingTop(doc, place.marks, limit * place.fraction - root.scrollTop) : 0;
  root.scrollTo({ top: Math.max(0, Math.min(top, limit)), left: place.left, behavior: "instant" });
}

export function transferHtmlPlace(from: Document, to: Document) {
  restoreHtmlPlace(to, captureHtmlPlace(from));
}
