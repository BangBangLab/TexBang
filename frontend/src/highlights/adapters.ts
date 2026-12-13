import { sourceSpan } from "../panes/html-source";
import type { Hit, Rect } from "./geometry";

export type Layout = { key: string; boxes: number[][] };
export type Surface = {
  root: HTMLElement;
  paper?: Document;
  version: string;
  payload: object;
  measure: (layout: Layout, indices?: Set<number>) => Hit[];
};

// While scrolling, measure only the source ranges that have a mark.
// A drag additionally needs the unmarked text in the visible viewport.
function visit(layout: Layout, indices: Set<number> | undefined, fn: (box: number[], i: number) => void) {
  if (!indices) layout.boxes.forEach(fn);
  else for (const i of indices) {
    if (layout.boxes[i]) fn(layout.boxes[i], i);
  }
}

export function turned([x, y, w, h]: number[], rotation: number) {
  switch (rotation) {
    case 90: return [1-y-h, x, h, w];
    case 180: return [1-x-w, 1-y-h, w, h];
    case 270: return [y, 1-x-w, h, w];
    default: return [x, y, w, h];
  }
}

export function pdfSurface(root: HTMLElement, version: string): Surface {
  return { root, version, payload: { pdfEtag: version }, measure(layout, indices) {
    const sheet = root.querySelector<HTMLElement>('[data-testid="pdf-sheet"]')!;
    const rotation = Number(sheet.dataset.rotation ?? 0);
    const origin = root.getBoundingClientRect();
    const pages = sheet.querySelectorAll<HTMLElement>(":scope > .nx-page");
    const bounds = new Map<number, DOMRect>();
    const hits: Hit[] = [];
    visit(layout, indices, (box, index) => {
      const n = box[0]-1;
      const p = bounds.get(n) ?? pages[n]?.getBoundingClientRect();
      if (!p?.width) return;
      bounds.set(n, p);
      if (p.bottom < origin.top || p.top > origin.bottom) return;
      const [x, y, w, h] = turned(box.slice(1), rotation);
      hits.push({ page: box[0], index, left: p.left-origin.left+x*p.width, top: p.top-origin.top+y*p.height,
        width: w*p.width, height: h*p.height });
    });
    return hits;
  } };
}

const leaf = "td,th,figcaption,.ltx_equation,.ltx_equationgroup,math,img,svg,h1,h2,h3,h4,h5,h6,p,li,pre";
type Measure = (a?: number, b?: number) => Rect[];

/** Keep Unicode scalar to DOM UTF-16 boundaries local to the active iframe. */
function textBlock(el: Element) {
  const doc = el.ownerDocument;
  const walker = doc.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  const points: { node: Node; at: number }[] = [];
  let text = "";
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (node.parentElement?.closest(leaf) !== el) continue;
    const value = node.textContent ?? "";
    text += value;
    let at = 0;
    for (const c of value) { points.push({ node, at }); at += c.length; }
  }
  const measure: Measure = (a, b) => {
    if (a === undefined || b === undefined) return [el.getBoundingClientRect()];
    const start = points[a], last = points[b-1];
    if (!start || !last) return [];
    const range = doc.createRange();
    range.setStart(start.node, start.at);
    range.setEnd(last.node, last.at + ((last.node.textContent!.codePointAt(last.at) ?? 0) > 65535 ? 2 : 1));
    return [...range.getClientRects()];
  };
  return { text, measure };
}

export function htmlSurface(paper: Document, path: string): Surface | null {
  const root = paper.defaultView?.frameElement as HTMLIFrameElement | null;
  if (!root) return null;
  const version = /\/web-builds\/([0-9a-f]{64})\//.exec(path)?.[1] ?? "";
  let index: ReturnType<typeof indexPaper> | undefined;
  const get = () => index ??= indexPaper(paper);
  return { root, paper, version, get payload() { return { htmlBuild: version, blocks: get().blocks }; },
    measure(layout, indices) {
      const { targets } = get();
      const scale = root.getBoundingClientRect().width / (root.clientWidth || 1);
      const visible = new Map<number, boolean>();
      const hits: Hit[] = [];
      visit(layout, indices, ([i, a, b], index) => {
        if (!targets[i]) return;
        if (!visible.has(i)) {
          const box = targets[i].el.getBoundingClientRect();
          visible.set(i, box.bottom >= 0 && box.top <= root.clientHeight);
        }
        if (!visible.get(i)) return;
        for (const r of targets[i].measure(a, b)) {
          if (r.width && r.height) hits.push({
            page: 1, index, left: r.left*scale, top: r.top*scale, width: r.width*scale, height: r.height*scale,
          });
        }
      });
      return hits;
    },
  };
}

function indexPaper(paper: Document) {
  const blocks = [], targets: { el: Element; measure: Measure }[] = [];
  for (const el of paper.querySelectorAll(leaf)) {
    if (el.closest("nav,footer,.ltx_page_navbar,.ltx_page_footer,annotation,defs") ||
        el.parentElement?.closest("td,th,figcaption,.ltx_equation,.ltx_equationgroup,math,svg")) continue;
    const marked = el.closest("[data-sourcepos]");
    const span = sourceSpan(marked?.getAttribute("data-sourcepos") ?? "");
    if (!span) continue;
    let row = 0, column = 0;
    let kind = "text";
    if (el.matches("td,th")) {
      kind = "table_cell";
      const tr = el.parentElement as HTMLTableRowElement;
      row = tr.rowIndex + 1;
      column = [...tr.cells].slice(0, (el as HTMLTableCellElement).cellIndex)
        .reduce((n, cell) => n + cell.colSpan, 1);
    } else if (el.matches("math,.ltx_equation,.ltx_equationgroup")) kind = "equation";
    else if (el.matches("figcaption")) kind = "caption";
    else if (el.matches("img,svg")) kind = "image";
    else if (el.matches("h1,h2,h3,h4,h5,h6")) kind = "heading";
    const { text, measure } = kind === "text" ? textBlock(el) :
      { text: el.textContent ?? "", measure: () => [el.getBoundingClientRect()] };
    if (!text.trim() && kind === "text") continue;
    blocks.push({ tag: span.tag, line: span.line, endLine: span.endLine, sourceColumn: span.column, kind, text, row, column });
    targets.push({ el, measure });
  }
  return { blocks, targets };
}
