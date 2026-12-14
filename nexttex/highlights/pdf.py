"""Join emitted SyncTeX records to Poppler words once per immutable PDF."""
from __future__ import annotations

import bisect
import gzip
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from nexttex import submit, synctex
from nexttex.webmap import source_candidate
from .inline import match_words
from .layout import Hit, Layout, tokens
from .pdf_regions import Regions
from .source import TOKEN, fold, source_index

RECORD = re.compile(r"([xgkh($])(\d+),(\d+)(?:,\d+)?:(-?\d+),(-?\d+|=)(?::(-?\d+),(-?\d+),(-?\d+))?")


def _records(paths, mapping: Path, sources: dict, auxiliary=None):
    tags = {}
    generated = {}
    unit = scale = 1
    origin_x = origin_y = 0
    page = y = 0
    with gzip.open(mapping, "rt", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            code = line[0]
            if code in "xgkh($":
                if not page or not (m := RECORD.match(line)):
                    continue
                tag = m[2]
                ratio = unit * scale / 65781.76
                # A later "=" may reuse a baseline even from another input.
                if m[5] != "=":
                    y = int(m[5]) * ratio + origin_y * unit / 65781.76
                if tag not in tags and tag not in generated:
                    continue
                x = int(m[4]) * ratio + origin_x * unit / 65781.76
                w = int(m[6]) * ratio if m[6] else 0
                h = int(m[7]) * ratio if m[7] else 0
                depth = int(m[8]) * ratio if m[8] else 0
                if tag in tags:
                    path, shift = tags[tag]
                    n = synctex.to_main_line(int(m[3]), shift)
                    if 0 < n <= len(sources[path].lines):
                        yield page, path, n, code, x, y, w, h, depth
                elif auxiliary is not None:
                    auxiliary[page].append((generated[tag], tag, int(m[3]), code, x, y, w, h, depth))
            elif code not in "{}IUMXY":
                continue
            elif line.startswith("Input:"):
                _, tag, name = line.rstrip().split(":", 2)
                file = (paths.workdir / name).resolve()
                shift = None
                if file == paths.shadow:
                    shift = synctex.shadow_shift(paths.shadow, paths.main)
                    file = paths.main
                if file.is_relative_to(paths.root):
                    rel = file.relative_to(paths.root)
                    if file.name.endswith(".xjtudemo.tex"):
                        generated[tag] = "demo"
                    elif file.suffix in (".toc", ".toe"):
                        generated[tag] = "contents" if file.suffix == ".toc" else "contents_en"
                    elif source_candidate(rel) and rel.as_posix() in sources:
                        tags[tag] = (rel.as_posix(), shift)
            elif line.startswith("Unit:"):
                unit = float(line.split(":")[1])
            elif line.startswith("Magnification:"):
                scale *= float(line.split(":")[1])/1000
            elif line.startswith("X Offset:"):
                origin_x = int(line.split(":")[1])
            elif line.startswith("Y Offset:"):
                origin_y = int(line.split(":")[1])
            elif code == "{" and line[1:].strip().isdigit():
                page = int(line[1:])
            elif code == "}":
                page = 0


class _Line:
    """Avoid scanning a whole unwrapped paragraph for each word it printed."""

    def __init__(self, words):
        self.words = list(words)
        self.positions = defaultdict(list)
        for j, (value, _, _) in enumerate(self.words):
            self.positions[value].append(j)
        self.cursor = 0

    def match(self, key):
        indices = self.positions.get(key)
        if indices:
            at = bisect.bisect_left(indices, self.cursor)
            j = indices[at] if at < len(indices) else indices[-1]
            cost = 10 if j < self.cursor else min(3, (j-self.cursor)*.3)
            return j, self.words[j][2], cost
        # A discretionary line break can split one TeX word over two rows.
        if len(key) >= 3:
            for j in range(max(0, self.cursor-1), min(len(self.words), self.cursor+12)):
                value, _, span = self.words[j]
                if value.startswith(key) or value.endswith(key):
                    return j, span, 3
        return None


def _literal(source, n, span):
    # A neighbouring listing can print the same command, down to every
    # brace. Only direct SyncTeX evidence can identify an inline sample.
    return n in source.code and any(call == span for call, _ in source.code[n])


def _printed_words(entries, spellings):
    """Poppler can split a single word at a font or baseline change.

    Only join touching pieces when the combined spelling occurs in the
    local source. Keep every original box for projection and hit testing.
    """
    starts = {word[0] for word in spellings}
    i = 0
    while i < len(entries):
        key = entries[i][1]
        end = i+1
        if key[0] in starts:
            together = key
            for j in range(end, min(i+12, len(entries))):
                prev, rect = entries[j-1][2], entries[j][2]
                if not prev or not rect or rect[1] - prev[1] - prev[3] > min(prev[4], rect[4]) * .12:
                    break
                together += entries[j][1]
                if together in spellings:
                    key, end = together, j+1
        yield key, range(i, end)
        i = end


def _prose_row(entries, sources, cache):
    """A single Poppler word can cover two TeX lines and dozens of glyphs.

    SyncTeX often reports the paragraph terminator for its enclosing box.
    Align a baseline as a sequence before falling back to individual glyphs.
    Inline math participates in reading order. Grids and display equations
    have their own structural evidence.
    """
    if len(entries) < 2:
        return {}
    # Repeated outer hboxes (e.g. a framed list) must not outvote the
    # closest record for every word in the row.
    nearest = Counter(opts[0][:2] for _, _, _, opts in entries if opts)
    if not nearest:
        return {}
    (path, centre), _ = nearest.most_common(1)[0]
    evidence = {rec[:2] for _, _, _, opts in entries for rec in opts}
    source = sources[path]
    nearby = [n for p, n in evidence if p == path and abs(n-centre) <= 4]
    candidates = []
    hint = 0
    for n in range(max(1, min(nearby)-1), min(len(source.lines), max(nearby)+1)+1):
        loc = (path, n)
        if loc not in cache:
            cache[loc] = _Line(tokens(source, n))
        line = cache[loc]
        # A very long unwrapped paragraph must not be rescanned on every row.
        left = max(0, line.cursor-1)
        if n == centre:
            hint = len(candidates) + line.cursor - left
        for j in range(left, min(len(line.words), left + max(256, len(entries)*3))):
            key, _, span = line.words[j]
            if loc not in evidence and _literal(source, n, span):
                continue
            candidates.append((key, loc, j, span))
    if not candidates or any(span.kind == "table_cell" or span.kind == "equation" and not source.inline(span)
                             for _, loc, _, span in candidates if loc in evidence):
        return {}
    spellings = {key for key, _, _, span in candidates if len(key) > 1 and source.text[span.a] == "\\"}
    printed = list(_printed_words(entries, spellings))
    pairs = match_words(source, [key for key, _ in printed], candidates, hint)
    prose = {i: (candidates[j][1], candidates[j][2], span) for k, j, span in pairs
             if span.kind == "text" or source.inline(span)
             for i in printed[k][1]}
    return prose if len(prose) >= max(2, len(entries)*.7) else {}


def pdf_layout(paths, pdf: Path, mapping: Path, texts: dict[str, str]) -> Layout:
    sources = {p: source_index(t) for p, t in texts.items()}
    layout = Layout(sources)
    points = defaultdict(list)
    regions = Regions(sources)
    figures = {}
    # Poppler runs in a separate process. Read the independent SyncTeX
    # stream while it extracts words, then join both immutable inputs.
    with ThreadPoolExecutor(max_workers=1) as pool:
        words = pool.submit(submit._run, ["pdftotext", "-bbox-layout", "-enc", "UTF-8", str(pdf), "-"])
        for page, path, line, code, x, y, w, h, depth in _records(paths, mapping, sources, regions.aux):
            if code == "$":
                regions.math_edges[path, line].append((page, x, y))
                continue
            regions.record(page, path, line, code, x, y, w, h, depth)
            points[page, round(y/4)].append((path, line, code, x, y, w))
            if code in ("(", "h") and h+depth > 12 and w > 5:
                for p in sources[path].by_line.get(line, ()):
                    if p.kind in ("image", "tikzpicture"):
                        key = (page, path, p)
                        box = (x, y-h, w, h+depth)
                        prev = figures.get(key)
                        if not prev or w*(h+depth) < prev[2]*prev[3]:
                            figures[key] = box
        bbox = words.result()
    if not bbox:
        raise ValueError("PDF text positions unavailable")
    sizes = {}
    rows = defaultdict(list)
    try:
        pages = ET.fromstring(bbox).findall(".//{*}page")
    except ET.ParseError as error:
        raise ValueError("Unreadable PDF word positions") from error
    for page, node in enumerate(pages, 1):
        pw, ph = sizes[page] = float(node.get("width")), float(node.get("height"))
        skip = regions.match(page, node, pw, ph, layout)
        # A single typeset line can have several apparent baselines.
        # Read its superscripts and different fonts in horizontal order.
        for line in node.findall(".//{*}line"):
            top, bottom = float(line.get("yMin")), float(line.get("yMax"))
            row = rows[page, round((top + (bottom-top)*.78)/2)]
            for word in line:
                if word in skip:
                    continue
                x, y, r, bottom = [float(word.get(k)) for k in ("xMin", "yMin", "xMax", "yMax")]
                baseline = y + (bottom-y)*.78
                value = word.text or ""
                near = round(baseline/4)
                records = [rec for j in range(near-2, near+3) for rec in points.get((page, j), ())]
                if not records:
                    continue
                def distance(rec):
                    _, _, code, u, v, width = rec
                    dx = max(u-r, x-u-width, 0) if width else abs(u-r)
                    return abs(v-baseline)*3 + min(45, dx) + (5 if code == "(" else 0)
                options = sorted(records, key=distance)[:8]
                if distance(options[0]) > 32:
                    continue
                for token in TOKEN.finditer(value):
                    start = x + (r-x)*token.start()/len(value)
                    width = (r-x)*len(token[0])/len(value)
                    rect = [page, start/pw, y/ph, width/pw, (bottom-y)/ph]
                    key = fold(token[0]) or token[0]
                    row.append((start, key, rect, options))
    word_cache = {}
    for _, entries in sorted(rows.items()):
        # XeTeX attributes the enclosing hbox and the final column's
        # right-hand glue to the *next* row. Resolve equal cell values
        # against evidence from the whole baseline and the preceding cell.
        entries.sort(key=lambda e: e[0])
        ordered = _prose_row(entries, sources, word_cache)
        support = Counter()
        if len(ordered) != len(entries):
            support.update((p, n) for _, _, _, opts in entries for p, n, code, *_ in opts
                           if code in ("x", "g", "k"))
        previous_cell = None
        for i, (_, key, rect, options) in enumerate(entries):
            if i in ordered:
                loc, j, span = ordered[i]
                word_cache[loc].cursor = j+1
                if span.kind != "equation" or (loc[0], span) not in regions.placed_math:
                    layout.hits.append(Hit(loc[0], span, rect))
                continue
            candidates = {}
            for path, n, code, x, y, w in options:
                candidates.setdefault((path, n), len(candidates))
            direct_count = len(candidates)
            for path, n in list(candidates)[:2]:
                for adjacent in (n-1, n+1):
                    if 1 <= adjacent <= len(sources[path].lines):
                        candidates.setdefault((path, adjacent), len(candidates)+3)
            best = None
            for loc, penalty in candidates.items():
                path, n = loc
                if loc not in word_cache:
                    word_cache[loc] = _Line(tokens(sources[path], n))
                match = word_cache[loc].match(key)
                if match is None:
                    continue
                j, span, cost = match
                if penalty >= direct_count and _literal(sources[path], n, span):
                    continue
                score = penalty + cost
                if span.kind == "table_cell":
                    score -= min(3, support[loc] * .25)
                    if previous_cell == (path, span.meta["rowIndex"], span.meta.get("label")):
                        score -= 5
                if best is None or score < best[0]:
                    best = (score, loc, j, span)
            if best is not None:
                _, loc, j, span = best
                # A generated item number can match a later formula.
                # Its verified box already accounts for the equation.
                if span.kind == "equation" and (loc[0], span) in regions.placed_math:
                    continue
                word_cache[loc].cursor = j+1
                layout.hits.append(Hit(loc[0], span, rect))
                if span.kind == "table_cell":
                    previous_cell = (loc[0], span.meta["rowIndex"], span.meta.get("label"))
            else:
                path, line = next(iter(candidates))
                parts = sources[path].by_line.get(line, ())
                # Generated titles have already been verified by Regions.
                # Their source command can also appear on a running head or folio.
                atomic = [p for p in parts if p.kind in ("equation", "caption", "heading", "tikzpicture")
                          and not p.meta.get("generated")]
                if len(atomic) == 1 and (path, atomic[0]) not in regions.placed_math:
                    layout.hits.append(Hit(path, atomic[0], rect))
    for (page, path, span), (x, y, w, h) in figures.items():
        if page in sizes:
            pw, ph = sizes[page]
            layout.hits.append(Hit(path, span, [page, x/pw, y/ph, w/pw, h/ph]))
    return layout
