"""Find physical pages of source landmarks in one immutable, complete TeX build."""

from __future__ import annotations

import bisect
import gzip
import hashlib
import posixpath
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader

from . import auxlabels, figures, submit
from .symbols import _balanced


INCLUDE = re.compile(
    r"\\(?:input|include|subfile)(?![A-Za-z@])\s*(?:\{([^{}]+)\}|([^\s%{}\\]+))"
    r"|\\(?:subimport|import|subimportfrom)\s*\{([^{}]*)\}\s*\{([^{}]+)\}"
)
HEADING = re.compile(r"\\(?:part|chapter|section|subsection|subsubsection|paragraph)\*?\s*(?:\[[^\]]*\]\s*)?(?=\{)")
CAPTION = re.compile(r"\\caption\*?\s*(?:\[[^\]]*\]\s*)?(?=\{)")
HEADINGS = ("heading", "appendixHeading", "referenceHeading")
APPENDIX = re.compile(r"\\appendix(?![A-Za-z@])|\\begin\s*\{appendices\}")
APPENDICES_ENV = re.compile(r"\\(begin|end)\s*\{appendices\}")
BIB = re.compile(r"\\(?:bibliography(?![A-Za-z@])\s*\{[^{}]*\}|printbibliography(?![A-Za-z@])"
                 r"(?:\s*\[[^\]]*\])?|begin\s*\{thebibliography\})")
BIB_END = re.compile(r"\\end\s*\{thebibliography\}")
REF_TITLES = ("References", "Bibliography", "Works Cited", "Literature Cited", "参考文献", "參考文獻")
VERBATIM = re.compile(
    r"\\begin\s*\{(verbatim\*?|Verbatim\*?|lstlisting|minted|comment|filecontents\*?)\}.*?\\end\s*\{\1\}"
    r"|\\verb\*?(?![A-Za-z@])([^\sA-Za-z]).*?\2", re.S
)
DEFINITION = re.compile(r"\\(?:newcommand|renewcommand|providecommand|DeclareRobustCommand)\*?\s*"
                        r"(?:\{\\[^{}]+\}|\\[A-Za-z@]+)\s*(?:\[[^\]]*\]\s*){0,2}(?=\{)"
                        r"|\\(?:def|gdef|edef|xdef)\s*\\[A-Za-z@]+[^{\n]*(?=\{)")
METADATA = re.compile(r"\\(addcontentsline|addtocontents|markboth|markright|pdfbookmark)\s*(?:\[[^\]]*\]\s*)?(?=\{)")


def _blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def _active_branches(text: str, dynamic_flags: set[str]) -> str:
    """Hide statically disabled TeX branches, retaining the editor's source coordinates."""
    tokens = re.compile(r"\\newif\s*\\if([A-Za-z@]+)|\\(ifdefined)\s*\\[A-Za-z@]+|\\([A-Za-z@]+)|\\.|[{}]")
    flags: dict[str, bool | None] = {}
    stack: list[tuple[bool, bool | None]] = []
    active = True
    groups = 0
    parts = []
    end = 0
    for token in tokens.finditer(text):
        name = token[2] or token[3] or ""
        if token[1]:
            if active:
                flags[token[1]] = None if token[1] in dynamic_flags or groups or any(t is None for _, t in stack) else False
        elif name.startswith("if") and (name[2:] in flags or name in (
                "if", "iftrue", "iffalse", "ifcat", "ifnum", "ifdim", "ifodd", "ifvmode", "ifhmode", "ifmmode",
                "ifinner", "ifvoid", "ifhbox", "ifvbox", "ifx", "ifeof", "ifcase", "ifdefined", "ifcsname", "iffontchar")):
            # User-defined and engine conditionals of unknown value remain in
            # the source. The printed evidence for a boundary must stay inside
            # that branch. Registered LaTeX boolean switches default to false.
            value = {"iftrue": True, "iffalse": False}.get(name, flags.get(name[2:]))
            parts.extend((text[end:token.start()] if active else _blank(text[end:token.start()]),
                          token[0] if active and value is None else _blank(token[0])))
            end = token.end()
            stack.append((active, value))
            active = active and value is not False
        elif name in ("else", "fi", "or") and stack:
            outer, test = stack[-1]
            parts.extend((text[end:token.start()] if active else _blank(text[end:token.start()]),
                          token[0] if outer and test is None else _blank(token[0])))
            end = token.end()
            if name == "fi":
                stack.pop()
                active = outer
            elif name == "else":
                active = outer and test is not True
        elif active and name.endswith(("true", "false")):
            flag = name.removesuffix("true") if name.endswith("true") else name.removesuffix("false")
            if flag in flags:
                uncertain = flag in dynamic_flags or groups or any(test is None for _, test in stack)
                flags[flag] = None if uncertain else name.endswith("true")
        elif active and (token[0] == "{" or name in ("begingroup", "bgroup")):
            groups += 1
        elif active and (token[0] == "}" or name in ("endgroup", "egroup")):
            groups = max(0, groups-1)
        elif active and name in ("input", "include", "subfile", "import", "subimport", "usepackage"):
            # An input may reassign a switch in the caller's scope.
            flags = dict.fromkeys(flags)
    parts.append(text[end:] if active else _blank(text[end:]))
    return "".join(parts)


def _clean(text: str) -> str:
    # Positions must continue to address the original editor lines.
    text = VERBATIM.sub(lambda m: _blank(m[0]), text)
    text = figures._uncommented(text)
    for m in reversed(list(METADATA.finditer(text))):
        stop = m.end()
        for _ in range({"addcontentsline": 3, "addtocontents": 2, "markboth": 2, "markright": 1, "pdfbookmark": 2}[m[1]]):
            while stop < len(text) and text[stop].isspace():
                stop += 1
            if stop >= len(text) or text[stop] != "{":
                break
            stop += len(_balanced(text, stop, limit=len(text))) + 2
        text = text[:m.start()] + _blank(text[m.start():stop]) + text[stop:]
    pieces = []
    end = 0
    dynamic_flags = set()
    for match in DEFINITION.finditer(text):
        if match.start() < end:
            continue
        stop = min(len(text), match.end() + len(_balanced(text, match.end(), limit=len(text))) + 2)
        dynamic_flags.update(re.findall(r"\\([A-Za-z@]+?)(?:true|false)(?![A-Za-z@])", text[match.end():stop]))
        pieces.extend((text[end:match.start()], _blank(text[match.start():stop])))
        end = stop
    return _active_branches("".join(pieces) + text[end:], dynamic_flags)


@dataclass(frozen=True)
class _Line:
    file: str
    number: int
    text: str


class _Source:
    def __init__(self, sources: dict[str, str], main: str, inputs: set[str]):
        self.lines: list[_Line] = []
        clean = {f: _clean(s) for f, s in sources.items() if f.lower().endswith((".tex", ".ltx"))}
        self.incomplete = False
        self.bibnames = list(REF_TITLES)

        def walk(name: str, stack: tuple[str, ...]) -> None:
            if name in stack or len(stack) > 64 or len(self.lines) > 300_000:
                self.incomplete = True
                return
            text = clean[name]
            start = 0
            begin = re.search(r"\\begin\s*\{document\}", text)
            if begin:
                for m in re.finditer(r"\\(?:re)?newcommand\s*\{?\\(?:refname|bibname)\}?\s*\{([^{}]+)\}", sources[name][:begin.start()]):
                    self.bibnames.append(m[1])
                start = begin.end()
            end = re.search(r"\\end\s*\{document\}|\\endinput\b", text[start:])
            limit = start + end.start() if end else len(text)
            at, lineno = start, text.count("\n", 0, start) + 1

            def add(segment: str, first: int) -> None:
                self.lines.extend(_Line(name, first + i, raw) for i, raw in enumerate(segment.split("\n")) if raw.strip())

            for inc in INCLUDE.finditer(text, start, limit):
                add(text[at:inc.start()], lineno)
                arg = (inc[1] or inc[2] or (inc[3] + inc[4])).strip()
                # TeX runs beside the main document. import/subimport may also
                # resolve beside the including file; the recorder disambiguates.
                bases = (Path(name).parent, Path(main).parent, Path()) if inc[3] is not None else (
                    Path(main).parent, Path(name).parent, Path())
                names = (arg,) if Path(arg).suffix else (arg, arg + ".tex", arg + ".ltx")
                children = [posixpath.normpath(str(base / ref)) for base in bases for ref in names]
                possible = [p for p in children if p in clean]
                child = next((p for p in possible if p in inputs), possible[0] if possible else None)
                if child and (not inputs or child in inputs):
                    walk(child, (*stack, name))
                elif not child:
                    self.incomplete = True
                lineno += text.count("\n", at, inc.end())
                at = inc.end()
            add(text[at:limit], lineno)

        if main in clean:
            walk(main, ())
        else:
            self.incomplete = True
        self.text = "\n".join(row.text for row in self.lines)
        self.offsets = [0]
        for row in self.lines:
            self.offsets.append(self.offsets[-1] + len(row.text) + 1)

    def index(self, offset: int) -> int:
        return min(len(self.lines) - 1, bisect.bisect_right(self.offsets, offset) - 1)


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def _words(tex: str) -> str:
    tex = re.sub(r"\\(?:label|(?:eq|page)?ref|cite\w*|includegraphics)\*?\s*(?:\[[^\]]*\]\s*)?\{[^{}]*\}", "", tex)
    tex = re.sub(r"\\(?:begin|end)\s*\{[^{}]*\}|\\[A-Za-z@]+\*?", " ", tex)
    return _fold(tex)


@dataclass(frozen=True)
class _PageLine:
    text: str
    top: float
    bottom: float
    left: float


def _pages(pdf: Path) -> list[list[_PageLine]]:
    bbox = submit._run(["pdftotext", "-bbox-layout", "-enc", "UTF-8", str(pdf), "-"])
    if not bbox:
        return []
    try:
        root = ET.fromstring(bbox)
    except ET.ParseError:
        return []
    result = []
    for page in root.findall(".//{*}page"):
        lines = []
        for line in page.findall(".//{*}line"):
            value = _fold(" ".join(w.text or "" for w in line.findall("{*}word")))
            if value:
                lines.append(_PageLine(value, float(line.get("yMin", 0)), float(line.get("yMax", 0)),
                                       float(line.get("xMin", 0))))
        result.append(lines)
    return result


class _Sync:
    """Read exact emitted records, never the CLI's closest line for an unprinted command."""
    def __init__(self, path: Path | None, project: Path, main: str, sources: dict, shadow: str | None, total: int):
        self.points: dict[tuple[str, int], dict[int, set[float]]] = defaultdict(lambda: defaultdict(set))
        self.inputs: set[str] = set()
        self.bbl: set[int] = set()
        if not path or not path.is_file():
            return
        tags: dict[int, str] = {}
        base = project / Path(main).parent
        unit = magnification = 1.0
        page = 0
        try:
            op = gzip.open if path.suffix == ".gz" else open
            with op(path, "rt", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    if line.startswith("Input:"):
                        _, number, raw = line.rstrip("\r\n").split(":", 2)
                        file = Path(raw)
                        absolute = Path(posixpath.normpath(str(file if file.is_absolute() else base / file)))
                        if shadow and absolute == Path(shadow):
                            name = main
                        elif file.suffix == ".bbl":
                            name = ".bbl"
                        elif absolute.is_relative_to(project):
                            name = absolute.relative_to(project).as_posix()
                        else:
                            continue
                        if name in sources or name == ".bbl":
                            tags[int(number)] = name
                            self.inputs.add(name)
                    elif line.startswith("Unit:"):
                        unit = float(line.split(":", 1)[1])
                    elif line.startswith("Magnification:"):
                        magnification = float(line.split(":", 1)[1]) / 1000
                    elif line.startswith("{") and line[1:].strip().isdigit():
                        page = int(line[1:])
                    elif line.startswith("}"):
                        page = 0
                    elif 1 <= page <= total and line.startswith(("x", "h", "(")):
                        record = re.match(r"[xh(](\d+),(\d+)(?:,\d+)?:-?\d+,(-?\d+)(?::(-?\d+),(-?\d+))?", line)
                        if not record:
                            continue
                        name = tags.get(int(record[1]))
                        if not name:
                            continue
                        if line[0] == "(" and not (int(record[4] or 0) > 0 and int(record[5] or 0) > 0):
                            continue
                        if name == ".bbl":
                            self.bbl.add(page)
                        else:
                            y = round(int(record[3]) * unit * magnification / 65781.76, 1)
                            self.points[name, int(record[2])][page].add(y)
        except (OSError, EOFError, ValueError):
            self.points.clear()
            self.inputs.clear()
            self.bbl.clear()


@dataclass(frozen=True)
class _Mark:
    offset: int
    end: int
    kind: str
    title: str


def _marks(source: _Source) -> list[_Mark]:
    text = source.text
    marks = [_Mark(m.start(), m.end(), "appendix", "Appendix") for m in APPENDIX.finditer(text)]
    for m in BIB.finditer(text):
        title = re.search(r"\btitle\s*=\s*\{([^{}]+)\}", m[0])
        marks.append(_Mark(m.start(), m.end(), "bibliography", title[1] if title else "References"))
    for m in HEADING.finditer(text):
        raw = _balanced(text, m.end(), limit=len(text))
        title = figures._plain(raw).strip()
        kind = "heading"
        if _fold(title) in {_fold(t) for t in source.bibnames}:
            kind = "referenceHeading"
        elif re.fullmatch(r"(?:appendix|appendices|附[录錄])(?:\s+[A-Z\d]+[.:：]?(?:\s.*)?)?", title, re.I):
            kind = "appendixHeading"
        marks.append(_Mark(m.start(), m.end() + len(raw) + 2, kind, title))
    for m in CAPTION.finditer(text):
        raw = _balanced(text, m.end(), limit=len(text))
        marks.append(_Mark(m.start(), m.end() + len(raw) + 2, "caption", figures._plain(raw).strip()))
    return sorted(marks, key=lambda m: m.offset)


@dataclass(frozen=True)
class _Destination:
    name: str
    page: int


def _labels(aux: str, destinations: dict[str, int]) -> dict[str, _Destination]:
    result = {}
    for match in auxlabels.NEWLABEL.finditer(aux):
        fields = auxlabels._groups(aux, match.end() - 1)
        if len(fields) >= 4 and fields[3] in destinations:
            result[match[1]] = _Destination(fields[3], destinations[fields[3]])
    return result


LABEL = re.compile(r"\\label\s*\{([^{}]+)\}")
ADMIN = re.compile(r"\\(?:addcontentsline|addtocontents|markboth|markright|bibliographystyle|nocite|"
                   r"pagenumbering|setcounter|setlength|pagestyle|thispagestyle|vspace|hspace|"
                   r"label|input|printbibliography|bibliography)\b")


class Analysis:
    def __init__(self, source: _Source, pages: list[list[_PageLine]], total: int, sync: _Sync, labels: dict[str, _Destination]):
        self.source, self.pages, self.total = source, pages, total
        self.sync, self.labels = sync, labels
        self.marks = _marks(source)
        self.appendix_scopes = {}
        opens = []
        for env in APPENDICES_ENV.finditer(source.text):
            if env[1] == "begin":
                opens.append(env.start())
            elif opens:
                self.appendix_scopes[opens.pop()] = env.end()
        self.page_text = ["".join(line.text for line in lines) for lines in pages]
        self.label_positions: dict[str, list[re.Match]] = defaultdict(list)
        for match in LABEL.finditer(source.text):
            self.label_positions[match[1]].append(match)

    def _sync_at(self, offset: int) -> dict[int, set[float]]:
        row = self.source.lines[self.source.index(offset)]
        return self.sync.points.get((row.file, row.number), {})

    def _text_hits(self, probe: str, heading: bool) -> dict[int, list[int]]:
        key = _fold(probe)
        if not key:
            return {}
        result = {}
        for i, lines in enumerate(self.pages):
            if key not in self.page_text[i]:
                continue
            hits = []
            for j, first in enumerate(lines):
                if heading:
                    # Number, letter or chapter prefix before the title is normal. A
                    # trailing printed page number is typical of a contents entry.
                    joined = first.text
                    for line in lines[j:j+5]:
                        if line is not first:
                            joined += line.text
                        if joined.endswith(key):
                            prefix = joined[:-len(key)]
                            number = r"(?:[a-z]?\d+|[ivxlcdm]+|[a-z]|[一二三四五六七八九十]+[章節节]?)"
                            if not prefix or re.fullmatch(r"(?:chapter|appendix|part|section|第)?" + number, prefix):
                                hits.append(j)
                            break
                        if len(joined) >= len(key) + 12:
                            break
                elif key in first.text or (key in "".join(line.text for line in lines[j:j+8])
                                           and key[:min(len(key), 5)] in first.text):
                    hits.append(j)
            if hits:
                result[i+1] = hits
        return result

    def _resolve(self, mark: _Mark) -> tuple[list[tuple[int, int | None]], str]:
        sync = self._sync_at(mark.offset)
        title = mark.title
        heading = mark.kind in (*HEADINGS, "bibliography")
        probes = [title]
        if mark.kind == "bibliography" and title == "References":
            probes = self.source.bibnames
        hits: dict[int, list[int]] = defaultdict(list)
        for probe in dict.fromkeys(probes):
            for page, indices in self._text_hits(probe, heading).items():
                hits[page].extend(indices)
        if not hits:
            return [], "noPrintedMatch"
        # Match the PDF glyph line to an *exact* source record when possible.
        nearby = []
        for page, indices in hits.items():
            coords = sync.get(page, ())
            for j in indices:
                line = self.pages[page-1][j]
                if any(line.top - 8 <= y <= line.bottom + 8 for y in coords):
                    nearby.append((page, j))
        if nearby:
            return sorted(set(nearby)), "sourceAndPdf"
        common = hits.keys() & sync.keys()
        if mark.kind == "bibliography" and self.sync.bbl:
            common = (common or hits.keys()) & self.sync.bbl
        chosen = common or hits.keys()
        # A duplicate title in the source must not be independently attributed to
        # an occurrence with no rendered source evidence.
        if not common and mark.kind in ("heading", "appendixHeading", "referenceHeading"):
            if sum(m.title == mark.title for m in self.marks if m.kind in ("heading", "appendixHeading", "referenceHeading")) > 1:
                return [], "repeatedSource"
        return sorted({(p, j) for p in chosen for j in hits[p]}), "sourceAndPdf" if common else "printedText"

    def _label(self, mark: _Mark) -> tuple[list[tuple[int, int | None]], str, int]:
        text = self.source.text
        anchor = self.labels.get(mark.title) if len(self.label_positions[mark.title]) == 1 else None
        dest = anchor.page if anchor else None
        # Hyperref's destination names the last refstepcounter, which may be
        # pages before an independently placed label. Trust it on its own only
        # for a directly attached numbered heading/caption.
        prior = next((m for m in reversed(self.marks) if m.end <= mark.offset and m.kind in (*HEADINGS, "caption")), None)
        if prior and not LABEL.sub("", text[prior.end:mark.offset]).strip():
            hits, evidence = self._resolve(prior)
            same = [hit for hit in hits if hit[0] == dest]
            if same or hits:
                return same or hits, evidence, prior.offset
            command = re.match(r"\\([A-Za-z@]+)(\*?)", text[prior.offset:prior.end])
            kinds = ("figure.", "table.") if prior.kind == "caption" else (command[1] + ".", "appendix.")
            if anchor and not command[2] and anchor.name.startswith(kinds):
                return [(dest, None)], "destination", prior.offset

        if anchor:
            # A numbered equation is a single unbreakable math display. A
            # standalone label inside it can safely use its equation anchor.
            if anchor.name.startswith(("equation.", "AMS.")):
                eq = list(re.finditer(r"\\(begin|end)\s*\{equation\}", text[:mark.offset]))
                if eq and eq[-1][1] == "begin":
                    return [(dest, None)], "destination", eq[-1].start()
            explicit = re.search(r"\\(?:phantomsection|refstepcounter\s*\{([^{}]+)\})\s*$", text[:mark.offset])
            if explicit and (not explicit[1] or anchor.name.startswith(explicit[1] + ".")):
                return [(dest, None)], "destination", explicit.start()

        idx = self.source.index(mark.offset)
        row = self.source.lines[idx]
        base = self.source.offsets[idx]
        left, right = row.text[:mark.offset-base], row.text[mark.end-base:]
        # A label embedded in a sentence is evidenced by that sentence's
        # source location and glyphs. Avoid combining different output items.
        for adjacent in (left, right):
            if adjacent.strip() and not re.search(r"\\(?:newpage|clear(?:double)?page|pagebreak)\b", adjacent):
                words = _words(adjacent)
                if len(words) >= 4:
                    hits, evidence = self._resolve(_Mark(mark.offset, mark.end, "text", words))
                    if hits:
                        return hits, evidence, mark.offset

        # An isolated label immediately before printed material can be joined
        # to it after an explicit break, or when the adjoining source agrees
        # on the physical page. Never cross another layout command to do so.
        after = next((m for m in self.marks if m.offset >= mark.end and m.kind in HEADINGS), None)
        if after and not LABEL.sub("", text[mark.end:after.offset]).strip():
            target = after
        elif idx + 1 < len(self.source.lines) and not right.strip():
            upcoming = self.source.lines[idx+1].text
            words = _words(upcoming)
            next_offset = self.source.offsets[idx+1]
            target = (_Mark(next_offset, next_offset + len(upcoming), "text", words)
                      if not upcoming.lstrip().startswith("\\") and len(words) >= 4 else None)
        else:
            target = None
        if target:
            hits, evidence = self._resolve(target)
            before = text[:mark.offset].rstrip()
            if re.search(r"\\(?:newpage|clear(?:double)?page|pagebreak(?:\s*\[4\])?)$", before):
                return hits, evidence, mark.offset
            confirmed = [h for h in hits if h[0] in self._sync_at(mark.offset) or h[0] == dest]
            if confirmed:
                return confirmed, evidence, mark.offset
        return [], "unconfirmedLabel", mark.offset

    def _next_print(self, start: int, stop: int) -> _Mark | None:
        """First substantive item after a declaration, following inputs in TeX order."""
        text = self.source.text
        headings = [m for m in self.marks if start <= m.offset < stop and m.kind in ("heading", "appendixHeading", "referenceHeading")]
        limit = headings[0].offset if headings else stop
        for index in range(self.source.index(start), len(self.source.lines)):
            line = self.source.lines[index]
            base = self.source.offsets[index]
            a, b = max(0, start-base), min(len(line.text), limit-base)
            if b <= a and base >= limit:
                break
            fragment = line.text[a:b].strip()
            if not fragment or ADMIN.match(fragment):
                continue
            words = _words(fragment)
            if len(words) >= 4 and any(words in p for p in self.page_text):
                return _Mark(max(start, base+a), min(base+b, limit), "text", words)
        return headings[0] if headings else None

    def _shared(self, before: int, page: int, index: int | None) -> bool | None:
        for n in range(self.source.index(before), -1, -1):
            row = self.source.lines[n]
            raw = row.text[:max(0, before-self.source.offsets[n])].strip()
            if not raw or ADMIN.match(raw):
                continue
            printed = _words(raw)
            points = self.sync.points.get((row.file, row.number), {})
            if re.search(r"\\includegraphics\b", raw) and page in points:
                return True
            if len(printed) >= 4 and page <= len(self.page_text) and printed in self.page_text[page-1]:
                if page in points or sum(printed in p for p in self.page_text) == 1:
                    return True
        if index is None:
            return None
        rows = self.pages[page-1]
        upper = min(line.top for line in rows)
        for prior in rows[:index]:
            # Furniture before an otherwise top-of-page heading: folio, running
            # head or an automatically inserted "Appendix A"/"Chapter 1" line.
            if re.fullmatch(r"[0-9ivxlcdm]+|(?:appendix|chapter|part)[a-z0-9]+", prior.text):
                continue
            if abs(prior.top - rows[index].top) <= 3 and re.fullmatch(r"[a-z]", prior.text):
                continue
            if prior.top < upper + 4 and any(
                re.fullmatch(r"\d+|[ivxlcdm]+", line.text) and abs(line.top-prior.top) < 4
                and abs(line.left-prior.left) > 80 for line in rows
            ):
                continue  # A running header paired with its folio in the top band.
            if any(prior.text == line.text and abs(prior.top-line.top) < 4
                   for p, rows in enumerate(self.pages, 1) if p != page for line in rows):
                continue
            return None
        return False

    def _body_floats(self, before: int) -> set[int]:
        """An earlier figure/table can ship after the references or an appendix heading."""
        pages = set()
        for env in re.finditer(r"\\begin\s*\{(figure\*?|table\*?|sidewaysfigure|sidewaystable)\}(.*?)"
                               r"\\end\s*\{\1\}", self.source.text[:before], re.S):
            named = set()
            for label in LABEL.finditer(self.source.text, env.start(2), env.end(2)):
                hits, _, _ = self._label(_Mark(label.start(), label.end(), "label", label[1]))
                named.update(page for page, _ in hits)
            if named:
                pages.update(named)
                continue
            cap = re.search(r"\\caption\*?\s*(?:\[[^\]]*\]\s*)?(?=\{)", env[2])
            if cap:
                title = figures._plain(_balanced(env[2], cap.end(), limit=len(env[2])))
                matches = set(self._text_hits(title, False))
                source_pages = set()
                for line in self.source.lines[self.source.index(env.start()):self.source.index(env.end()-1)+1]:
                    source_pages.update(self.sync.points.get((line.file, line.number), {}))
                certain = matches & source_pages
                if len(certain) == 1 or len(matches) == 1:
                    pages.update(certain or matches)
        return pages

    def _candidates(self, mark: _Mark) -> list[dict]:
        printed = mark
        before = mark.offset
        if mark.kind == "appendix":
            stop = self.appendix_scopes.get(mark.offset, len(self.source.text))
            branch = re.search(r"\\(?:else|or|fi)\b", self.source.text[mark.end:stop])
            if branch:
                stop = mark.end + branch.start()
            printed = self._next_print(mark.end, stop)
        if mark.kind == "label":
            positions, evidence, before = self._label(mark)
        else:
            positions, evidence = self._resolve(printed) if printed else ([], "noPrintedMatch")
        row = self.source.lines[self.source.index(mark.offset)]
        by_page: dict[int | None, int | None] = {}
        for page, index in positions:
            if page not in by_page or (index is not None and (by_page[page] is None or index < by_page[page])):
                by_page[page] = index
        result = []
        for page, index in (by_page or {None: None}).items():
            shared = self._shared(before, page, index) if page is not None else None
            key = hashlib.sha256(f"{row.file}\0{row.number}\0{mark.offset}\0{page}".encode()).hexdigest()[:20]
            result.append({"key": key, "file": row.file, "line": row.number, "page": page, "shared": shared,
                           "sourceOrder": mark.offset,
                           "title": mark.title, "evidence": evidence,
                           "lastBodyPage": (page if shared else max(0, page-1)) if shared is not None else None})
        return result

    def locate(self, marker: str) -> dict:
        marker = marker.strip()
        if marker == "/appendix":
            marker = r"\appendix"
        text = self.source.text
        if not marker or not text:
            return {"status": "unresolved", "candidates": []}
        label = LABEL.fullmatch(marker)
        key = label[1] if label else marker
        if key in self.label_positions:
            matches = [_Mark(m.start(), m.end(), "label", key) for m in self.label_positions[key]]
        else:
            words = re.split(r"\s+", marker)
            pattern = r"\s+".join(re.escape(w) for w in words)
            if re.fullmatch(r"\\[A-Za-z@]+", marker):
                pattern += r"(?![A-Za-z@])"
            matches = []
            for m in re.finditer(pattern, text):
                special = next((x for x in self.marks if x.offset <= m.start() < x.end), None)
                matches.append(special or _Mark(m.start(), m.end(), "text", _words(m[0])))
        return self._locations(matches)

    def locate_preset(self, kind: str) -> dict:
        """Use the frozen paper's parsed landmarks, including translated headings."""
        if kind == "references":
            matches = [m for m in self.marks if m.kind in ("bibliography", "referenceHeading")]
        else:
            commands = [m for m in self.marks if m.kind == "appendix"]
            # An appendix command and its immediately following printed appendix
            # heading are the same boundary with the same physical evidence.
            printed = {self._next_print(m.end, self.appendix_scopes.get(m.offset, len(self.source.text)))
                       for m in commands}
            matches = [m for m in self.marks if m.kind == "appendix" or m.kind == "appendixHeading" and m not in printed]
        return self._locations(matches)

    def _locations(self, matches) -> dict:
        candidates = [candidate for match in matches for candidate in self._candidates(match)]
        status = ("choose" if len(candidates) > 1 else "found"
                  if candidates and candidates[0]["page"] is not None else "unresolved")
        return {"status": status, "candidates": candidates}

    def body(self) -> dict:
        text = self.source.text
        tail = len(text)
        chosen = None
        unclear_tail = False
        reset = list(re.finditer(r"\\mainmatter\b", text))
        # Material inside a closed appendices environment is one local unit:
        # a heading or bibliography inside it cannot terminate the whole paper.
        scopes = self.appendix_scopes
        marks = [m for m in self.marks if not any(start < m.offset < end for start, end in scopes.items())]
        for mark in marks:
            if (mark.kind in ("appendix", "appendixHeading") and mark.offset not in scopes
                    and (not reset or mark.offset > reset[-1].start())):
                chosen, tail = mark, mark.offset
                break
        for mark in reversed(marks):
            if mark.offset >= tail or (mark.kind not in ("bibliography", "referenceHeading") and mark.offset not in scopes):
                continue
            if mark.kind == "referenceHeading":
                if any(m.kind == "heading" and mark.end <= m.offset < tail for m in marks):
                    break
            else:
                end = scopes.get(mark.offset, mark.end)
                if text[mark.offset:mark.end].endswith("{thebibliography}"):
                    closing = BIB_END.search(text, end, tail)
                    if not closing:
                        continue
                    end = closing.end()
                if self._next_print(end, tail):
                    break  # A local appendix or bibliography followed by regular text.
                if mark.offset in scopes:
                    rest = re.sub(r"\\(?:newpage|clear(?:double)?page|pagebreak|par)\b(?:\s*\[\d\])?", "", text[end:tail])
                    if LABEL.sub("", rest).strip():
                        # A display, graphic, or custom macro after a local
                        # appendix may resume the paper without searchable text.
                        unclear_tail = True
                        break
            chosen, tail = mark, mark.offset
        if not chosen:
            ambiguous = self.source.incomplete or unclear_tail or not self.total
            return {"total": self.total, "lastBodyPage": None if ambiguous else self.total,
                    "basis": "ambiguous" if ambiguous else "entire", "candidates": []}
        candidates = self._candidates(chosen)
        last = candidates[0]["lastBodyPage"] if len(candidates) == 1 else None
        if last is not None:
            last = max((last, *self._body_floats(chosen.offset)))
            candidates[0]["lastBodyPage"] = last
        return {"total": self.total, "lastBodyPage": last, "basis": "boundary" if last is not None else "ambiguous",
                "candidates": candidates}


def analyze(pdf: Path, document: str, sources: dict[str, str], *, project_root: Path,
            synctex: Path | None = None, aux: str = "", shadow: str | None = None) -> Analysis:
    """All arguments belong to one full build. No editor file is read here."""
    with pdf.open("rb") as stream:
        reader = PdfReader(stream)
        total = len(reader.pages)
        destinations = {}
        for name, target in reader.named_destinations.items():
            number = reader.get_destination_page_number(target)
            if number is not None and 0 <= number < total:
                destinations[name] = number + 1
    pages = _pages(pdf)
    if len(pages) != total:
        pages = []  # Partial Poppler output cannot safely index physical pages.
    sync = _Sync(synctex, project_root.resolve(), document, sources, shadow, total)
    source = _Source(sources, document, sync.inputs)
    return Analysis(source, pages, total, sync, _labels(aux, destinations))
