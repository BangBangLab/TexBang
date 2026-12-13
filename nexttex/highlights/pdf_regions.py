"""Printed regions whose SyncTeX line describes a whole generator or grid."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from .generated import Generated, invocation
from .layout import Hit
from .source import fold, plain


@dataclass(frozen=True)
class Line:
    text: str
    left: float
    top: float
    right: float
    bottom: float

    @classmethod
    def read(cls, row):
        return cls(" ".join(word.text or "" for word in row),
                   *(float(row.get(k)) for k in ("xMin", "yMin", "xMax", "yMax")))

    @property
    def baseline(self):
        return self.top + (self.bottom-self.top)*.78

    def box(self, page, pw, ph):
        return [page, self.left/pw, self.top/ph, (self.right-self.left)/pw, (self.bottom-self.top)/ph]


def _siblings(boxes):
    """An outer row and its non-overlapping cells tile the same width.

    The nested hboxes of a multiline cell neither tile a row nor start at
    its left edge. Do not count them as additional rows or columns.
    """
    by_y = defaultdict(list)
    for x, y, w, h, d in boxes:
        if w > 0 and h+d > 0:
            by_y[round(y, 2)].append((x, y, w, h, d))
    for _, row in sorted(by_y.items()):
        outer = max(row, key=lambda b: b[2])
        left, _, width, *_ = outer
        right = left+width
        cells = []
        for x, y, w, h, d in sorted(row, key=lambda b: (b[0], -b[2])):
            if w < width-.1 and abs(x-left) < .1 and x+w <= right+.1:
                cells.append((x, y-h, x+w, y+d))
                left = x+w
        if len(cells) >= 2 and abs(right-left) < .1:
            yield cells


def _grid_hits(source, grid, boxes, lines):
    cells = defaultdict(list)
    for cell in source.parts:
        if cell.kind == "table_cell" and grid.contains(cell):
            cells[cell.meta["rowIndex"]].append(cell)
    rows = list(_siblings(boxes))
    if not rows or len(rows) != len(cells):
        return []
    found = []
    for i, row in enumerate(rows, 1):
        if len(row) != len(cells[i]):
            return []
        for cell, (x, y, right, bottom) in zip(cells[i], row):
            inside = sorted((s for s in lines if x <= (s.left+s.right)/2 < right
                             and y <= (s.top+s.bottom)/2 < bottom), key=lambda s: (s.top, s.left))
            value = fold(plain(source.text[cell.a:cell.b]))
            rendered = fold("".join(s.text for s in inside))
            if value and rendered and rendered != value:
                return []
            if value and not rendered:
                return []
            if inside and cell.b > cell.a:
                found.extend((s, cell) for s in inside)
    return found


class Regions:
    def __init__(self, sources):
        self.generated = Generated(sources)
        self.calls = {}
        self.pages = defaultdict(Counter)
        self.baselines = defaultdict(set)
        self.grids = defaultdict(lambda: defaultdict(list))
        self.aux = defaultdict(list)
        self.contents = []
        for path, source in sources.items():
            for span in source.parts:
                if span.kind == "heading" and span.meta.get("generated"):
                    self.calls[path, source.line(span.a)] = ("heading", span)
            for n in range(1, len(source.lines)+1):
                call = invocation(source, n)
                if call:
                    self.calls[path, n] = call
                    if call[0] == "contents":
                        self.contents.append((path, call))

    def record(self, page, path, n, code, x, y, w, h, depth):
        self.pages[page][path, n] += 1
        if code == "(":
            if (path, n) in self.calls and h+depth > 0:
                self.baselines[page].add((round(y, 2), path, n))
            source = self.generated.sources[path]
            for grid in source.by_line.get(n, ()):
                if grid.kind == "tabularx" and source.line(grid.b) == n:
                    self.grids[page][path, grid].append((x, y, w, h, depth))

    def _generated(self, page, lines, height):
        evidence = self.pages[page]
        dominant = None
        if evidence:
            (path, n), count = evidence.most_common(1)[0]
            if count >= .9*sum(evidence.values()):
                call = self.calls.get((path, n))
                # A bibliography can flush when TeX reaches the next blank line.
                if not call:
                    source = self.generated.sources[path]
                    for k in range(n-1, max(n-4, 0), -1):
                        prev = self.calls.get((path, k))
                        if prev and prev[0] == "bibliography":
                            call = prev
                            break
                        if source.clean[slice(*source.bounds(k))].strip():
                            break
                if call and call[0] != "heading" and (
                        call[1].meta["command"].startswith("thesis") or call[0] == "bibliography"):
                    dominant = path, call
        toc = {(round(y, 2), role) for role, _, _, _, _, y, *_ in self.aux[page] if role.startswith("contents")}
        for line in lines:
            # Running heads and folios are not the printed title or a TOC entry.
            if not .085*height < line.baseline < .93*height:
                continue
            generator = dominant
            language = ""
            if self.baselines[page]:
                y, path, n = min(self.baselines[page], key=lambda b: abs(b[0]-line.baseline))
                if abs(y-line.baseline) < 5:
                    generator = path, self.calls[path, n]
            if toc:
                y, role = min(toc, key=lambda item: abs(item[0]-line.baseline))
                if abs(y-line.baseline) < 6:
                    language = role
                    if len(self.contents) == 1:
                        generator = self.contents[0]
            if not generator:
                continue
            path, call = generator
            if call[0] == "heading" or (call[0] == "contents" and language):
                # Poppler may emit the chapter number as a separate line.
                row = sorted((s for s in lines if abs(s.baseline-line.baseline) < 3), key=lambda s: s.left)
                if call[0] == "heading":
                    # A class can attribute the final body line to the same
                    # invocation. Verify the entire title, including spaced CJK.
                    label = call[1].meta["rendered"]
                    if not label or fold("".join(s.text for s in row)) == fold(label):
                        yield line, (path, call[1])
                    continue
                if len(row) > 1 and row[-1].text.strip().isdigit():
                    row.pop()
                text = " ".join(s.text for s in row)
            else:
                text = line.text
            pair = self.generated.resolve(path, call, text, language=language)
            if pair:
                yield line, pair

    def _tables(self, page, lines):
        grids = self.grids[page]
        # A class may execute a table from a reused scratch file. No content
        # is read from it. Require a unique caption in the verified examples
        # and matching physical cells before using the editable copy.
        scratch = defaultdict(list)
        for role, tag, n, code, *box in self.aux[page]:
            if role == "demo" and code == "(":
                scratch[tag, n].append(box)
        captions = {}
        if scratch:
            for line in lines:
                match = self.generated.demo(line.text)
                if not match:
                    continue
                path, table = match
                source = self.generated.sources[path]
                for grid in source.parts:
                    if grid.kind == "tabularx" and table.contains(grid):
                        for boxes in scratch.values():
                            top = min(b[1]-b[3] for b in boxes)
                            if 0 <= top-line.bottom < 36 and _grid_hits(source, grid, boxes, lines):
                                grids[path, grid] = boxes
                                captions[path, grid] = line, table
        for (path, grid), boxes in grids.items():
            source = self.generated.sources[path]
            for line, span in _grid_hits(source, grid, boxes, lines):
                yield line, (path, span)
            if (path, grid) in captions:
                line, table = captions[path, grid]
                for span in source.parts:
                    if span.kind == "caption" and table.contains(span):
                        yield line, (path, span)

    def match(self, page, node, pw, ph, layout):
        elements = {row: Line.read(row) for row in node.findall(".//{*}line")}
        lines = list(elements.values())
        matched = dict(self._generated(page, lines, ph))
        matched.update(self._tables(page, lines))
        skip = set()
        for row, line in elements.items():
            if line in matched:
                layout.hits.append(Hit(*matched[line], line.box(page, pw, ph)))
                skip.update(row)
        return skip
