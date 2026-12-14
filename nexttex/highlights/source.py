"""Source structure shared by PDF, HTML, live collaboration and the MCP tools."""
from __future__ import annotations

import bisect
import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

from nexttex.figures import _uncommented

ENV = re.compile(r"\\(begin|end)\s*\{([\w*]+)\}")
# The class supplies the heading's glyphs. Only a standalone invocation
# identifies a whole heading without also claiming inline body text.
PRINTED_HEADINGS = {
    "begin{abstract}": "",  # The document language determines the label.
    "begin{chineseabstract}": "摘要", "begin{englishabstract}": "ABSTRACT",
    "thesisacknowledegment": "致谢", "thesisdecision": "答辩委员会会议决议",
}
PRINTED_HEADING = re.compile(
    r"^[ \t]*(\\(" + "|".join(map(re.escape, PRINTED_HEADINGS)) + r"))[ \t]*$", re.M)
TABLES = {"tabular", "tabular*", "tabularx", "longtable", "array"}
MATH = {"equation", "align", "alignat", "gather", "multline", "displaymath", "math", "eqnarray"}
STRUCTURES = {"table", "figure", "subfigure", "subtable", "tikzpicture", "sidewaystable", "sidewaysfigure"}
TOKEN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff]|[^\W_\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff]+(?:[.’'\-][^\W_\u3400-\u9fff]+)*|[^\s]", re.UNICODE)
RULE = re.compile(r"\s*(?:\\(?:toprule|bottomrule|midrule|hline|endhead|endfirsthead|endfoot|endlastfoot|(?:c?midrule|cline)(?:\([^)]*\))?\{[^}]*\})(?![a-zA-Z])(?:\[[^\]]*\])?\s*)*")
LABEL = re.compile(r"\\label\s*\{([^{}]+)\}")
COMMAND = re.compile(r"\\[a-zA-Z@]+\*?")
HIDE = re.compile(r"\\(?:label|ref|eqref|cite\w*|input|include|bibliography|url|begin|end)\s*(?:\[[^\]]*\])?\{[^{}]*\}")


def fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def plain(text: str) -> str:
    return " ".join(COMMAND.sub("", HIDE.sub("", text)).translate(str.maketrans("", "", "{}$")).split())


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Span:
    a: int
    b: int
    kind: str = "text"
    meta: dict = field(default_factory=dict, compare=False)

    def at_appearance(self, appearance: str) -> Span:
        return Span(self.a, self.b, self.kind, {**self.meta, "appearance": appearance})

    def contains(self, other: Span) -> bool:
        return self.a <= other.a and self.b >= other.b


def group_end(text: str, at: int) -> int:
    opener = text[at:at + 1]
    if opener not in ("{", "["):
        return at
    closer = "}" if opener == "{" else "]"
    depth = 0
    for token in re.finditer(r"\\.|[{}\[\]]", text[at:]):
        if token[0] == opener:
            depth += 1
        if token[0] == closer:
            depth -= 1
            if not depth:
                return at + token.end()
    return at


def skip_group(text: str, at: int) -> int:
    return group_end(text, re.compile(r"\s*").match(text, at).end())


_CODE = re.compile(r"\\(clist|verb\*?|lstinline|mintinline|url|nolinkurl)(?![a-zA-Z@])|\\.|%[^\n]*")
_SPACE = re.compile(r"[ \t]*")


def inline_code(text: str):
    """Yield the complete call and its printed, literal argument.

    Skip comments and escaped backslashes. Once inside a verbatim argument,
    even a percent sign or an apparent environment is ordinary printed text.
    """
    at = 0
    while match := _CODE.search(text, at):
        at = match.end()
        name = match[1]
        if not name:
            continue
        end = text.find("\n", at)
        line = text[at:end if end >= 0 else len(text)]
        verb = name.startswith("verb")
        left = 0
        if not verb:
            left = _SPACE.match(line).end()
            if line[left:left+1] == "[":
                left = _SPACE.match(line, group_end(line, left)).end()
            if name == "mintinline":
                if line[left:left+1] != "{":
                    continue
                left = _SPACE.match(line, group_end(line, left)).end()
        if left >= len(line) or line[left].isspace() or (not verb and line[left] in "}\\%#"):
            continue
        if not verb and line[left] == "{":
            right = group_end(line, left)
        else:
            right = line.find(line[left], left+1) + 1
        if right <= left+1:
            continue
        yield Span(match.start(), at+right), Span(at+left+1, at+right-1)
        at += right


def _rows(text: str, at: int, end: int):
    """Split only at top level, keeping the editor offsets of escaped & and nested arrays."""
    row = []
    depth = 0
    for tok in re.compile(r"\\(?:begin|end)\s*\{\w+\*?\}|\\\\(?:\[[^\]]*\])?|\\tabularnewline|\\.|[{}&]").finditer(text, at, end):
        s = tok[0]
        if s == "{" or s.startswith(r"\begin"):
            depth += 1
        elif s == "}" or s.startswith(r"\end"):
            depth = max(0, depth-1)
        elif not depth and (s == "&" or s.startswith(r"\\") or s == r"\tabularnewline"):
            row.append((at, tok.start()))
            at = tok.end()
            if s != "&":
                yield row
                row = []
    if row or text[at:end].strip():
        yield row + [(at, end)]


def cells(text: str, start: int, end: int, name: str, table: Span):
    if name in ("tabular*", "tabularx"):
        start = skip_group(text, start)
    if text[start:].lstrip().startswith("["):
        start = skip_group(text, start)
    start = skip_group(text, start)
    heads = {}
    ri = 0
    for row in _rows(text, start, end):
        row[0] = (RULE.match(text, *row[0]).end(), row[0][1])
        if len(row) == 1 and not text[slice(*row[0])].strip():
            continue
        ri += 1
        title = plain(text[slice(*row[0])])[:120]
        col = 1
        for a, b in row:
            a = re.compile(r"\s*").match(text, a, b).end()
            b = max(a, a + len(text[a:b].rstrip()))
            multi = re.match(r"\\multicolumn\s*\{(\d{1,4})\}", text[a:b])
            width = max(1, int(multi[1])) if multi else 1
            if ri == 1:
                heads[col] = plain(text[a:b])[:120]
            yield Span(a, b, "table_cell", {**table.meta, "row": title, "column": heads.get(col, ""),
                                            "rowIndex": ri, "columnIndex": col, "colspan": width})
            col += width


# Each displayed language or field can have its own source argument. Retain
# argument boundaries so that editing the Chinese title cannot select its
# translation or a second title printed by the same class.
FIELD = re.compile(
    r"\\(xchapter|x(?:sub)*section|title|author|degree|subject|advisor|date|"
    r"addsymbol|addcommitteemember|addgeneralreviewer|defensedate|defenseloc)"
    r"\*?\s*(?:\[[^\]]*\]\s*)?\{"
)


def fields(clean: str):
    for match in FIELD.finditer(clean):
        name = match[1]
        count = {"advisor": 4, "defensedate": 3, "addcommitteemember": 1,
                 "addgeneralreviewer": 1, "defenseloc": 1, "date": 1}.get(name, 2)
        at = match.end()-1
        for arg in range(1, count+1):
            if clean[at:at+1] != "{":
                break
            end = group_end(clean, at)
            if end == at:
                break
            if end > at+2:
                kind = "heading" if name.startswith("x") else "field"
                yield Span(at+1, end-1, kind, {"command": name, "argument": arg,
                                              "name": plain(clean[at+1:end-1])[:160]})
            at = re.compile(r"[ \t]*").match(clean, end).end()


class Source:
    def __init__(self, text: str):
        self.text = text
        self.sha = digest(text)
        self.lines = [0] + [m.end() for m in re.finditer("\n", text)]
        self.code: dict[int, list[tuple[Span, Span]]] = {}
        chunks = []
        at = 0
        for call, body in inline_code(text):
            self.code.setdefault(self.line(call.a), []).append((call, body))
            # An opaque group keeps its offsets and table cell boundaries.
            chunks.extend((text[at:call.a], "{", " " * (call.b-call.a-2), "}"))
            at = call.b
        clean = _uncommented("".join(chunks) + text[at:])
        self.parts: list[Span] = []
        stack = []
        tables = []
        for m in ENV.finditer(clean):
            name = m[2]
            if m[1] == "begin":
                stack.append(m)
                continue
            if not stack or stack[-1][2] != name:
                continue
            left = stack.pop()
            if name in TABLES:
                tables.append((left, m))
            if name.rstrip("*") in MATH | STRUCTURES or name in TABLES:
                kind = "equation" if name.rstrip("*") in MATH else name.rstrip("*")
                label = LABEL.search(clean, left.end(), m.start())
                meta = {"label": label[1]} if label else {}
                self.parts.append(Span(left.start(), m.end(), kind, meta))
        for left, right in tables:
            table = self.parent(Span(left.start(), right.end()), {"table", "sidewaystable", "subtable"})
            base = table or self.parent(Span(left.start(), right.end()), {left[2].rstrip("*")})
            if base:
                caption = re.search(r"\\caption\s*\{([^{}]+)\}", clean[base.a:base.b])
                if caption:
                    base.meta["caption"] = caption[1][:160]
                self.parts.extend(cells(clean, left.end(), right.start(), left[2], base))
        for m in PRINTED_HEADING.finditer(clean):
            self.parts.append(Span(m.start(1), m.end(1), "heading", {
                "command": m[2], "generated": True, "rendered": PRINTED_HEADINGS[m[2]]}))
        for m in re.finditer(r"\\(subcaption|caption|includegraphics|chapter|(?:sub)*(?:section|paragraph))"
                             r"\*?\s*(?:\[[^\]]*\]\s*)?\{", clean):
            end = group_end(clean, m.end()-1)
            if end > m.end():
                s = Span(m.start(), end)
                p = self.parent(s, {"figure", "table", "subfigure", "sidewaysfigure"})
                kind = {"includegraphics": "image", "caption": "caption", "subcaption": "caption"}.get(m[1], "heading")
                self.parts.append(Span(s.a, s.b, kind, {**(p.meta if p else {}), "name": plain(clean[m.end():end-1])[:120]}))
        for m in re.finditer(r"(?<!\\)\$\$[\s\S]+?(?<!\\)\$\$|(?<!\\)\$[^$\n]+?(?<!\\)\$|\\\[[\s\S]+?\\\]|\\\(.+?\\\)", clean):
            self.parts.append(Span(m.start(), m.end(), "equation"))
        self.parts.extend(fields(clean))
        self.parts.sort(key=lambda s: (s.a, -s.b))
        self.by_line: dict[int, list[Span]] = {}
        for p in self.parts:
            for n in range(self.line(p.a), self.line(p.b)+1):
                self.by_line.setdefault(n, []).append(p)
        self.clean = clean

    def parent(self, span: Span, kinds: set[str]) -> Span | None:
        parts = self.by_line.get(self.line(span.a), ()) if hasattr(self, "by_line") else self.parts
        return min((s for s in parts if s.kind in kinds and s.contains(span)), key=lambda s: s.b-s.a, default=None)

    def inline(self, span: Span) -> bool:
        """An inline formula belongs to the sentence when both are selected."""
        return span.kind == "equation" and (
            self.clean.startswith((r"\(", r"\begin{math}"), span.a) or
            self.clean[span.a] == "$" and not self.clean.startswith("$$", span.a))

    def line(self, pos: int) -> int:
        return bisect.bisect_right(self.lines, pos)

    def bounds(self, n: int) -> tuple[int, int]:
        if n < 1 or n > len(self.lines):
            raise ValueError("Line outside the source")
        return self.lines[n-1], self.lines[n]-1 if n < len(self.lines) else len(self.text)

    def region(self, start: int, end: int, left: int | None = None, right: int | None = None) -> Span:
        if any(type(n) is not int or n < 1 for n in (start, end, left, right) if n is not None):
            raise ValueError("Source positions must be positive integers")
        a, limit = self.bounds(start)
        lo, b = self.bounds(end)
        if left is not None:
            a += left - 1
        if right is not None:
            b = lo + right - 1
        if not (self.lines[start-1] <= a <= limit and lo <= b <= self.bounds(end)[1] and b >= a):
            raise ValueError("Invalid source columns")
        span = Span(a, b)
        exact = next((p for p in self.by_line.get(start, ()) if p.a == a and p.b == b), None)
        return exact or span

    def identity(self, span: Span) -> dict:
        quote = self.text[span.a:span.b]
        repeated = bool(quote and (self.text.find(quote) != span.a or self.text.rfind(quote) != span.a))
        if span.kind == "table_cell":
            repeated = any(p != span and p.kind == span.kind and
                           all(p.meta.get(k) == span.meta.get(k) for k in ("label", "row", "column"))
                           for p in self.parts)
        return {"a": span.a, "b": span.b, "kind": span.kind, "element": span.meta, "sha": self.sha,
                "quote": quote, "repeated": repeated, "before": self.text[max(0, span.a-96):span.a],
                "after": self.text[span.b:span.b+96]}

    def locate(self, anchor: dict, sticky: tuple[int, int] | None = None) -> Span | None:
        found = self._locate(anchor, sticky)
        if found and anchor["element"].get("appearance"):
            return found.at_appearance(anchor["element"]["appearance"])
        return found

    def _locate(self, anchor: dict, sticky: tuple[int, int] | None = None) -> Span | None:
        """Verify identity even for a surviving CRDT position, e.g. columns exchanged in a table."""
        a, b, kind = anchor["a"], anchor["b"], anchor["kind"]
        meta, quote = anchor["element"], anchor["quote"]
        if self.sha == anchor["sha"]:
            return Span(a, b, kind, meta)
        if kind == "gap":
            return self._gap(anchor, sticky)
        if kind not in ("text", "paragraph"):
            candidates = [p for p in self.parts if p.kind == kind]
            if meta.get("command"):
                candidates = [p for p in candidates if p.meta.get("command") == meta["command"]
                              and p.meta.get("argument") == meta.get("argument")]
                if kind == "field" and len(candidates) == 1 and meta["command"] in (
                        "title", "author", "subject", "degree", "advisor", "date", "defenseloc", "defensedate"):
                    return candidates[0]
            if meta.get("label"):
                candidates = [p for p in candidates if p.meta.get("label") == meta["label"]]
                if not candidates:
                    return None
            if kind == "table_cell":
                table_cells = candidates
                for key in ("row", "column"):
                    if meta.get(key):
                        candidates = [p for p in candidates if p.meta.get(key) == meta[key]]
                if len(candidates) == 1 and not anchor.get("repeated") and (
                        meta.get("label") or meta.get("row") and meta.get("column")):
                    return candidates[0]
                if not candidates:
                    # Editing a heading changes the identity of that row or
                    # column. Accept its old slot only when both surrounding
                    # boundaries survived, or the live text still occupies it.
                    same_slot = [p for p in table_cells if
                                 (p.meta["rowIndex"], p.meta["columnIndex"]) ==
                                 (meta["rowIndex"], meta["columnIndex"])]
                    verified = []
                    for p in same_slot:
                        before, after = anchor["before"][-16:], anchor["after"][:16]
                        neighbours = (before and after and self.text[:p.a].endswith(before)
                                      and self.text.startswith(after, p.b))
                        if neighbours or (sticky == (p.a, p.b) and self.text[p.a:p.b] == quote):
                            verified.append(p)
                    return verified[0] if len(verified) == 1 else None
            elif len(candidates) == 1 and meta.get("label"):
                return candidates[0]
            if sticky:
                held = [p for p in candidates if p.contains(Span(*sticky)) and sticky[0] < sticky[1]]
                if len(held) == 1:
                    return held[0]
            if kind != "table_cell" and meta.get("name"):
                named = [p for p in candidates if p.meta.get("name") == meta["name"]]
                if len(named) == 1:
                    return named[0]
            exact = [p for p in candidates if self.text[p.a:p.b] == quote]
            if anchor.get("repeated"):
                exact = [p for p in exact if self._context(anchor, p.a, p.b) >= 16]
            if len(exact) == 1:
                return exact[0]
            # A complete replacement can collapse both relative positions.
            # An unchanged pair of neighbours can still identify an unlabelled element.
            near = [p for p in candidates if self._context(anchor, p.a, p.b) >= 24]
            return near[0] if len(near) == 1 else None
        if not quote:
            return None
        current = self.text[slice(*sticky)] if sticky and sticky[1] > sticky[0] else ""
        if sticky and current == quote:
            return Span(*sticky, kind, meta)
        # A long-lived relative position can include unrelated paragraphs
        # after a rewrite. Two surviving neighbours outweigh a partial quote.
        before, after = anchor["before"][-40:], anchor["after"][:40]
        if before and after and self.text.count(before) == self.text.count(after) == 1:
            start = self.text.index(before)+len(before)
            stop = self.text.index(after)
            if start == stop or (start < stop and not self.text[start:stop].strip()):
                return None
            if start < stop and stop-start <= max(len(quote)*3, 80) and quote not in self.text[start:stop]:
                return self._replacement(anchor, start, stop)
        if (sticky and len(current) >= len(quote)*.45 and
                (current[:8] == quote[:8] or current[-8:] == quote[-8:])):
            return self._replacement(anchor, *sticky)
        best = None
        tied = False
        for match in re.finditer(re.escape(quote), self.text):
            score = self._context(anchor, match.start(), match.end())
            if best is None or score > best[0]:
                best = (score, match.start(), match.end())
                tied = False
            elif score == best[0]:
                tied = True
        if not best or tied:
            return None
        if anchor.get("repeated") and best[0] < min(12, len(before) + len(after)):
            return None
        return Span(best[1], best[2], kind, meta)

    def _replacement(self, anchor, start, stop):
        """A replace operation may also insert a paragraph beside the selection."""
        quote = anchor["quote"]
        current = self.text[start:stop]
        boundary = re.compile(r"\\par\b\s*|\n[ \t]*\n\s*")
        if current != quote and not boundary.search(quote) and boundary.search(current):
            # Look for one paragraph with a surviving long prefix or suffix.
            # Never trim a genuine multi-paragraph rewrite on weak evidence.
            length = max(8, len(quote)//2)
            candidates = []
            at = start
            for end in [*boundary.finditer(self.text, start, stop), None]:
                right = end.start() if end else stop
                part = self.text[at:right].strip()
                if part and (part.startswith(quote[:length]) or part.endswith(quote[-length:])):
                    left = self.text.index(part, at, right)
                    candidates.append((left, left+len(part)))
                if end:
                    at = end.end()
            if len(candidates) == 1:
                start, stop = candidates[0]
        return Span(start, stop, anchor["kind"], anchor["element"])

    def _context(self, anchor, a, b):
        score = 0
        for old, new in ((anchor["before"][::-1], self.text[max(0, a-96):a][::-1]),
                         (anchor["after"], self.text[b:b+96])):
            for x, y in zip(old, new):
                if x != y:
                    break
                score += 1
        return score

    def _gap(self, anchor, sticky):
        if sticky and sticky[0] == sticky[1]:
            return Span(sticky[0], sticky[0], "gap", anchor["element"])
        points = set()
        for side in ("before", "after"):
            s = anchor[side][-48:] if side == "before" else anchor[side][:48]
            if s and self.text.count(s) == 1:
                points.add(self.text.index(s) + (len(s) if side == "before" else 0))
        if len(points) == 1:
            at = points.pop()
            return Span(at, at, "gap", anchor["element"])
        return None


@lru_cache(maxsize=32)
def source_index(text: str) -> Source:
    return Source(text)
