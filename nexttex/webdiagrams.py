"""Cached sandboxed TeX-to-SVG pre-renderer for complex inline diagrams.

`latexml_oxide` natively translates standard TikZ diagrams to inline SVG, but
complex plotting and schematic packages (such as `pgfplots` colored/3D axes,
`circuitikz`, `forest`, and shaded TikZ drawings) can lose colors, legends, or
geometry compared to LaTeX PDF output.

This module scans `.tex` files inside an isolated build snapshot for eligible
self-contained diagram environments, renders each unique `(preamble, diagram)`
once via sandboxed `pdflatex`/`xelatex` + `pdftocairo -svg`, caches the vector
SVG on disk, and splices `\\includegraphics` back into the snapshot while
preserving exact 1-based line numbers so `data-sourcepos` never shifts.

Callers invoke `restore()` after conversion so the original `.tex` bytes are
intact before `webmap.publish()` verifies source checksums. Any compilation
failure or missing tool falls back silently to native `latexml_oxide` rendering.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import webassets
from .atomic import write_atomically
from .childenv import without_secrets
from .tex_inputs import names_digest, recorded_inputs
from .config import ensure_tex_on_path
from .deps import uncommented
from .sandbox import SandboxUnavailableError, wrap_command

_DIAGRAM_DIRNAME = "_texbang_diagrams"
_MAX_SNIPPET_BYTES = 64 * 1024
_MAX_DIAGRAMS_PER_BUILD = 24
_MAX_CACHE_FILES = 256
_COMPILE_TIMEOUT_S = 12.0

_BEGIN_DOC_RE = re.compile(r"\\begin\s*\{\s*document\s*\}")
_DOC_CLASS_RE = re.compile(r"\\documentclass(?:\s*\[[^\]]*\])?\s*\{[^}]*\}")
_USEPACKAGE_RE = re.compile(r"\\usepackage(?:\s*\[([^\]]*)\])?\s*\{([^}]*)\}")
_GRAPHICX_LOADED_RE = re.compile(r"\\usepackage(?:\s*\[[^\]]*\])?\s*\{[^}]*\bgraphicx\b[^}]*\}")

# Packages that alter page geometry, floats, or links and conflict with `standalone`.
_STRIP_PACKAGES = frozenset({
    "geometry", "fancyhdr", "titlesec", "hyperref", "cleveref", "biblatex",
    "natbib", "cite", "lineno", "setspace", "caption", "subcaption", "subfig",
    "float", "pdfpages", "microtype", "indentfirst", "authblk", "appendix",
    "footmisc", "todonotes", "changes", "draftwatermark", "lastpage", "pageslts",
    "algorithm", "algorithm2e", "algpseudocode", "algorithmic", "listings", "minted",
})

# Commands that rely on document-level cross-references and must stay inside LaTeXML.
_CROSSREF_RE = re.compile(
    r"\\(?:ref|eqref|cref|Cref|autoref|pageref|cite|citep|citet|citeauthor|citeyear|"
    r"parencite|textcite|label|footnote|footnotemark)\b"
)

# Environments always routed to TeX-to-SVG when self-contained.
_ALWAYS_RENDER_ENVS = ("circuitikz", "forest", "pspicture")

# TikZ features where TeX's own PGF backend yields much higher fidelity than LaTeXML.
_COMPLEX_TIKZ_RE = re.compile(
    r"\\begin\s*\{\s*(?:axis|semilogxaxis|semilogyaxis|loglogaxis|polaraxis|"
    r"groupplot|smithchart|ternaryaxis)\s*\}"
    r"|\\addplot3?\b"
    r"|\\pgfplotsset\b"
    r"|\\(?:shade|shadedraw|filldraw)\b[^;]*(?:shading|left color|right color|top color|bottom color|ball color|inner color|outer color)"
    r"|\b(?:shading|ball color|top color|bottom color|left color|right color)\s*="
)

_SKIP_ENV_RE = re.compile(
    r"\\begin\s*\{\s*(verbatim|lstlisting|minted|comment|filecontents\*?)\s*\}.*?"
    r"\\end\s*\{\s*\1\s*\}",
    re.S,
)

_ENV_TOKEN_RE = re.compile(
    r"\\(begin|end)\s*\{\s*(tikzpicture|circuitikz|forest|pspicture)\s*\}"
)

_NEEDS_XELATEX_RE = re.compile(r"\\usepackage(?:\s*\[[^\]]*\])?\s*\{[^}]*\b(?:ctex|xeCJK|fontspec)\b")


@dataclass(frozen=True)
class _Match:
    start: int
    end: int
    env: str
    snippet: str


@dataclass
class DiagramPatch:
    """Tracks snapshot files modified for diagram splicing so they can be restored cleanly."""

    originals: dict[Path, bytes]
    rendered_count: int = 0

    def restore(self) -> None:
        for path, raw in self.originals.items():
            try:
                path.write_bytes(raw)
            except OSError:
                continue


def _comment_mask(text: str) -> list[tuple[int, int]]:
    """Return byte-character ranges of TeX comments and verbatim blocks to ignore."""
    ranges: list[tuple[int, int]] = []
    for match in _SKIP_ENV_RE.finditer(text):
        ranges.append((match.start(), match.end()))
    offset = 0
    for line in text.splitlines(keepends=True):
        idx = 0
        while idx < len(line):
            pos = line.find("%", idx)
            if pos == -1:
                break
            # Count preceding backslashes to distinguish `\%` from comment `%`.
            bs = 0
            k = pos - 1
            while k >= 0 and line[k] == "\\":
                bs += 1
                k -= 1
            if bs % 2 == 0:
                ranges.append((offset + pos, offset + len(line)))
                break
            idx = pos + 1
        offset += len(line)
    ranges.sort()
    return ranges


def _inside_masked(pos: int, ranges: list[tuple[int, int]]) -> bool:
    lo, hi = 0, len(ranges)
    while lo < hi:
        mid = (lo + hi) // 2
        start, end = ranges[mid]
        if pos < start:
            hi = mid
        elif pos >= end:
            lo = mid + 1
        else:
            return True
    return False


def find_eligible_diagrams(text: str) -> list[_Match]:
    """Find top-level self-contained complex diagram environments in `text`."""
    if not any(kw in text for kw in ("tikzpicture", "circuitikz", "forest", "pspicture")):
        return []
    masked = _comment_mask(text)
    matches: list[_Match] = []
    stack: list[tuple[str, int]] = []

    for tok in _ENV_TOKEN_RE.finditer(text):
        if _inside_masked(tok.start(), masked):
            continue
        kind, env = tok.group(1), tok.group(2)
        if kind == "begin":
            stack.append((env, tok.start()))
        elif stack and stack[-1][0] == env:
            _env, start = stack.pop()
            if stack:
                # Nested diagram inside another diagram; wait for the outer block.
                continue
            snippet = text[start : tok.end()]
            if len(snippet) > _MAX_SNIPPET_BYTES:
                continue
            if _CROSSREF_RE.search(snippet):
                continue
            if env in _ALWAYS_RENDER_ENVS or (env == "tikzpicture" and _COMPLEX_TIKZ_RE.search(snippet)):
                matches.append(_Match(start=start, end=tok.end(), env=env, snippet=snippet))
                if len(matches) >= _MAX_DIAGRAMS_PER_BUILD:
                    break
    return matches


def _build_standalone_preamble(main_source: str) -> tuple[str, str]:
    """Derive a clean `standalone` preamble and engine (`pdflatex` or `xelatex`) from `main_source`."""
    doc_match = next(uncommented(_BEGIN_DOC_RE, main_source), None)
    raw_preamble = main_source[: doc_match.start()] if doc_match else ""
    engine = "xelatex" if (
        _NEEDS_XELATEX_RE.search(raw_preamble)
        or "ctex" in raw_preamble[:400]
        or webassets.CJK_RE.search(raw_preamble)
    ) else "pdflatex"

    cleaned = _DOC_CLASS_RE.sub("", raw_preamble, count=1)

    def filter_pkg(match: re.Match[str]) -> str:
        opts = match.group(1)
        names = [n.strip() for n in match.group(2).split(",") if n.strip()]
        kept = [n for n in names if n not in _STRIP_PACKAGES]
        if not kept:
            return ""
        opt_part = f"[{opts}]" if opts is not None else ""
        return f"\\usepackage{opt_part}{{{','.join(kept)}}}"

    cleaned = _USEPACKAGE_RE.sub(filter_pkg, cleaned)
    # Remove title/author/date/pagestyle/theorem declarations that can fail or pollute standalone.
    cleaned = re.sub(
        r"\\(?:title|author|date|maketitle|pagestyle|thispagestyle|lhead|chead|rhead|"
        r"lfoot|cfoot|rfoot|newtheorem\*?|theoremstyle|bibliography|bibliographystyle|"
        r"addbibresource|lstset|hypersetup|geometry|titleformat\*?|titlespacing\*?|"
        r"ctexset|graphicspath)\b[^\n]*",
        "",
        cleaned,
    )

    header_lines = ["\\documentclass[border=2pt]{standalone}"]
    if engine == "xelatex" and "xeCJK" not in cleaned and "ctex" not in cleaned:
        header_lines.append("\\usepackage{xeCJK}")
    return "\n".join(header_lines) + "\n" + cleaned.strip() + "\n", engine


def _compile_svg(
    *,
    engine_bin: str,
    cairo_bin: str,
    preamble: str,
    snippet: str,
    workdir: Path,
    snapshot: Path,
    stop: threading.Event | None,
) -> tuple[bytes, set[Path] | None] | None:
    """Compile one standalone diagram to SVG inside the sandbox and record its local inputs."""
    if stop and stop.is_set():
        return None
    tex_source = f"{preamble}\\begin{{document}}\n{snippet}\n\\end{{document}}\n"
    env = without_secrets(os.environ)
    texinputs = os.pathsep.join([str(workdir), str(snapshot), env.get("TEXINPUTS", "")])
    env["TEXINPUTS"] = texinputs
    env["openout_any"] = "p"

    with tempfile.TemporaryDirectory(prefix="texbang-diag-") as tmp:
        scratch = Path(tmp)
        tex_file = scratch / "diagram.tex"
        pdf_file = scratch / "diagram.pdf"
        svg_file = scratch / "diagram.svg"
        tex_file.write_text(tex_source, encoding="utf-8")

        tex_cmd = [
            engine_bin,
            "-interaction=nonstopmode",
            "-halt-on-error",
            "-recorder",
            "-no-shell-escape",
            f"-output-directory={scratch}",
            "./diagram.tex",
        ]
        try:
            run_cmd, run_env = wrap_command(
                tex_cmd,
                rw_paths=[scratch],
                ro_paths=[workdir, snapshot],
                workdir=scratch,
                env=env,
                allow_network=False,
                include_python=False,
            )
        except SandboxUnavailableError:
            return None

        try:
            proc = subprocess.run(
                run_cmd,
                cwd=scratch,
                env=run_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_COMPILE_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0 or not pdf_file.is_file() or (stop and stop.is_set()):
            return None

        try:
            cairo_cmd, cairo_env = wrap_command(
                [cairo_bin, "-svg", "-f", "1", "-l", "1", str(pdf_file), str(svg_file)],
                rw_paths=[scratch],
                ro_paths=[],
                workdir=scratch,
                env=env,
                allow_network=False,
                include_python=False,
            )
            conv = subprocess.run(
                cairo_cmd,
                cwd=scratch,
                env=cairo_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_COMPILE_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.SubprocessError, SandboxUnavailableError):
            return None
        if conv.returncode != 0 or not svg_file.is_file():
            return None
        raw_svg = svg_file.read_bytes()
        if b"<svg" not in raw_svg[:2048]:
            return None

        try:
            inputs = recorded_inputs(scratch / "diagram.fls", snapshot, scratch, tex_file)
        except (OSError, ValueError, RuntimeError):
            inputs = None
        return raw_svg, inputs


def _render_cached(
    directory: Path, key: str, digests: dict[Path, bytes], **options
) -> bytes | None:
    """An immutable snapshot supplies the hashes, the recorder selects the subset."""
    stamp = directory / f"{key}.json"
    try:
        meta = json.loads(stamp.read_text(encoding="utf-8"))
        if isinstance(meta["inputs"], dict) and all(
            digests[Path(name)].hex() == digest for name, digest in meta["inputs"].items()
        ):
            sha = meta["svg"]
            if isinstance(sha, str) and re.fullmatch("[0-9a-f]{64}", sha):
                svg = (directory / f"{sha}.svg").read_bytes()
                if hashlib.sha256(svg).hexdigest() == sha:
                    return svg
    except (KeyError, TypeError, ValueError, OSError):
        pass

    rendered = _compile_svg(**options)
    if rendered is None:
        return None
    svg, inputs = rendered
    if inputs is not None and inputs.issubset(digests):
        sha = hashlib.sha256(svg).hexdigest()
        meta = {"inputs": {p.as_posix(): digests[p].hex() for p in inputs}, "svg": sha}
        try:
            write_atomically(directory / f"{sha}.svg", svg, durable=False)
            write_atomically(stamp, json.dumps(meta), durable=False)
        except OSError:
            pass
    return svg


def _line_preserving_replacement(rel_svg: str, original_snippet: str) -> str:
    """Replace `original_snippet` with `\\includegraphics` keeping the exact newline count."""
    newlines = original_snippet.count("\n")
    replacement = f"\\includegraphics{{{rel_svg}}}"
    if newlines > 0:
        replacement += "\n%" * newlines
    return replacement


def _ensure_graphicx_line_preserving(text: str) -> str:
    """Ensure `graphicx` is loaded on the `\\begin{document}` line without adding newlines."""
    if _GRAPHICX_LOADED_RE.search(text):
        return text
    match = next(uncommented(_BEGIN_DOC_RE, text), None)
    if match is None:
        return text
    return text[: match.start()] + "\\usepackage{graphicx}" + text[match.start() :]


def prerender_snapshot(
    main: Path,
    snapshot: Path,
    cache_dir: Path,
    stop: threading.Event | None = None,
    *,
    project_id: str | None = None,
    digests: dict[Path, bytes] | None = None,
) -> DiagramPatch:
    """Pre-render complex inline diagrams inside `snapshot` to cached vector SVGs.

    Returns a `DiagramPatch` whose `.restore()` restores modified `.tex` files
    after conversion so `webmap.publish()` verifies original source checksums.
    """
    patch = DiagramPatch(originals={})
    if os.environ.get("TEXBANG_WEB_DIAGRAMS", "1").strip().lower() in {"0", "false", "off"}:
        return patch
    ensure_tex_on_path()
    cairo_bin = shutil.which("pdftocairo")
    if not cairo_bin:
        return patch

    try:
        main_raw = main.read_bytes()
        main_text = main_raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return patch

    # Scan main and all snapshot .tex/.ltx/.inc files for eligible diagrams.
    tex_files: list[Path] = []
    for path in sorted(snapshot.rglob("*")):
        if path.is_file() and not path.is_symlink() and path.suffix.lower() in {".tex", ".ltx", ".inc"}:
            tex_files.append(path)

    file_matches: list[tuple[Path, str, list[_Match]]] = []
    original_bytes = {}
    total_matches = 0
    for path in tex_files:
        try:
            raw = main_raw if path == main else path.read_bytes()
            text = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        found = find_eligible_diagrams(text)
        if found:
            remaining = _MAX_DIAGRAMS_PER_BUILD - total_matches
            if remaining <= 0:
                break
            found = found[:remaining]
            original_bytes[path] = raw
            file_matches.append((path, text, found))
            total_matches += len(found)

    if not file_matches:
        return patch

    preamble, engine = _build_standalone_preamble(main_text)
    if engine == "pdflatex" and any(webassets.CJK_RE.search(m.snippet) for _, _, ms in file_matches for m in ms):
        engine = "xelatex"
        if "\\usepackage{xeCJK}" not in preamble:
            preamble = preamble.replace(
                "\\documentclass[border=2pt]{standalone}\n",
                "\\documentclass[border=2pt]{standalone}\n\\usepackage{xeCJK}\n",
                1,
            )

    engine_bin = shutil.which(engine) or shutil.which("pdflatex")
    if not engine_bin:
        return patch

    namespace = hashlib.sha256(os.fsencode(project_id or snapshot.resolve())).hexdigest()[:24]
    diag_cache = cache_dir / "web-diagrams" / namespace
    diag_out_dir = main.parent / _DIAGRAM_DIRNAME
    if digests is None:
        digests = {
            p.relative_to(snapshot): hashlib.sha256(p.read_bytes()).digest()
            for p in snapshot.rglob("*") if p.is_file() and not p.is_symlink()
            and _DIAGRAM_DIRNAME not in p.relative_to(snapshot).parts
        }
    # Binary path and stat distinguish installations and updated engines.
    tools = [(name, os.stat(name).st_mtime_ns, os.stat(name).st_size) for name in (engine_bin, cairo_bin)]
    base = hashlib.sha256(json.dumps([
        "webdiag-v2", tools, main.parent.relative_to(snapshot).as_posix(),
        names_digest(digests), preamble,
    ]).encode()).digest()
    jobs = {}
    match_keys = {}
    for path, _, found in file_matches:
        for item in found:
            key = hashlib.sha256(base + item.snippet.encode()).hexdigest()
            match_keys[path, item.start] = key
            jobs[key] = item.snippet

    rendered = {}
    with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as pool:
        futures = {
            key: pool.submit(
                _render_cached, diag_cache, key, digests,
                engine_bin=engine_bin, cairo_bin=cairo_bin, preamble=preamble,
                snippet=snippet, workdir=main.parent, snapshot=snapshot, stop=stop,
            )
            for key, snippet in jobs.items()
        }
        for key, future in futures.items():
            try:
                svg = future.result()
            except Exception:
                continue
            if svg:
                rendered[key] = svg
    for suffix in (".svg", ".json"):
        webassets._prune_cache(diag_cache, suffix, _MAX_CACHE_FILES)

    # Splice successfully rendered SVGs into snapshot `.tex` files while preserving line numbers.
    spliced_any = False
    for path, text, found in file_matches:
        pieces: list[str] = []
        cursor = 0
        changed = False
        for item in found:
            key = match_keys[(path, item.start)]
            if key not in rendered:
                continue
            svg = rendered[key]
            filename = "diag-" + hashlib.sha256(svg).hexdigest()[:24] + ".svg"
            write_atomically(diag_out_dir / filename, svg, durable=False)
            rel_svg = f"{_DIAGRAM_DIRNAME}/{filename}"
            pieces.append(text[cursor : item.start])
            pieces.append(_line_preserving_replacement(rel_svg, item.snippet))
            cursor = item.end
            changed = True
            patch.rendered_count += 1
        if changed:
            pieces.append(text[cursor:])
            new_text = "".join(pieces)
            if path == main:
                new_text = _ensure_graphicx_line_preserving(new_text)
            patch.originals[path] = original_bytes[path]
            path.write_text(new_text, encoding="utf-8")
            spliced_any = True

    if spliced_any and main not in patch.originals:
        updated_main = _ensure_graphicx_line_preserving(main_text)
        if updated_main != main_text:
            patch.originals[main] = main_raw
            main.write_text(updated_main, encoding="utf-8")

    return patch
