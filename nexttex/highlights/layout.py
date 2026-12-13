"""One immutable preview. Its small integer hit ids never outlive the layout key."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from functools import cached_property

from .source import COMMAND, HIDE, TOKEN, Source, Span, fold, plain


@dataclass
class Hit:
    path: str
    span: Span
    box: list


class Layout:
    def __init__(self, sources: dict[str, Source]):
        self.sources = sources
        self.hits: list[Hit] = []

    @cached_property
    def by_file(self):
        result = defaultdict(list)
        for i, hit in enumerate(self.hits):
            result[hit.path].append((i, hit.span))
        return result

    def project(self, path: str, span: Span) -> list[int]:
        items = self.by_file.get(path, ())
        if span.kind == "gap":
            if not items:
                return []
            after = span.meta.get("side") == "after"
            return [min(items, key=lambda x: abs((x[1].b if after else x[1].a)-span.a))[0]]
        return [i for i, target in items if target.a < span.b and span.a < target.b]

    def select(self, ids: list[int], side: str = "") -> list[tuple[str, Span]]:
        if not ids or any(type(i) is not int or not 0 <= i < len(self.hits) for i in ids):
            raise ValueError("Select content in the current preview")
        if side:
            hit = self.hits[ids[0]]
            at = hit.span.a if side == "before" else hit.span.b
            return [(hit.path, Span(at, at, "gap", {"side": side}))]
        selected = defaultdict(set)
        for i in ids:
            hit = self.hits[i]
            selected[hit.path].add(hit.span)
        result = []
        for path, spans in selected.items():
            source = self.sources[path]
            # Promote a complete grid even when the caption was outside the drag.
            grids = set()
            for s in spans:
                if s.kind == "table_cell":
                    grids.add(source.parent(s, {"tabular", "tabularx", "longtable"}))
            for grid in grids - {None}:
                cells = {p for p in source.parts if p.kind == "table_cell" and grid.contains(p) and p.a < p.b}
                if cells and cells <= spans:
                    table = source.parent(grid, {"table", "sidewaystable", "subtable"}) or grid
                    spans = {s for s in spans if not table.contains(s)} | {table}
            # The image alone means the graphic. Including its caption and
            # all sibling graphics identifies the enclosing figure.
            figures = {source.parent(s, {"figure", "sidewaysfigure", "subfigure"})
                       for s in spans if s.kind in ("image", "tikzpicture")}
            for figure in figures - {None}:
                parts = {p for p in source.parts if figure.contains(p)
                         and p.kind in ("caption", "image", "tikzpicture")}
                if len(parts) > 1 and parts <= spans:
                    spans = {s for s in spans if not figure.contains(s)} | {figure}
            for s in sorted(spans, key=lambda p: (p.a, -p.b)):
                if result and result[-1][0] == path:
                    prev = result[-1][1]
                    if prev.contains(s):
                        continue
                    gap = source.text[prev.b:s.a]
                    if prev.kind == s.kind == "text" and not gap.strip() and gap.count("\n") < 2:
                        result[-1] = (path, Span(prev.a, s.b))
                        continue
                result.append((path, s))
        return result


def tokens(source: Source, line: int):
    a, b = source.bounds(line)
    text = source.clean[a:b]
    for pattern in (HIDE, COMMAND):
        text = pattern.sub(lambda m: " " * len(m[0]), text)
    for t in TOKEN.finditer(text):
        if t[0] in "{}$&^_\\":
            continue
        pos = Span(a+t.start(), a+t.end())
        parent = source.parent(pos, {"table_cell"}) or source.parent(
            pos, {"equation", "image", "caption", "heading"})
        yield (fold(t[0]) or t[0], pos, parent or pos)


def html_layout(sources: dict[str, Source], tags: dict, blocks: list[dict]) -> Layout:
    layout = Layout(sources)
    for i, block in enumerate(blocks):
        path = tags.get(block["tag"])
        if not path:
            continue
        source = sources[path]
        line = block["line"]
        if not 1 <= line <= len(source.lines):
            continue
        end = min(len(source.lines), max(line, block["endLine"]))
        kind = block["kind"]
        if kind != "text":
            candidates = [p for p in source.parts if p.kind == kind and
                          source.line(p.b) >= line and source.line(p.a) <= end]
            if kind == "table_cell":
                candidates = [p for p in candidates if p.meta["rowIndex"] == block["row"]
                              and p.meta["columnIndex"] == block["column"]]
                if len(candidates) == 1:
                    cell = candidates[0]
                    value = fold(plain(source.text[cell.a:cell.b]))
                    if value and fold(block["text"]) and fold(block["text"]) not in value:
                        matches = [p for p in source.parts if p.kind == kind and
                                   line <= source.line(p.a) <= end and p.meta["columnIndex"] == block["column"]
                                   and fold(plain(source.text[p.a:p.b])) == fold(block["text"])]
                        candidates = matches if len(matches) == 1 else []
            if len(candidates) > 1:
                col = block.get("sourceColumn", 1)
                candidates = [s for s in candidates if s.a <= source.lines[line-1] + col-1 < s.b]
            if len(candidates) == 1:
                layout.hits.append(Hit(path, candidates[0], [i]))
                continue
            if kind == "table_cell":
                tables = [p for p in source.parts if p.kind in ("table", "longtable") and
                          source.line(p.a) <= line <= source.line(p.b)]
                if len(tables) == 1:
                    layout.hits.append(Hit(path, tables[0], [i]))
                continue
        # Paragraph locators can name just the first character. Extend only
        # through the same paragraph, matching words in reading order.
        while end < min(len(source.lines), line + 128) and source.text[slice(*source.bounds(end+1))].strip():
            if re.match(r"\s*\\(?:begin|end|section|chapter)\b", source.text[slice(*source.bounds(end+1))]):
                break
            end += 1
        start = source.lines[line-1] + max(0, block.get("sourceColumn", 1)-1)
        words = [word for n in range(line, end+1) for word in tokens(source, n) if word[1].b > start]
        cursor = 0
        for token in TOKEN.finditer(block["text"]):
            key = fold(token[0]) or token[0]
            found = next((j for j in range(cursor, min(len(words), cursor+48)) if words[j][0] == key), None)
            if found is not None:
                cursor = found+1
                layout.hits.append(Hit(path, words[found][2], [i, token.start(), token.end()]))
    return layout
