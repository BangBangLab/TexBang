"""SyncTeX: map between a place in the PDF and a place in the source.

This is what makes double-clicking a paragraph in the preview jump to the
line that produced it, and what lets the editor highlight where the
cursor's line landed on the page.

Both directions shell out to the `synctex` binary, which reads the
`.synctex.gz` file the engine writes when compiled with `-synctex=1`.
Parsing that format by hand is possible but pointless: the binary ships
with TeX Live and stays in step with the engine.
"""

from __future__ import annotations

import gzip
import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

TIMEOUT = 10


@dataclass(frozen=True)
class SourcePosition:
    """A place in a .tex file."""

    file: Path
    line: int
    column: int | None = None
    #: Set when the click landed in the bibliography: the `.bbl` is not a
    #: file to open, so the entry's key is the answer instead.
    citation: str | None = None


@dataclass(frozen=True)
class PdfPosition:
    """A place on a PDF page, in PDF points from the top-left corner.

    These are the units synctex speaks. The browser converts them with
    PDF.js's viewport rather than scaling by hand, because the viewport
    already knows the rotation and the render scale.
    """

    page: int
    x: float
    y: float
    width: float = 0.0
    height: float = 0.0


def _run(args: list[str], cwd: Path) -> str:
    """Ask synctex a question, and take silence for an answer.

    Every failure here means the same thing to the caller -- no location --
    and none of them is worth a 500 in the middle of a click on the PDF.
    synctex may not be installed at all; a large .synctex.gz may outrun the
    timeout; the file may be unreadable.
    """
    try:
        proc = subprocess.run(
            ["synctex", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=TIMEOUT,
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return ""
    # synctex exits nonzero when it simply has no answer, which is not an
    # error worth raising -- the caller gets None and moves on.
    return proc.stdout


def _blocks(output: str) -> list[dict[str, str]]:
    """Split synctex's output into its records.

    One `begin`/`end` pair holds every record of an answer, each starting
    at `Output:`. Read as one, the first value of each key won, so a
    forward search that set a paragraph as six lines of type answered with
    one of them, the first in SyncTeX's order rather than the page's.
    """
    blocks, current = [], None
    for line in output.splitlines():
        if line.startswith("SyncTeX result begin"):
            current = {}
        elif line.startswith("SyncTeX result end"):
            if current:
                blocks.append(current)
            current = None
        elif current is not None and ":" in line:
            key, _, value = line.partition(":")
            key = key.strip()
            if key == "Output" and current:
                blocks.append(current)
                current = {}
            current.setdefault(key, value.strip())
    return blocks


def _normalise(raw: str, project_root: Path, base: Path | None = None) -> Path:
    """Clean up the path synctex reports.

    It echoes the path as the engine recorded it, which keeps the `./`
    that latexmk passes in -- e.g.
    `/home/you/thesis/./chapters/02_theory/02_theory.tex`.
    Left alone, that string compares unequal to the same file opened any
    other way, and the editor opens a second tab for it.

    `base` is the directory the engine ran in, the document's own, which
    is what a relative path it recorded is relative to.  The engine's
    search path names that directory and the root in full, so nearly
    every path arrives absolute; the fallback to the root is for a map
    written by an older build.
    """
    path = Path(raw)
    # A relative path belongs to the project, not to whatever directory the
    # server happens to be running in -- which under systemd is the NextTex
    # source tree, so resolving it there would produce a path outside the
    # project and the click would silently do nothing.
    if not path.is_absolute():
        against_base = (base or project_root) / path
        if base is not None and not against_base.exists() and (project_root / path).exists():
            path = project_root / path
        else:
            path = against_base
    try:
        return path.resolve()
    except OSError:
        return path


# Files the engine generates and then reads back.  A click that lands on a
# table of contents or a bibliography resolves to one of these, and opening
# it in the editor would be actively wrong: the user would edit a file that
# is overwritten on the next compile.
GENERATED_SUFFIXES = {".toc", ".lof", ".lot", ".aux", ".bbl", ".out", ".ind", ".nav"}

_INCLUDEONLY = re.compile(r"^%?\s*\\includeonly\{[^}]*\}\s*$")


def shadow_shift(shadow: Path, main: Path) -> int | None:
    """The line the stand-in main file has that the real one does not.

    `compile.write_shadow` scopes a build by writing a copy of the main file
    with an `\\includeonly` directive.  When the main file already has one
    the directive is replaced in place and every line keeps its number; when
    it does not, the directive is inserted on its own line after
    `\\documentclass`, and every line after it is one further down in the
    shadow than in the file the writer has open.  synctex only ever saw the
    shadow, so its line numbers for the main file were one too high in that
    case, for both directions of the search.

    Returns the 1-based line of the inserted directive, or None when nothing
    was inserted, decided by comparing the two files rather than by
    remembering what the last build did: the shadow stays on disk after a
    later full build, and a build made outside NextTex never wrote one.
    """
    try:
        ours = shadow.read_text(encoding="utf-8", errors="replace").split("\n")
        theirs = main.read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        return None
    if len(ours) != len(theirs) + 1:
        return None
    for index, (mine, real) in enumerate(zip(ours, theirs)):
        if mine != real:
            break
    else:
        index = len(theirs)
    if not _INCLUDEONLY.match(ours[index]):
        return None
    if ours[:index] + ours[index + 1:] != theirs:
        return None
    return index + 1


def to_main_line(line: int, shift: int | None) -> int:
    """A shadow line as a main-file line: one up past the inserted directive.
    The directive's own line, which nothing the writer typed produced, maps
    to the line before it."""
    if shift is None or line < shift:
        return line
    return max(1, line - 1)


def to_shadow_line(line: int, shift: int | None) -> int:
    """A main-file line as a shadow line, the other way round."""
    if shift is None or line < shift:
        return line
    return line + 1



# An entry's start in a `.bbl`: BibTeX's `\bibitem[label]{key}`, where
# natbib's label holds braces of its own, and biblatex's `\entry{key}`.
_BIBITEM = re.compile(r"\\bibitem\s*(?:\[(?:[^\[\]{}]|\{[^{}]*\})*\])?\s*\{([^{}]+)\}")
_ENTRY = re.compile(r"\\entry\{([^{}]+)\}")


def citation_at(bbl: Path, line: int) -> str | None:
    """The key of the bibliography entry a `.bbl` line belongs to.

    A click on an entry in the typeset bibliography lands, through synctex,
    on a line of the `.bbl`, which the engine generated and nobody edits.
    The entry it belongs to is the last one that began at or above it.
    """
    try:
        text = bbl.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    upto = "\n".join(text.split("\n")[:max(line, 0)])
    found = None
    for pattern in (_BIBITEM, _ENTRY):
        for match in pattern.finditer(upto):
            if found is None or match.start() > found[0]:
                found = (match.start(), match.group(1).strip())
    return found[1] if found else None

def pdf_to_source(
    pdf: Path,
    page: int,
    x: float,
    y: float,
    project_root: Path,
    shadow_main: Path | None = None,
    main_file: Path | None = None,
    base: Path | None = None,
) -> SourcePosition | None:
    """Inverse search: where in the source did this spot on the page come from?

    `x` and `y` are in PDF points, measured from the top-left of the page.

    Returns None when the click lands on something with no editable source,
    a generated table of contents, or a page whose content came from the
    engine rather than from a file the user wrote.

    `shadow_main` maps the compiler's stand-in main file back to the real
    one; see compile.py for why that stand-in exists.
    """
    output = _run(
        ["edit", "-o", f"{page}:{x:.2f}:{y:.2f}:{pdf}"], cwd=base or project_root
    )
    for block in _blocks(output):
        if "Input" not in block:
            continue
        try:
            line = int(block.get("Line", "0"))
        except ValueError:
            continue
        if line <= 0:
            continue

        path = _normalise(block["Input"], project_root, base)
        if path.suffix.lower() == ".bbl":
            # The bibliography: no source to open, but the entry's key,
            # which opens the paper. See `citation_at`.
            key = citation_at(path, line)
            return SourcePosition(file=path, line=line, citation=key) if key else None
        if path.suffix.lower() in GENERATED_SUFFIXES:
            return None
        if shadow_main is not None and main_file is not None:
            try:
                is_shadow = path.samefile(shadow_main)
            except OSError:
                is_shadow = path == shadow_main
            if is_shadow:
                path = main_file
                line = to_main_line(line, shadow_shift(shadow_main, main_file))

        column = block.get("Column")
        return SourcePosition(
            file=path,
            line=line,
            # synctex writes -1 for "no column information"
            column=int(column) if column and column.isdigit() else None,
        )
    return None


def source_to_pdf(
    pdf: Path, source: Path, line: int, project_root: Path, column: int = 0,
    base: Path | None = None,
) -> list[PdfPosition]:
    """Forward search: where on the page did this source line end up?

    Returns every box synctex knows about for that line, in SyncTeX's own
    order, which is not the page's. A line often produces several, one per
    line of set type, a footnote's among them, so the caller chooses
    among them: see `frontend/src/panes/locate-on-page.ts`.
    """
    output = _run(
        ["view", "-i", f"{line}:{column}:{source}", "-o", str(pdf)],
        cwd=base or project_root,
    )
    positions = []
    for block in _blocks(output):
        if "Page" not in block:
            continue
        try:
            positions.append(
                PdfPosition(
                    page=int(block["Page"]),
                    x=float(block.get("h", block.get("x", 0))),
                    y=float(block.get("v", block.get("y", 0))),
                    width=float(block.get("W", 0)),
                    height=float(block.get("H", 0)),
                )
            )
        except (ValueError, KeyError):
            continue
    return positions


def available() -> bool:
    """Is the synctex binary on PATH?"""
    try:
        subprocess.run(["synctex", "help"], capture_output=True, timeout=5)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


_RAW_RECORD = re.compile(
    r"([xgkh($])(\d+),(\d+)(?:,\d+)?:(-?\d+),(-?\d+|=)(?::(-?\d+),(-?\d+),(-?\d+))?"
)
_SP_PER_PT = 65781.76


@dataclass(frozen=True)
class RawSyncRecord:
    """One raw emitted SyncTeX box/node record in PDF points."""

    page: int
    tag: str
    path: Path
    line: int
    code: str
    x: float
    y: float
    width: float
    height: float
    depth: float


def iter_raw_records(
    mapping: Path,
    *,
    workdir: Path | None = None,
    shadow: Path | None = None,
    main: Path | None = None,
    codes: str = "xgkh($",
    on_input=None,
) -> Iterator[RawSyncRecord]:
    """Stream raw emitted SyncTeX records from `.synctex` or `.synctex.gz`.

    Handles gzip and uncompressed streams, `Unit`, cumulative `Magnification`,
    `X Offset` / `Y Offset`, `=` baseline reuse across inputs, and optional
    shadow-file line shifting via `shadow_shift` / `to_main_line`.
    """
    inputs: dict[str, tuple[Path, int | None]] = {}
    unit = 1.0
    scale = 1.0
    origin_x = 0
    origin_y = 0
    page = 0
    y = 0.0
    resolved_shadow: Path | None = None
    computed_shift: int | None = None
    if shadow is not None and main is not None:
        try:
            resolved_shadow = shadow.resolve()
        except OSError:
            resolved_shadow = shadow
        computed_shift = shadow_shift(shadow, main)

    opener = gzip.open if mapping.suffix == ".gz" else open
    with opener(mapping, "rt", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if not line:
                continue
            code = line[0]
            if code in "xgkh($":
                if not page or not (m := _RAW_RECORD.match(line)):
                    continue
                ratio = unit * scale / _SP_PER_PT
                # A later "=" may reuse a baseline emitted by another input.
                if m[5] != "=":
                    y = int(m[5]) * ratio + origin_y * unit / _SP_PER_PT
                if code not in codes:
                    continue
                tag = m[2]
                entry = inputs.get(tag)
                if entry is None:
                    continue
                path, shift = entry
                x = int(m[4]) * ratio + origin_x * unit / _SP_PER_PT
                w = int(m[6]) * ratio if m[6] else 0.0
                h = int(m[7]) * ratio if m[7] else 0.0
                depth = int(m[8]) * ratio if m[8] else 0.0
                yield RawSyncRecord(
                    page=page,
                    tag=tag,
                    path=path,
                    line=to_main_line(int(m[3]), shift),
                    code=code,
                    x=x,
                    y=y,
                    width=w,
                    height=h,
                    depth=depth,
                )
            elif code not in "{}IUMXY":
                continue
            elif line.startswith("Input:"):
                parts = line.rstrip("\r\n").split(":", 2)
                if len(parts) != 3:
                    continue
                _, tag, raw_name = parts
                raw_path = Path(raw_name)
                candidate = raw_path if raw_path.is_absolute() or workdir is None else (workdir / raw_path)
                try:
                    resolved = candidate.resolve()
                except OSError:
                    resolved = candidate
                shift: int | None = None
                if resolved_shadow is not None and main is not None and resolved == resolved_shadow:
                    resolved = main
                    shift = computed_shift
                inputs[tag] = (resolved, shift)
                if on_input is not None:
                    on_input(tag, resolved)
            elif line.startswith("Unit:"):
                unit = float(line.split(":", 1)[1])
            elif line.startswith("Magnification:"):
                scale *= float(line.split(":", 1)[1]) / 1000.0
            elif line.startswith("X Offset:"):
                origin_x = int(line.split(":", 1)[1])
            elif line.startswith("Y Offset:"):
                origin_y = int(line.split(":", 1)[1])
            elif code == "{" and line[1:].strip().isdigit():
                page = int(line[1:])
            elif code == "}":
                page = 0
