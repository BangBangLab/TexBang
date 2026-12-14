export type Rect = { left: number; top: number; width: number; height: number };
export type Point = { x: number; y: number };
export type Hit = Rect & { index: number; page: number };
export type MarkRange = {
  element: { type: string; label?: string; row?: string; column?: string; name?: string; side?: string };
  file: string; startLine?: number; startColumn?: number; endLine?: number; endColumn?: number;
  optionalPreview?: boolean; hits?: number[]; location: "exact" | "detached";
};
export type Placement = Rect & { page: number; size: string };
export type Mark = {
  id: string; revision: number; document: string; placement?: Placement;
  author: "user" | "agent"; comment: string | null; ranges: MarkRange[];
  status: "open" | "modified" | "resolved"; purpose: "revision" | "discussion";
  round: number; created: number; quote: string; suggestion: string;
  resolved: { name?: string; peer?: string; at?: number; mine?: boolean; accepted?: boolean };
  messages: import("../api").CommentMessage[];
  history: { round: number; quotes: string[]; suggestion: string; by: { name: string }; at: number }[];
  canSuggest: boolean; canRevise: boolean; canDelete: boolean; canInstruct: boolean; needsConfirmation: boolean;
};
export type Anchor = Rect & { mark: Mark; fragment: number };
export type Fragment = Anchor & { fragments: number[]; hits: number[] };
export const edges = ["n", "s", "w", "e", "ne", "nw", "se", "sw"] as const;
export type Edge = typeof edges[number];

export function dragBox(origin: Point, end: Point, box?: Rect, edge?: Edge): Rect {
  const a = box ? { x: box.left, y: box.top } : origin;
  const b = box ? { x: box.left + box.width, y: box.top + box.height } : end;
  if (edge) {
    if (edge.includes("w")) a.x = end.x;
    if (edge.includes("e")) b.x = end.x;
    if (edge.includes("n")) a.y = end.y;
    if (edge.includes("s")) b.y = end.y;
  }
  return { left: Math.min(a.x, b.x), top: Math.min(a.y, b.y), width: Math.abs(b.x-a.x), height: Math.abs(b.y-a.y) };
}

export function contains(r: Rect, x: number, y: number) {
  return x >= r.left && y >= r.top && x <= r.left + r.width && y <= r.top + r.height;
}

export function intersect(a: Rect, b: Rect) {
  const w = Math.min(a.left+a.width, b.left+b.width) - Math.max(a.left, b.left);
  const h = Math.min(a.top+a.height, b.top+b.height) - Math.max(a.top, b.top);
  return w > 0 && h > 0 && w * h >= Math.min(a.width*a.height, b.width*b.height) * .14;
}

export function capture(box: Rect, hits: Hit[]) {
  const selected = hits.filter((hit) => intersect(box, hit));
  if (selected.length) {
    // A small overlap with the next full-width character is common at
    // either end of a phrase. Keep partial words and narrow drags usable.
    const inside = selected.filter(h => h.width > h.height*1.25 || box.width <= h.width ||
      (h.left+h.width/2 >= box.left && h.left+h.width/2 <= box.left+box.width));
    return { hits: [...new Set((inside.length ? inside : selected).map(h => h.index))] };
  }
  const x = box.left+box.width/2, y = box.top+box.height/2;
  const distance = (r: Rect) => Math.hypot(Math.max(r.left-x, x-r.left-r.width, 0), Math.max(r.top-y, y-r.top-r.height, 0));
  const closest = hits.reduce<Hit | null>((best, h) => !best || distance(h) < distance(best) ? h : best, null);
  // A missing locator in a title, column or neighbouring page must not
  // turn a drag into a spacing instruction on distant prose.
  if (!closest || distance(closest) > closest.height*2.1 ||
      x < closest.left-box.width/2 || x > closest.left+closest.width+box.width/2 ||
      (y >= closest.top && y <= closest.top+closest.height)) return { hits: [] };
  return { hits: [closest.index], side: y < closest.top + closest.height/2 ? "before" : "after" };
}

export function union(a: Rect, b: Rect): Rect {
  const left = Math.min(a.left, b.left), top = Math.min(a.top, b.top);
  return { left, top, width: Math.max(a.left+a.width, b.left+b.width)-left,
    height: Math.max(a.top+a.height, b.top+b.height)-top };
}

type Row = Fragment & { page: number; lineHeight: number };

function sameLine(a: Rect, b: Rect) {
  const overlap = Math.min(a.top+a.height, b.top+b.height) - Math.max(a.top, b.top);
  return overlap >= Math.min(a.height, b.height)*.35;
}

function horizontalGap(a: Rect, b: Rect) {
  return Math.max(a.left-b.left-b.width, b.left-a.left-a.width);
}

// HTML supplies MathML after the paragraph and PDF supplies superscripts
// on their own baselines. Sort across the printed line before joining it.
function readingOrder(hits: Hit[]) {
  hits.sort((a, b) => a.page-b.page || a.top-b.top || a.left-b.left);
  const ordered: Hit[] = [];
  for (let i = 0; i < hits.length;) {
    let end = i+1;
    while (end < hits.length && hits[i].page === hits[end].page && sameLine(hits[i], hits[end])) end++;
    ordered.push(...hits.slice(i, end).sort((a, b) => a.left-b.left));
    i = end;
  }
  return ordered;
}

function joins(a: Row, b: Row) {
  if (a.page !== b.page || a.mark.ranges[a.fragment].element.type === "gap" ||
      b.mark.ranges[b.fragment].element.type === "gap") return false;
  const agent = a.mark.author === "agent";
  const height = Math.max(a.lineHeight, b.lineHeight);
  const vertical = b.top-a.top-a.height;
  const across = horizontalGap(a, b);
  // Adjacent replacement ranges can describe one continuous edit. Leave
  // real column gutters, page breaks and deletion points separate.
  if (agent && sameLine(a, b) && across < Math.min(a.lineHeight, b.lineHeight)*1.5) return true;
  return vertical >= -b.lineHeight*.45 && vertical <= height*1.8 && across < 0;
}

/** On the original layout a single drag retains its exact edges. On
 * another rendering, join adjacent baselines without crossing gutters. */
export function project(marks: Mark[], hits: Hit[], restore?: (p: Placement) => Rect | undefined): Fragment[] {
  const index = new Map<number, Hit[]>();
  for (const hit of hits) {
    if (!index.has(hit.index)) index.set(hit.index, []);
    index.get(hit.index)!.push(hit);
  }
  return marks.flatMap(mark => {
    const placed = mark.placement && restore?.(mark.placement);
    if (placed && mark.ranges.every(r => r.hits?.length)) {
      const ids = mark.ranges.flatMap(r => r.hits ?? []);
      if (!ids.some(i => index.has(i))) return [];
      return [{ ...placed, mark, fragment: 0, fragments: mark.ranges.map((_, i) => i), hits: ids }];
    }
    const rows: Row[] = [];
    mark.ranges.forEach((range, fragment) => {
      const block = !["text", "paragraph", "gap"].includes(range.element.type);
      const gap = range.element.type === "gap";
      const visible = (range.hits ?? []).flatMap(i => index.get(i) ?? []);
      for (const hit of readingOrder(visible)) {
        const prev = rows.at(-1);
        if (prev && prev.fragment === fragment && prev.page === hit.page && (block ||
          (sameLine(prev, hit) && horizontalGap(prev, hit) < Math.max(prev.lineHeight, hit.height)))) {
          Object.assign(prev, union(prev, hit));
          prev.hits.push(hit.index);
          prev.lineHeight = Math.max(prev.lineHeight, hit.height);
        } else rows.push({ ...hit, mark, fragment, fragments: [fragment], hits: [hit.index], lineHeight: hit.height });
      }
      if (gap && rows.at(-1)?.fragment === fragment) {
        const last = rows.at(-1)!;
        if (range.element.side === "after") last.top += last.height;
        last.height = 1;
      }
    });
    const regions: Row[] = [];
    for (const row of rows.sort((a, b) => a.page-b.page || a.top-b.top || a.left-b.left)) {
      const prev = regions.find(r => joins(r, row));
      if (prev) {
        Object.assign(prev, union(prev, row));
        prev.lineHeight = row.lineHeight;
        prev.hits.push(...row.hits);
        if (!prev.fragments.includes(row.fragment)) prev.fragments.push(row.fragment);
      } else regions.push(row);
    }
    return regions.sort((a, b) => a.fragment-b.fragment).map(r => ({ ...r, left: r.left-2, top: r.top-2, width: Math.max(6, r.width+4), height: r.height+4 }));
  });
}

export function cardPosition(box: Rect, width: number, height: number, area: Rect) {
  const right = box.left+box.width+8, left = box.left-width-8, below = box.top+box.height+8;
  const clamp = (n: number, max: number) => Math.max(4, Math.min(n, max - 4));
  const side = right+width <= area.width ? right : left >= 0 ? left : null;
  return { left: clamp(side ?? box.left, area.width-width),
    top: clamp(side !== null ? box.top : below+height <= area.height ? below : box.top-height-8, area.height-height) };
}
