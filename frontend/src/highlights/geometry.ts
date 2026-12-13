export type Rect = { left: number; top: number; width: number; height: number };
export type Point = { x: number; y: number };
export type Hit = Rect & { index: number; page: number };
export type MarkRange = {
  element: { type: string; label?: string; row?: string; column?: string; name?: string; side?: string };
  file: string; startLine?: number; endLine?: number; hits?: number[]; location: "exact" | "detached";
};
export type Mark = { id: string; revision: number; author: "user" | "agent"; comment: string | null; ranges: MarkRange[] };
export type Fragment = Rect & { mark: Mark; fragment: number; hits: number[] };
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
  if (selected.length) return { hits: [...new Set(selected.map((h) => h.index))] };
  const x = box.left+box.width/2, y = box.top+box.height/2;
  const distance = (r: Rect) => Math.hypot(Math.max(r.left-x, x-r.left-r.width, 0), Math.max(r.top-y, y-r.top-r.height, 0));
  const closest = hits.reduce<Hit | null>((best, h) => !best || distance(h) < distance(best) ? h : best, null);
  if (!closest) return { hits: [] };
  return { hits: [closest.index], side: y < closest.top + closest.height/2 ? "before" : "after" };
}

function union(a: Rect, b: Rect): Rect {
  const left = Math.min(a.left, b.left), top = Math.min(a.top, b.top);
  return { left, top, width: Math.max(a.left+a.width, b.left+b.width)-left,
    height: Math.max(a.top+a.height, b.top+b.height)-top };
}

/** Merge adjacent words on the same line. Never bridge a column or a page gutter. */
export function project(marks: Mark[], hits: Hit[]): Fragment[] {
  const index = new Map<number, Hit[]>();
  for (const hit of hits) {
    if (!index.has(hit.index)) index.set(hit.index, []);
    index.get(hit.index)!.push(hit);
  }
  return marks.flatMap(mark => mark.ranges.flatMap((range, fragment) => {
    const rows: (Rect & { page: number; hits: number[] })[] = [];
    for (const hit of (range.hits ?? []).flatMap(i => index.get(i) ?? [])) {
      const prev = rows.at(-1);
      const block = range.element.type !== "text" && range.element.type !== "paragraph";
      const gap = prev && Math.max(hit.left-prev.left-prev.width, prev.left-hit.left-hit.width);
      if (prev && prev.page === hit.page && (block ||
        (Math.abs(prev.top-hit.top) < Math.min(prev.height, hit.height)*.55 && gap! < hit.height))) {
        Object.assign(prev, union(prev, hit));
        prev.hits.push(hit.index);
      } else rows.push({ ...hit, hits: [hit.index] });
    }
    return rows.map(r => {
      const gap = range.element.type === "gap";
      return { left: r.left-2, top: r.top-2 + (gap && range.element.side === "after" ? r.height : 0),
        width: Math.max(6, r.width+4), height: gap ? 5 : r.height+4, mark, fragment, hits: r.hits };
    });
  }));
}

export function cardPosition(box: Rect, width: number, height: number, area: Rect) {
  const right = box.left+box.width+8, left = box.left-width-8, below = box.top+box.height+8;
  const clamp = (n: number, max: number) => Math.max(4, Math.min(n, max - 4));
  const side = right+width <= area.width ? right : left >= 0 ? left : null;
  return { left: clamp(side ?? box.left, area.width-width),
    top: clamp(side !== null ? box.top : below+height <= area.height ? below : box.top-height-8, area.height-height) };
}
