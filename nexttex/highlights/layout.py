"""One immutable preview. Its small integer hit ids never outlive the layout key."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from functools import cached_property
from heapq import merge

from nexttex.figures import SIGNS
from .alignment import align
from .generated import Generated, heading_matches, invocation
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

    def project(self, path: str, span: Span, *, contained: bool = False) -> list[int]:
        items = self.by_file.get(path, ())
        if span.kind == "gap":
            if not items:
                return []
            after = span.meta.get("side") == "after"
            return [min(items, key=lambda x: abs((x[1].b if after else x[1].a)-span.a))[0]]
        # A literal source selection can be smaller than a printed word,
        # formula or table cell. Do not paint a larger unit on its behalf.
        matches = [(i, target.meta.get("appearance", "")) for i, target in items
                   if target.a < span.b and span.a < target.b and (not contained or span.contains(target))]
        role = span.meta.get("appearance", "")
        if not role and matches and all(view for _, view in matches):
            # An Agent can give only source coordinates. Prefer the primary
            # printing of a definition when the same title is reused.
            role = min((view for _, view in matches), key=lambda v: v != "cover")
        return [i for i, view in matches if view == role]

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
            selected[hit.path, hit.span.meta.get("appearance", "")].add(hit.span)
        result = []
        for (path, appearance), spans in selected.items():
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
                if (result and result[-1][0] == path and
                        result[-1][1].meta.get("appearance", "") == appearance):
                    prev = result[-1][1]
                    if prev.contains(s):
                        continue
                    gap = source.text[prev.b:s.a]
                    # Keep the actual TeX, including the delimiters and
                    # escapes. An isolated formula is still an equation.
                    if (not appearance and not gap.strip() and gap.count("\n") < 2 and
                            (prev.kind == "text" or source.inline(prev)) and
                            (s.kind == "text" or source.inline(s))):
                        result[-1] = (path, Span(prev.a, s.b))
                        continue
                result.append((path, s))
        return result


def tokens(source: Source, line: int):
    words = _prose(source, line)
    if line not in source.code:
        yield from words
        return
    # Match the glyphs as printed, including the backslash and braces.
    # A hit anywhere in an example selects its complete editable call.
    literal = []
    for call, body in source.code[line]:
        target = _target(source, call)
        for t in TOKEN.finditer(source.text, body.a, body.b):
            literal.append((fold(t[0]) or t[0], Span(t.start(), t.end()), target))
    yield from merge(words, literal, key=lambda word: word[1].a)


def _target(source: Source, pos: Span) -> Span:
    return source.parent(pos, {"table_cell"}) or source.parent(
        pos, {"equation", "image", "caption", "heading", "field"}) or pos


def _prose(source: Source, line: int):
    a, b = source.bounds(line)
    text = source.clean[a:b]
    parts = source.by_line.get(line, ())
    if "\\" in text:
        # Blank commands without shifting Unicode offsets. Give a visible
        # symbol its own token, including commands with no literal operand.
        text = HIDE.sub(lambda m: " " * len(m[0]), text)
        text = COMMAND.sub(lambda m: SIGNS.get(m[0][1:], "").ljust(len(m[0])), text)
        text = re.sub(r"\\[()\[\]]", "  ", text)
    for t in TOKEN.finditer(text):
        if t[0] in "{}$&^_\\":
            continue
        pos = Span(a+t.start(), a+t.end())
        yield (fold(t[0]) or t[0], pos, _target(source, pos) if parts else pos)


def html_layout(sources: dict[str, Source], tags: dict, blocks: list[dict]) -> Layout:
    layout = Layout(sources)
    generated = Generated(sources)
    # Adjacent DOM blocks often have overlapping source windows.
    word_cache = {}
    demo = None
    for i, block in enumerate(blocks):
        path = tags.get(block["tag"])
        kind = block["kind"]
        if not path:
            # A temporary file has no project tag. Only recover a grid
            # following its own unique caption in a verified demonstration.
            if kind == "caption":
                demo = generated.demo(block["text"])
            elif kind != "table_cell":
                demo = None
            if not demo:
                continue
            path, table = demo
            src = sources[path]
            block = dict(block, line=src.line(table.a), endLine=src.line(table.b))
        else:
            demo = None
        source = sources[path]
        line = block["line"]
        if not 1 <= line <= len(source.lines):
            continue
        end = min(len(source.lines), max(line, block["endLine"]))
        if kind in ("title", "author"):
            # Standard article metadata inherits the article's locator,
            # which can point into the preamble before the declaration.
            field = generated.field(block["text"], "cover", command=kind)
            if field:
                layout.hits.append(Hit(*field, [i]))
            continue
        generator = invocation(source, line)
        if generator:
            # The current reader reports individual links. Older builds may
            # send a paragraph containing the entire contents list.
            language = block.get("language", "")
            target = tags.get(block.get("targetTag"))
            dest = (target, block["targetLine"]) if target and block.get("targetLine") else None
            parts = block["text"].splitlines(keepends=True) if kind == "text" else [block["text"]]
            at = 0
            for text in parts:
                pair = generated.resolve(path, generator, text, language=language, target=dest)
                if pair:
                    box = [i, at, at+len(text.rstrip())] if kind == "text" else [i]
                    layout.hits.append(Hit(*pair, box))
                at += len(text)
            continue
        if kind != "text":
            # A multiline element appears once per line in the index.
            candidates = list(dict.fromkeys(
                p for n in range(line, end+1) for p in source.by_line.get(n, ())
                if p.kind == kind or (kind == "heading" and p.kind == "field")))
            if kind == "heading" and len(candidates) > 1:
                candidates = [s for s in candidates if heading_matches(block["text"], s)]
            if kind == "caption" and not candidates:
                # Some converters place the caption locator on the grid.
                # Look inside that float only, including a preceding caption.
                parent = source.parent(Span(*source.bounds(line)), {
                    "table", "figure", "sidewaystable", "sidewaysfigure", "subtable", "subfigure", "longtable"})
                if parent:
                    candidates = [s for s in source.parts if s.kind == "caption" and parent.contains(s)
                                  and heading_matches(block["text"], s)]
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
                candidate = candidates[0]
                if candidate.kind == "field" and candidate.meta["command"] in ("title", "author", "date"):
                    candidate = candidate.at_appearance("cover")
                layout.hits.append(Hit(path, candidate, [i]))
                continue
            if kind in ("table_cell", "caption"):
                continue
        # Only prose may extend beyond its locator. A generated heading
        # can share a single glyph with the body of the next paragraph.
        while kind == "text" and end < min(len(source.lines), line + 128):
            following = source.text[slice(*source.bounds(end+1))].strip()
            if not following or re.match(r"\\(?:begin|end|section|chapter)\b", following):
                break
            end += 1
        start = source.lines[line-1] + max(0, block.get("sourceColumn", 1)-1)
        words = []
        for n in range(line, end+1):
            # MathML annotations can contain verbatim TeX. Their braces
            # cannot identify the adjacent inline example in the prose.
            skip_code = kind != "text" and n in source.code
            loc = (path, n, skip_code)
            if loc not in word_cache:
                scan = _prose if skip_code else tokens
                word_cache[loc] = list(scan(source, n))
            words.extend(word_cache[loc])
        if kind == "text":
            # The reader measures MathML separately. A letter in an
            # equation must never consume the same letter in the prose.
            words = [w for w in words if w[2].kind != "equation"]
        rendered = list(TOKEN.finditer(block["text"]))
        pairs = align([fold(t[0]) or t[0] for t in rendered], [w[0] for w in words],
                      sum(w[1].b <= start for w in words))
        for k, j in pairs.items():
            token = rendered[k]
            layout.hits.append(Hit(path, words[j][2], [i, token.start(), token.end()]))
    return layout
