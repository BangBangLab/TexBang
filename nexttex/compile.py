"""Compiling LaTeX fast enough that the preview feels live.

A compile runs every time typing pauses, so the budget is about a second.
Three decisions get it there.

**Only rebuild what changed.** A document that uses `\\include` can be
compiled one chapter at a time with `\\includeonly`, which on a
seven-chapter dissertation halves the work. Whether that applies is
detected from the source, never assumed.

**Only run the bibliography when citations changed.** bibtex or biber,
whichever the document asks for, and latexmk's reruns after it, dominate a
full build. Reference resolution matters when the bibliography moves, not
on every keystroke, so the expensive path is triggered by what the edit
touched, and by a fast pass whose log says a key it could not resolve is
one the last full pass could.

**Never let two runs share a build directory.** A new keystroke kills the
run in flight -- the whole process group, because latexmk spawns children
that outlive it otherwise -- before starting the next.  A pass killed that
way stops wherever it was, which can be half way through its `.aux`, so
the files it would have handed to the next pass are put back as they were
before it started (`CompileScheduler._restore`).

The one non-obvious mechanism here is the stand-in main file. `\\includeonly`
has to sit in the preamble, so scoping a build to one chapter means either
editing the user's main file on every keystroke or compiling something else.
Editing it is not acceptable: the editor would see its own file change under
it, and every keystroke would dirty the git working tree. So the compiler
writes its entry under the build directory and keeps the document directory
as the working directory. Under `-jobname=<main>` the aux files, PDF and SyncTeX map
all keep their usual names and stay shared with a full build.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable

from .childenv import without_secrets
from .deps import uncommented
from .atomic import write_atomically
from .preamble_cache import (
    PreambleCache,
    SUPPORTED_FMT_ENGINES,
    is_format_load_failure,
    preamble_fingerprint,
    split_preamble,
    write_body_shadow,
)
from .proctree import descendants, end_tree
from .rename import CITE_CALL_MULTILINE
from .safepath import safe_archive_relpath
from .texscan import strip_comments
from .tools import openin_policy
from .latexlog import Diagnostic, ParsedLog, parse as parse_log

logger = logging.getLogger(__name__)

#: The stand-in written beside a document when only part of it is being
#: built.  Named after the document rather than the project: a project can
#: have several documents building at once now -- a dissertation and its
#: supplementary information -- and one shared stand-in would have each
#: scoping build overwrite the other's, silently compiling the wrong body.
SHADOW_PREFIX = ".nexttex-preview"


def shadow_name(main: Path) -> str:
    return f"{SHADOW_PREFIX}-{main.stem}.tex"


#: What the stand-in was called when a project could only build one
#: document.  Kept solely so an upgrade can delete the file it left behind.
LEGACY_SHADOW = f"{SHADOW_PREFIX}.tex"

# TeX wraps its log at 79 columns by default, splitting messages and paths
# mid-word.  Raising the limit is what lets latexlog.py read whole lines
# instead of stitching fragments back together.
LOG_ENV = {
    "max_print_line": "1000",
    "error_line": "254",
    "half_error_line": "238",
    # Ask the engine not to read files outside the project.  Passed for the
    # engines that honour it, and *not* relied on, because the one this was
    # tested against does not.
    #
    # pdfTeX 3.141592653-2.6-1.40.29 (TeX Live 2026), kpathsea 6.4.2:
    # `kpsewhich --var-value=openin_any` reports the value back correctly, and
    # the engine then ignores it.  `\input{/etc/hostname}` put the file in the
    # PDF under "a", under "r" and under "p" alike, set through the
    # environment and through a `texmf.cnf` on `TEXMFCNF`; even "r", which
    # only forbids dotfiles, read a dotfile.  So this line is defence for
    # somebody else's installation and must not be described as a fence here.
    #
    # What *is* enforced everywhere tested is the other direction:
    # `openout_any` defaults to paranoid, so a document cannot write outside
    # the project.  That asymmetry is the whole shape of the remaining
    # problem, and it is written up in the tracker rather than papered over:
    # a document can read anything this user can read and write it into a
    # file *inside* the project, which on a shared project is then gossiped
    # to every peer.
    "openin_any": "p",
}

INCLUDE_RE = re.compile(r"\\include\{([^}]*)\}")
INCLUDEONLY_RE = re.compile(r"^%?[ \t]*\\includeonly\{[^}]*\}[ \t]*\r?$", re.M)


def _class_end(source: str) -> int | None:
    """Find the insertion point in one forward pass, even with a missing ]."""
    i, size = 0, len(source)
    command = "\\documentclass"
    phase = "search"
    depth = 0
    while i < size:
        c = source[i]
        if c == "%":
            end = source.find("\n", i)
            i = size if end < 0 else end + 1
            continue
        if phase == "search" and source.startswith(command, i):
            i += len(command)
            if i < size and source[i].isalpha():
                continue
            phase = "options"
            continue
        if c == "\\":
            i += 2  # escaped percent, escaped delimiter, or control sequence
            continue
        if phase == "brackets":
            if c == "{":
                depth += 1
            elif c == "}" and depth:
                depth -= 1
            elif c == "]" and not depth:
                phase = "class"
        elif phase in ("options", "class") and not c.isspace():
            if phase == "options" and c == "[":
                phase = "brackets"
            elif c == "{":
                phase = "name"
            else:
                return None
        elif phase == "name" and c == "}":
            i += 1
            while i < size and source[i] in " \t\r":
                i += 1
            return i + int(source.startswith("\n", i))
        i += 1
    return None


# Edits that make a one-pass build insufficient.  Citations and labels need
# the bibliography and the aux file to catch up; preamble changes can alter
# anything downstream.
# What forces the slow path is a change in the set of cross-reference
# targets or the sequence of citation keys, not the mere presence of one.  Testing
# "does this file contain \\cite" puts every real chapter on the slow path
# forever, because every real chapter cites something.  A \\ref to a label
# that already exists resolves from the previous run's .aux on the fast
# path. Reordering existing citations can change their bibliography numbers.
# Above this, a preview of the whole document stops feeling immediate and
# NextTex starts typesetting only the chapter being edited.
SCOPE_ABOVE_MS = 2000.0

# When no whole-document fast pass has been timed yet (right after a cold
# full build), scope the very first chapter edit once the full build clearly
# exceeds this threshold instead of spending an extra unscoped full pass.
SCOPE_FULL_ABOVE_MS = SCOPE_ABOVE_MS * 3

# Above this, a full pass is too long to run for a keystroke when all it
# would add is the bibliography; see `CompileScheduler._citations_only`.
TYPING_FULL_ABOVE_MS = 5000.0

CITE_KEYS = CITE_CALL_MULTILINE
LABEL_KEYS = re.compile(r"\\label\s*\{([^}]*)\}")
PREAMBLE_CHANGE = re.compile(
    r"\\(?:usepackage|documentclass|newcommand|renewcommand|providecommand"
    r"|bibliography|addbibresource|printbibliography|include|input)\b"
)


def structure_fingerprint(text: str) -> tuple[str, ...]:
    """Every line that loads, defines or pulls in something, as written.

    What the commands say, not whether one is there: an edit that changes
    what a file `\\input`s or how it defines a macro needs a full pass, and
    prose typed beside such a line does not.  This compared the first
    `re.Match` on each side with `!=`, and two matches are never equal, so
    any file holding one of these commands took a full pass on every edit.
    """
    return tuple(
        line.strip() for line in text.splitlines() if PREAMBLE_CHANGE.search(line)
    )


def reference_fingerprint(text: str) -> tuple[tuple[str, ...], frozenset[str]]:
    """The citation keys and label names a file defines or refers to."""
    cites = tuple(
        key.strip() for match in uncommented(CITE_KEYS, text)
        for key in match.group(1).split(",") if key.strip()
    )
    labels = {k.strip() for k in LABEL_KEYS.findall(text)}
    return cites, frozenset(labels)


class Outcome(str, Enum):
    OK = "ok"
    ERRORS = "errors"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    NO_ENGINE = "no_engine"


#: The engines a document may ask for.  Everything downstream, the log
#: parser, synctex and the `.aux` files, is the same for all of them; what
#: differs is the binary and which latexmk switch names it.
ENGINES = ("pdflatex", "xelatex", "lualatex", "bangtex")
DEFAULT_ENGINE = "pdflatex"
#: latexmk's mode switch and command option for each engine.  Checked
#: against latexmk 4.88's own help, where `-pdfxe` and `-pdflua` select
#: the engine and `-pdfxelatex=` and `-pdflualatex=` say how to run it.
#: BangTex is XeTeX-derived and uses the `-pdfxe` pipeline (XDV -> xdvipdfmx).
LATEXMK_ENGINE = {
    "pdflatex": ("-pdf", "-pdflatex"),
    "xelatex": ("-pdfxe", "-pdfxelatex"),
    "lualatex": ("-pdflua", "-pdflualatex"),
    "bangtex": ("-pdfxe", "-pdfxelatex"),
}

#: `% !TeX program = xelatex`, the line every other editor honours, in its
#: TeXShop spelling `TS-program` as well.  Only the first lines of the main
#: file are read, so a mention deep in a comment does not count.
MAGIC_PROGRAM = re.compile(
    r"^\s*%\s*!\s*TeX\s+(?:TS-)?program\s*=\s*([A-Za-z]+)", re.I | re.M
)
MAGIC_LINES = 20


#: `--version` answers, per engine, for the life of the process.  An
#: engine does not change under a running server, and asking on every
#: build would be a process spawn per keystroke pause.
_VERSIONS: dict[str, str] = {}


def engine_version(engine: str) -> str:
    """The first line `<engine> --version` prints, or "" when it cannot be
    run.  Cached; call it off the loop the first time."""
    if engine in _VERSIONS:
        return _VERSIONS[engine]
    try:
        out = subprocess.run(
            [engine, "--version"], capture_output=True, text=True, encoding="utf-8", timeout=10,
            errors="replace",
        )
        lines = (out.stdout or out.stderr or "").strip().splitlines()
        found = lines[0].strip() if lines else ""
    except (OSError, subprocess.SubprocessError):
        found = ""
    _VERSIONS[engine] = found
    return found


def engine_in(main_source: str) -> str:
    """The engine a `% !TeX program` line names, or "" when there is none
    or it names something NextTex does not run."""
    head = "\n".join(main_source.splitlines()[:MAGIC_LINES])
    found = MAGIC_PROGRAM.search(head)
    if not found:
        return ""
    name = found.group(1).lower()
    return name if name in ENGINES else ""


def needs_xelatex(
    main_source: str,
    project_root: Path | None = None,
    *,
    workdir: Path | None = None,
    include_fontspec: bool = False,
    check_cjk: bool = False,
) -> bool:
    """Return True when the document preamble (or a local `.cls`) needs XeLaTeX."""
    preamble = main_source.partition(r"\begin{document}")[0]
    pattern = _XELATEX_WITH_FONTSPEC if include_fontspec else CHINESE_ENGINE
    if next(uncommented(pattern, preamble), None):
        return True
    if project_root is not None and _local_class_needs_xelatex(
        preamble, project_root, workdir, pattern=pattern,
    ):
        return True
    if check_cjk and _CJK_RE.search(strip_comments(preamble)):
        return True
    return False


def engine_for(
    main_source: str,
    setting: str = "",
    project_root: Path | None = None,
    *,
    workdir: Path | None = None,
) -> str:
    """Honor an explicit engine first; select XeLaTeX for Unicode Chinese classes."""
    comment_engine = engine_in(main_source)
    setting_engine = setting if setting in ENGINES else ""
    if comment_engine == "xelatex" and setting_engine == "bangtex":
        # BangTex is a drop-in XeLaTeX replacement: honour an explicit BangTex
        # project setting even on templates carrying `% !TeX program = xelatex`.
        return "bangtex"
    requested = comment_engine or setting_engine
    if requested:
        return requested
    if needs_xelatex(main_source, project_root, workdir=workdir):
        return "xelatex"
    return DEFAULT_ENGINE


CHINESE_ENGINE = re.compile(
    r"\\(?:(?:documentclass|LoadClass|LoadClassWithOptions)\s*(?:\[[^\]]*\]\s*)?\{\s*ctex(?:art|rep|book|beamer)\s*\}"
    r"|(?:usepackage|RequirePackage|RequirePackageWithOptions)\s*(?:\[[^\]]*\]\s*)?"
    r"\{\s*(?:[^{},]+,\s*)*(?:ctex|xeCJK)\s*(?=[,}]))"
)
_XELATEX_WITH_FONTSPEC = re.compile(
    r"\\(?:(?:documentclass|LoadClass|LoadClassWithOptions)\s*(?:\[[^\]]*\]\s*)?\{\s*ctex(?:art|rep|book|beamer)\s*\}"
    r"|(?:usepackage|RequirePackage|RequirePackageWithOptions)\s*(?:\[[^\]]*\]\s*)?"
    r"\{\s*(?:[^{},]+,\s*)*(?:ctex|xeCJK|fontspec|unicode-math)\s*(?=[,}]))"
)
_CJK_RE = re.compile(
    r"[\u2e80-\u312f\u31a0-\u31ef\u3400-\u9fff\uf900-\ufaff\uff00-\uffef\U00020000-\U000323af]"
)

_CLASS_USE = re.compile(
    r"\\(?:documentclass|LoadClass|LoadClassWithOptions)\s*(?:\[[^\]]*\]\s*)?\{\s*([A-Za-z0-9_./-]+)\s*\}"
)
_LOCAL_CLS_MAX_BYTES = 256 * 1024
_LOCAL_CLS_MAX_DEPTH = 3


def _read_local_cls(name: str, base: Path, search_dirs: list[Path]) -> str:
    stem = name[:-4] if name.endswith(".cls") else name
    rel = safe_archive_relpath(f"{stem}.cls") if stem else None
    if rel is None:
        return ""
    for directory in search_dirs:
        try:
            candidate = (directory / rel).resolve()
            if not candidate.is_relative_to(base) or not candidate.is_file():
                continue
            with candidate.open("rb") as handle:
                return handle.read(_LOCAL_CLS_MAX_BYTES).decode("utf-8", errors="replace")
        except OSError:
            continue
    return ""


def _local_class_needs_xelatex(
    preamble: str,
    project_root: Path,
    workdir: Path | None = None,
    *,
    pattern: re.Pattern[str] = CHINESE_ENGINE,
) -> bool:
    """Inspect project-local `.cls` files (up to a small depth) for ctex/xeCJK."""
    try:
        base = project_root.resolve()
    except OSError:
        return False
    search_dirs: list[Path] = []
    if workdir is not None:
        try:
            resolved_work = workdir.resolve()
            if resolved_work.is_relative_to(base):
                search_dirs.append(resolved_work)
        except OSError:
            pass
    if base not in search_dirs:
        search_dirs.append(base)

    seen: set[str] = set()
    frontier = preamble
    for _ in range(_LOCAL_CLS_MAX_DEPTH):
        match = next(uncommented(_CLASS_USE, frontier), None)
        if not match:
            return False
        name = match.group(1).strip()
        if not name or name in seen:
            return False
        seen.add(name)
        text = _read_local_cls(name, base, search_dirs)
        if not text:
            return False
        if next(uncommented(pattern, text), None):
            return True
        frontier = text
    return False



#: MiKTeX's engines install a missing package on the fly, and ask first in a
#: window of their own: on the owner's laptop on 24 September 2026 a build
#: sat behind a "Package Installation" dialog for its whole timeout. With
#: this the build fails at once on the missing file, which NextTex reads,
#: and the Build drawer's Install is how a package arrives.
NO_INSTALLER = "--disable-installer"

#: The log widths `LOG_ENV` sets, as options, because MiKTeX reads no
#: `max_print_line` from the environment: on the owner's laptop on 13
#: November 2026 a missing package's "Emergency stop." came through as
#: rows reading "Eme" and "==", the 79th column cutting each message off
#: after a long Windows path.  Checked against MiKTeX's own pdftex manual.
MIKTEX_LOG = (
    f"--max-print-line={LOG_ENV['max_print_line']}",
    f"--error-line={LOG_ENV['error_line']}",
    f"--half-error-line={LOG_ENV['half_error_line']}",
)
MIKTEX_FLAGS = (NO_INSTALLER, *MIKTEX_LOG)
ROOT = Path(__file__).resolve().parent.parent


def is_miktex(engine: str, env: dict[str, str]) -> bool:
    """Whether the engine this build will run is MiKTeX's."""
    found = shutil.which(engine, path=env.get("PATH"))
    return bool(found) and "miktex" in found.lower()


def has_perl(env: dict[str, str]) -> bool:
    return shutil.which("perl", path=env.get("PATH")) is not None

@dataclass
class CompileResult:
    outcome: Outcome
    log: ParsedLog | None
    pdf: Path | None
    duration: float
    scope: str          # "full" or the chapter stem the build was limited to
    engine_pass: str    # "fast" (one engine run) or "full" (latexmk, which runs bibtex or biber as the document asks)
    engine: str = DEFAULT_ENGINE   # which of ENGINES ran, or was asked for and not found
    #: "off" when the project does not ask for shell escape, "asked" when
    #: it does and this machine has not allowed it, "on" when the flag
    #: was passed.  The drawer draws the question from "asked".
    shell_escape: str = "off"
    #: The engine's own first line for `--version`, "pdfTeX
    #: 3.141592653-2.6-1.40.29 (TeX Live 2026)", read once per engine per
    #: process.  Beside the log and in the bug report, so a build that
    #: differs between two machines can be explained without asking.
    engine_version: str = ""
    #: The build wrote no PDF, as pdfTeX does when it stops on a fatal
    #: error, and the one on disk is the last build's, put back.
    pdf_kept: bool = False
    #: Why the build was cleaned and run again on its own, or "".  The
    #: agent's report says so, so it does not go looking for a fault in
    #: the writer's source that a damaged build file caused.
    recovered: str = ""
    #: Why a full pass was full, in the order the reasons arose: "main
    #: file edited", "structure changed in chapters/intro.tex" and the
    #: rest of `CompileScheduler._require_full`'s callers, or "forced" and "clean"
    #: from the caller. Empty for a fast pass. The diagnostics log's build
    #: line carries it, because thesis edits ran whole-document passes in
    #: November, 906 s of them cancelled, and nothing said why.
    full_because: tuple[str, ...] = ()
    #: For a timeout, which limit stopped it: "stalled" when the build
    #: directory stopped changing for `CompileScheduler.timeout` seconds,
    #: "ceiling" when it was still changing at `CompileScheduler.ceiling`.
    #: The agent's report says which, since the two mean different things.
    stopped: str = ""
    # Private evidence for publishing a versioned export; never part of the preview payload.
    exit_code: int | None = None
    input_stamps: dict | None = None

    def as_dict(self, diagnostics: list | None = None) -> dict:
        """`diagnostics`, when given, are the ones to send in place of the
        log's whole list; the counts are still the whole log's."""
        return {
            "outcome": self.outcome.value,
            "durationMs": round(self.duration * 1000),
            "scope": self.scope,
            "enginePass": self.engine_pass,
            "engine": self.engine,
            "shellEscape": self.shell_escape,
            "engineVersion": self.engine_version,
            "pdfKept": self.pdf_kept,
            "recovered": self.recovered,
            "stopped": self.stopped,
            "pdf": str(self.pdf) if self.pdf else None,
            **(self.log.as_dict(diagnostics) if self.log else
               {"diagnostics": [], "errorCount": 0, "warningCount": 0, "rawTail": ""}),
        }


def _finished_pdf(path: Path) -> bool:
    """Whether a PDF ends the way every finished one does.

    A build cancelled mid-page leaves a file with no `%%EOF`, which is
    half a document; the kept one is better than that.
    """
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 1024))
            return b"%%EOF" in handle.read()
    except OSError:
        return False


#: What a job's name is followed by when the rest has a dot of its own.
#: Anything else with a second dot, `main.v2.aux`, is another job's.
_TWO_PART = frozenset({
    "run.xml", "synctex.gz", "synctex(busy)", "kept.pdf", "kept.synctex.gz",
})

#: A job's files that record a pass rather than feed the next one: the
#: output, the log and the recorder's list.  Left out of what a cancelled
#: build puts back, since nothing reads them into a pass and the three big
#: ones would be copied on every keystroke for nothing.
_NOT_STATE = frozenset({
    "pdf", "kept.pdf", "log", "fls", "synctex.gz", "synctex(busy)", "nexttex-scope",
    "kept.synctex.gz", "xdv", "dvi",
})


#: What a clean build keeps of a job: the PDF and what goes with it, so
#: the preview has pages to show while the clean build runs.
_KEPT_BY_CLEAN = frozenset({
    "pdf", "kept.pdf", "synctex.gz", "kept.synctex.gz", "nexttex-scope",
})

#: Errors that name a file a previous pass wrote.  Only acted on when the
#: file they point at is in the build directory, because "File ended
#: while scanning" is also what an unclosed brace in the writer's own
#: text says.
_TORN_ERRORS = (
    "File ended while scanning",
    "Text line contains an invalid character",
    "Runaway argument",
)


def job_files(build_dir: Path, jobname: str) -> list[Path]:
    """Every file in the build directory that belongs to this job.

    Two documents share a build directory, told apart by jobname, so this
    is the list anything that rewrites or removes a job's files works
    from; `si.aux` is never touched on behalf of `main`.
    """
    prefix = jobname + "."
    try:
        entries = list(os.scandir(build_dir))
    except OSError:
        return []
    found: list[Path] = []
    for entry in entries:
        if not entry.name.startswith(prefix):
            continue
        rest = entry.name[len(prefix):]
        if "." in rest and rest not in _TWO_PART:
            continue
        try:
            if entry.is_file():
                found.append(Path(entry.path))
        except OSError:
            continue
    return found


@dataclass
class ProjectPaths:
    root: Path
    main: Path
    build_dir: Path

    @property
    def jobname(self) -> str:
        return self.main.stem

    @property
    def pdf(self) -> Path:
        return self.build_dir / f"{self.jobname}.pdf"

    @property
    def kept_pdf(self) -> Path:
        """Where the last build's PDF waits while the engine runs.

        pdfTeX deletes its output when it stops on a fatal error, which an
        unclosed brace is, so a build that failed that way used to take the
        last good pages with it and leave the preview with nothing
        (Q-066).  The PDF is moved aside before the engine starts, under
        this name, and moved back if the engine wrote none.  Moved, not
        linked: the engine rewrites its output in place, so a second name
        for the same file would be truncated with it.
        """
        return self.build_dir / f"{self.jobname}.kept.pdf"

    @property
    def synctex(self) -> Path:
        """The map from the PDF's pages to the source, beside the PDF."""
        return self.build_dir / f"{self.jobname}.synctex.gz"

    @property
    def kept_synctex(self) -> Path:
        """Where the kept PDF's map waits with it.

        The engine that deletes its PDF on a fatal error deletes this too,
        so the kept pages came back without one and SyncTeX answered
        nothing about them, in either direction."""
        return self.build_dir / f"{self.jobname}.kept.synctex.gz"

    def shown_pdf(self) -> Path | None:
        """The PDF to show: the build's, or the kept one while it runs."""
        for candidate in (self.pdf, self.kept_pdf):
            if candidate.exists():
                return candidate
        return None

    def mapped_pdf(self) -> Path:
        """The PDF to ask SyncTeX about: the build's, or the kept one while
        a build runs.

        The engine writes its map under another name until it finishes, so
        while it runs the build's PDF has no map and the kept one has its
        own. A settling build starts the moment the fast pass before it
        lands, and the fast pass's forward search, asked a moment later,
        found no map at all: the page did not follow the writing until the
        settling build, seconds later, had finished as well."""
        if not self.synctex.exists() and self.kept_synctex.exists():
            return self.kept_pdf
        return self.pdf

    @property
    def log(self) -> Path:
        return self.build_dir / f"{self.jobname}.log"

    @property
    def workdir(self) -> Path:
        """Where the engine runs: the document's own directory.

        A document in a subfolder used to be compiled from the project
        root, so its `\\input`, `\\graphicspath` and `\\usepackage` of a
        local style resolved against the root, silently, and a root copy
        of a style shadowed the one beside the document.  Running from the
        document's directory is what `pdflatex x.tex` does by hand; the
        root stays reachable through `search_env`, so a root-relative path
        that worked before still works.
        """
        return self.main.parent

    def search_env(self) -> dict[str, str]:
        """TEXINPUTS, BIBINPUTS and BSTINPUTS naming the document's directory
        and then the project root, with the trailing separator that keeps
        the installation's own search path after them."""
        both = f"{self.workdir}{os.pathsep}{self.root}{os.pathsep}"
        return {"TEXINPUTS": both, "BIBINPUTS": both, "BSTINPUTS": both}

    @property
    def shadow_dir(self) -> Path:
        return self.build_dir / "_nexttex_shadow"

    @property
    def shadow(self) -> Path:
        # Placed under `build_dir/_nexttex_shadow/` with a non-dot filename so
        # Kpathsea `openin_any=p` (which rejects dotfiles on TeX Live 2023+)
        # permits reading it while keeping the source tree clean of temporary
        # preview files.
        token = hashlib.sha256(os.fsencode(self.main)).hexdigest()[:24]
        return self.shadow_dir / f"texbang_{token}.tex"


def supports_partial(main_source: str) -> bool:
    """Can this document be compiled one chapter at a time?

    Only if it actually uses `\\include`.  `\\input` cannot be scoped this
    way, and guessing wrong produces a document missing its body.
    """
    return next(uncommented(INCLUDE_RE, main_source), None) is not None


def included_targets(main_source: str) -> list[str]:
    return [match.group(1) for match in uncommented(INCLUDE_RE, main_source)]


def chapter_for(path: Path, root: Path, targets: list[str]) -> str | None:
    """Which `\\include` target, if any, does this file belong to?"""
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError:
        return None
    stem = rel.with_suffix("").as_posix()
    # An exact match wins outright.
    for target in targets:
        if stem == target:
            return target
    # Otherwise the file may be a companion of an included one -- a
    # chapter's supporting information sitting beside it.  Match on the
    # containing directory, longest first, so a file under
    # chapters/02_theory/ is not attributed to chapters/01_introduction
    # merely because both live under chapters/.
    #
    # A tie is not an answer. With `chapters/01_intro`, `chapters/02_theory`
    # and so on all sharing one directory, every helper file under
    # `chapters/` matched all of them equally and the loop returned
    # whichever came first, which is the first chapter. A fast build was
    # then scoped to a chapter the edited file has nothing to do with: the
    # writer's change was not in the pages that came back, and nothing said
    # why. Flat chapters are the ordinary layout, so this was the ordinary
    # case rather than an edge of one.
    #
    # `None` means "not scoped", which the caller already handles by
    # building the whole document. Slower, and right.
    best: str | None = None
    best_depth = -1
    tied = False
    for target in targets:
        directory = target.rsplit("/", 1)[0] if "/" in target else None
        if not directory or not stem.startswith(directory + "/"):
            continue
        depth = len(directory)
        if depth > best_depth:
            best, best_depth, tied = target, depth, False
        elif depth == best_depth:
            tied = True
    return None if tied else best


def write_shadow(paths: ProjectPaths, only: str | None) -> Path:
    """Write the stand-in main file, scoped to one chapter or to everything.

    Returns the file to hand the engine -- the real main file when no
    scoping is needed, so an ordinary full build touches nothing extra.
    """
    if only is None:
        return paths.main

    source = paths.main.read_text(encoding="utf-8", errors="replace")
    directive = f"\\includeonly{{{only}}}"
    if INCLUDEONLY_RE.search(source):
        source = INCLUDEONLY_RE.sub(lambda _m: directive, source, count=1)
    else:
        after = _class_end(source)
        if after is None:
            # No \documentclass means this is not a compilable main file;
            # fall back rather than produce something broken.
            return paths.main
        lead = "" if source[:after].endswith("\n") else "\n"
        source = source[:after] + lead + directive + "\n" + source[after:]

    paths.shadow.parent.mkdir(parents=True, exist_ok=True)
    paths.shadow.write_text(source, encoding="utf-8")
    return paths.shadow


class BuildQueue:
    """One build at a time across a project, the document on screen first.

    Each `CompileScheduler` already serialises itself and supersedes its own
    in-flight build. What it cannot know is that a project now has several,
    and that two of them running at once would put two `latexmk` processes in
    one build directory writing `.fdb_latexmk` and biber's temporary files
    over each other -- a class of bug that surfaces once a year and takes a
    day to find.

    So builds queue, and the visible tab jumps the queue. Wall-clock latency
    for the document somebody is actually looking at is the only latency that
    is felt, and going first serves that better than going in parallel does.

    No preemption: a running build is never abandoned for a newer one of a
    *different* document. Superseding a build of the *same* document is the
    scheduler's own business and still happens, before the queue is joined --
    see `ProjectSession.compile`, which cancels before it waits, because a
    request that queued first would otherwise be waiting for a slot held by
    the very build it means to replace.
    """

    def __init__(self, limit: int = 1) -> None:
        #: Raise to allow genuine parallelism. One is a deliberate default
        #: rather than a limitation of the design.
        self._limit = max(1, limit)
        self._active = 0
        self._waiting: list[tuple[int, int, asyncio.Future]] = []
        self._sequence = 0

    @property
    def active(self) -> int:
        return self._active

    @property
    def waiting(self) -> int:
        return len(self._waiting)

    async def _acquire(self, priority: bool, background: bool = False) -> None:
        # `not self._waiting` matters: without it a new arrival would step in
        # front of a queue that has already formed, and a background document
        # under steady typing would never build at all.
        if self._active < self._limit and not self._waiting:
            self._active += 1
            return
        self._sequence += 1
        ticket: asyncio.Future = asyncio.get_running_loop().create_future()
        self._waiting.append((2 if background else 0 if priority else 1, self._sequence, ticket))
        # Priority first, then the order they arrived in.
        self._waiting.sort(key=lambda item: (item[0], item[1]))
        try:
            await ticket
        except asyncio.CancelledError:
            # Cancelled while waiting: drop the ticket. Cancelled *after* the
            # slot was handed over: give it straight back, or it is lost for
            # the life of the session.
            self._waiting = [item for item in self._waiting if item[2] is not ticket]
            if ticket.done() and not ticket.cancelled():
                self._release()
            raise

    def _release(self) -> None:
        # Never below nothing: one queue now lasts the life of the process
        # (`MACHINE_BUILDS`), and a slot given back twice must not open a
        # second one for good.
        self._active = max(0, self._active - 1)
        while self._waiting and self._active < self._limit:
            _, _, ticket = self._waiting.pop(0)
            # Done, or left by an event loop that has since closed, so
            # nobody is waiting on it: the slot goes to the next in line.
            if ticket.done() or ticket.get_loop().is_closed():
                continue
            # Handed over rather than taken: the slot is counted here, not
            # when the woken task resumes, so nothing can slip in between.
            self._active += 1
            ticket.set_result(None)
            return

    @asynccontextmanager
    async def slot(self, *, priority: bool = False, background: bool = False):
        await self._acquire(priority, background)
        try:
            yield
        finally:
            self._release()


def _machine_build_limit(env_value: str | None = None, cpu_count: int | None = None) -> int:
    """Concurrent builds allowed across all open projects on this host.

    Defaults to half the CPU cores (at least one). Operators can override
    via `NEXTTEX_MAX_BUILDS`, clamped to `[1, cpu_count]` so a misconfigured
    value never starves or oversubscribes the host.
    """
    cores = max(1, cpu_count if cpu_count is not None else (os.cpu_count() or 2))
    raw = os.environ.get("NEXTTEX_MAX_BUILDS", "") if env_value is None else env_value
    raw = raw.strip()
    if raw:
        try:
            parsed = int(raw)
        except ValueError:
            parsed = 0
        if parsed >= 1:
            return min(parsed, cores)
    return max(1, cores // 2)


#: Builds running at once across every project this install has open.
#: Each project already builds one document at a time (`BuildQueue`
#: above); nothing bounded the projects, so an always-on host with a
#: dozen shared projects receiving edits ran a dozen engines at once on a
#: machine somebody may also be writing on. Half the cores, at least one.
MACHINE_BUILDS = BuildQueue(limit=_machine_build_limit())


def _alive(pid: int) -> bool:
    """Whether `pid` is still running, a zombie counting as gone."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as stat:
            return stat.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


async def _outlived(pids: list[int], timeout: float = 3.0) -> None:
    """Wait for processes that were asked to end, then make them.

    Empty where there is no `/proc` to read, where `descendants` found
    nothing either.
    """
    deadline = time.monotonic() + timeout
    left = [pid for pid in pids if _alive(pid)]
    while left and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
        left = [pid for pid in left if _alive(pid)]
    for pid in left:
        try:
            os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        except OSError:
            pass


def progress_mark(build_dir: Path) -> tuple[int, int, int]:
    """What the build directory holds, as a value that changes when any
    file in it is written: the file count, their total size and the
    newest modification time.

    The watchdog compares two of these to tell a slow build from a stuck
    one.  On a copy of the thesis under a load of 190, a clean full build,
    three engine passes and biber, ran 123 s with the window cut to 10 s
    and was never stopped, while a build that hangs writes nothing; so
    "nothing changed for a while" needs no history of the document.
    Checked on Linux; Windows may report a file still being written with
    a stale size, which would only make a slow build look stalled sooner
    than it is, not keep a stuck one alive.  Only the top
    level is read: every pass writes its log, its PDF and its `.aux`
    there, bibtex and biber their `.blg` and `.bbl`, and `build_dir = "."`
    is accepted, so a recursive walk could be a walk of the whole project
    every two seconds.
    """
    count = size = newest = 0
    try:
        entries = list(os.scandir(build_dir))
    except OSError:
        return count, size, newest
    for entry in entries:
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
            stat = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        count += 1
        size += stat.st_size
        newest = max(newest, stat.st_mtime_ns)
    return count, size, newest


class CompileScheduler:
    """Serialises builds for one project.

    Exactly one build runs at a time.  A request arriving mid-build cancels
    the one in flight rather than queueing behind it, because by the time a
    superseded build finished, its PDF would already be stale.
    """

    #: How often the watchdog looks at the build directory, in seconds.
    WATCH_EVERY = 2.0

    def __init__(self, paths: ProjectPaths, timeout: float = 120.0,
                 allow_rc: bool = False,
                 engine_setting: Callable[[], str] | None = None,
                 shell_escape: Callable[[], str] | None = None,
                 ceiling: float = 20 * 60.0, pdf_exports=None):
        self.paths = paths
        self.pdf_exports = pdf_exports
        # A build is stopped when its build directory has not changed for
        # `timeout` seconds, or when it is still running at `ceiling`.
        # `timeout` was a limit on the whole build until 29 November 2026,
        # and the thesis's full passes, 111 to 119 s on a host with a load
        # of 190, began to cross it: every agent `compile` and every
        # Rebuild was killed at 120 s and its files put back, and each
        # retry started the same pass from nothing.  The ceiling is far
        # above any honest build and under the agent's one hour tool
        # limit, so a build that loops while writing is still ended.
        self.timeout = timeout
        self.ceiling = ceiling
        # Whether latexmk may read a `latexmkrc` out of the project.  See
        # `full_argv`.  Off unless the install's settings turn it on.
        self.allow_rc = allow_rc
        # The project's `engine` key, asked for at each build rather than
        # copied at construction, so a change on the settings card reaches
        # the next build and not the next restart.  The main file's own
        # `% !TeX program` line wins over it; see `engine_for`.
        self.engine_setting = engine_setting or (lambda: "")
        # "off", "asked" or "on", asked at each build for the same reason
        # as the engine: the answer changes when the writer presses Allow,
        # and the build after that press is the one they are waiting for.
        # The flag itself is only ever passed on "on"; see `full_argv`.
        self.shell_escape = shell_escape or (lambda: "off")
        # The engine the last build ran.  A different one next time means
        # the `.aux` files in the build directory were written by the
        # other engine, and a fast pass over them can leave stale numbers.
        self._last_engine: str | None = None
        # The shell-escape state of the last build.  latexmk decides from
        # its own database whether the sources changed and skips the engine
        # when they did not; the flag alone is not a change it notices, so
        # the first build after Allow ran nothing and the program the
        # document named still had not run.  A change here forces a full
        # pass with `-g`, and the need for it outlives a build that was
        # cancelled on the way: Allow schedules a build and a keystroke a
        # moment later replaces it, and the replacement is the one that
        # has to carry the flag through.  An engine change needs no `-g`:
        # latexmk sees a different command and reruns on its own.
        self._last_escape: str | None = None
        self._rerun_pending = False
        self._process: asyncio.subprocess.Process | None = None
        # The last process `cancel` stopped.  A run whose own process this
        # is was stopped, whatever its exit code and its generation say.
        self._stopped: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._generation = 0
        # Set when an edit touches citations, labels or the preamble; the
        # next build then takes the full path and clears it.
        self._needs_full = True   # the first build of a session always is
        # Why `_needs_full` was raised since it was last cleared, in order,
        # each reason once.
        self._full_because: list[str] = ["first build"]
        self._this_full_because: tuple[str, ...] = ()
        # Bumped every time that flag is raised.  A build reads it before it
        # starts and only clears the flag if nothing raised it again while
        # the build was running -- otherwise an edit made during an eight
        # second bibliography pass had its own full rebuild cancelled by the
        # build that started before it, and the citation stayed [?].
        self._full_mark = 1
        # How long one pdflatex pass over the whole document takes here.
        # Scoping the preview to a single chapter saves about 70 ms on a
        # twenty-page document -- not worth showing the writer a fragment --
        # so it only starts once a whole-document pass stops being quick.
        self._full_fast_ms: float | None = None
        # How long the last full pass of the whole document took, which
        # decides whether a keystroke may skip one; see `_citations_only`.
        self._full_ms: float | None = None
        # The citation and reference keys left undefined by the last full
        # pass.  A fast pass runs no bibtex, so a key it cannot resolve is
        # either one the bibliography does not hold, which a full pass
        # would leave undefined too, or one it does hold and the fast pass
        # simply could not reach: the difference between the two sets is
        # the second case, and it is what earns the next build a full
        # pass.  Comparing sets rather than asking "was anything
        # undefined" matters, because a genuinely misspelled key survives
        # every full pass and would otherwise make every keystroke a
        # latexmk run.
        self._unresolved_after_full: frozenset[str] | None = None
        self._chapter_citations: dict[str, tuple[str, ...]] = {}
        self._preamble_cache = PreambleCache(self.paths.build_dir, self.paths.jobname)
        self._warm_task: asyncio.Task[bool] | None = None
        self._warm_fp: str = ""

    def note_edit(
        self, path: Path, text: str | None = None, previous: str | None = None
    ) -> None:
        """Record what an edit touched, so the next build picks the right path.

        `previous` is the file's contents before the edit.  Without it the
        only safe answer is "rebuild everything", so the caller should pass
        it whenever it can -- that is the difference between a one-second
        preview and a two-second one on every keystroke.
        """
        name = self._named(path)
        if path.suffix.lower() == ".bib":
            self._require_full(f".bib edited: {name}")
            return
        if path.resolve() == self.paths.main.resolve():
            self._require_full("main file edited")
            return
        if text is None:
            self._require_full(f"no text given for {name}")
            return
        if previous is None:
            # No baseline to compare against; assume the worst once.
            self._require_full(f"no previous text for {name}")
            return
        if structure_fingerprint(text) != structure_fingerprint(previous):
            self._require_full(f"structure changed in {name}")
            return
        if reference_fingerprint(text) != reference_fingerprint(previous):
            self._require_full(f"references changed in {name}")

    def _named(self, path: Path) -> str:
        """A path as the project names it, for a reason in the log."""
        try:
            return path.resolve().relative_to(self.paths.root.resolve()).as_posix()
        except (ValueError, OSError):
            return path.name

    def _require_full(self, reason: str) -> None:
        self._needs_full = True
        self._full_mark += 1
        if reason not in self._full_because:
            self._full_because.append(reason)

    @staticmethod
    def _about_citations(reason: str) -> bool:
        return (
            reason in ("bibliography stale", "unresolved keys changed")
            or reason.startswith(("references changed in ", ".bib edited: "))
        )

    def _citations_only(self) -> bool:
        """Whether every reason the next build owes a full pass is about
        the bibliography and the cross references, and a full pass here is
        long enough that a keystroke should not wait for one.

        Those reasons leave the text the writer is typing correct in a fast
        pass, with a citation drawn as a question mark until the
        bibliography catches up, and the settling build after the fast pass
        runs the full one. From 17 to 30 November 2026 the thesis, with its
        bibliography stale, ran a full pass of 4 to 50 s on every
        keystroke, which the next keystroke cancelled: 1939 s thrown away,
        and a preview that did not move until the writer stopped. A short
        document keeps its full pass, which resolves the citation in the
        one build."""
        return (
            bool(self._full_because)
            and all(self._about_citations(reason) for reason in self._full_because)
            and self._full_ms is not None
            and self._full_ms > TYPING_FULL_ABOVE_MS
        )

    @property
    def needs_full(self) -> bool:
        """Whether the next build must be a full pass: the log of the last
        one said the citations or references it saw are not the ones its
        bibliography or `.aux` was built from.  The session reads this to
        decide whether a fast pass needs a settling build after it."""
        return self._needs_full

    async def cancel(self) -> None:
        """Stop the build in flight, including anything it spawned."""
        proc = self._process
        if proc is None or proc.returncode is not None:
            return
        self._stopped = proc
        # latexmk spawns pdflatex and biber; killing only the parent
        # leaves them writing into the build directory. The whole tree, on
        # either platform: see `nexttex/proctree.py`.
        below = descendants(proc.pid)
        end_tree(proc.pid)
        try:
            await asyncio.wait_for(proc.wait(), timeout=3)
        except asyncio.TimeoutError:
            end_tree(proc.pid, hard=True)
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except asyncio.TimeoutError:
                pass
        # latexmk going is not the engine going.  Until pdflatex has too,
        # the next build would open the `.aux` it still has open, and the
        # two would write the file at different offsets.
        await _outlived(below)

    def rediscover_inputs(self) -> None:
        """Tell latexmk to run the engine even if its previous list of inputs is current.

        Adding a file named by IfFileExists changes TeX's output without touching
        any file latexmk knew about. Use -g; a clean would also discard wanted aux data.
        """
        self._rerun_pending = True

    async def build(
        self, focus: Path | None = None, force_full: bool = False,
        clean: bool = False, typing: bool = False,
    ) -> CompileResult:
        """Compile, scoped to `focus`'s chapter when that is possible.

        `clean` first removes what earlier passes left for this document,
        its `.aux`, `.bbl`, latexmk's database and the rest, keeping only
        the PDF, and then runs a full pass: what Rebuild everything means,
        and what the agent's `compile` tool asks for with `clean`.

        A build whose files turn out to be damaged is cleaned and run
        again once, without being asked; see `_damaged`.

        `typing` is a build asked for by an edit: it takes a fast pass where
        the full one it is owed is only about citations; see
        `_citations_only`.
        """
        self._generation += 1
        generation = self._generation
        await self.cancel()

        async with self._lock:
            if generation != self._generation:
                # Superseded while waiting for the lock.
                return CompileResult(Outcome.CANCELLED, None, None, 0.0, "full", "fast")
            scope_before = self._set_aside_pdf()
            try:
                self._this_full_because = ()
                result = await self._run(focus, force_full, clean, typing)
                result.full_because = self._this_full_because
                if (
                    result.outcome in (Outcome.OK, Outcome.ERRORS)
                    and generation == self._generation
                ):
                    why = await asyncio.to_thread(self._damaged, result)
                    if why:
                        result = await self._run(None, True, True)
                        result.recovered = why
                        result.full_because = (why,)
            finally:
                kept = self._settle_pdf(scope_before)
            if kept:
                result.pdf = self.paths.pdf
                result.pdf_kept = True
            before, result.input_stamps = result.input_stamps, None
            if (self.pdf_exports is not None and before is not None
                    and generation == self._generation and result.outcome is Outcome.OK
                    and result.exit_code == 0 and result.scope == "full" and result.engine_pass == "full"
                    and result.log is not None and result.pdf and not result.pdf_kept):
                # The next TeX process can truncate these exact inodes. Copy the
                # finished files while holding the build lock; layout and splitting
                # run later from the immutable snapshot, outside it.
                try:
                    await asyncio.to_thread(self.pdf_exports.capture, self.paths, before)
                except OSError:
                    import logging
                    logging.getLogger(__name__).exception("Could not preserve this PDF export snapshot")
            return result

    async def copy_report_inputs(self, directory: Path, max_log_bytes: int) -> tuple[str, Path | None]:
        """Capture one settled build for checks that outlive the next edit.

        Both the PDF and the log may be truncated by the next TeX process.
        Only the copy needs the document lock. PDF inspection can then run
        independently of interactive builds.
        """
        def capture() -> tuple[str, Path | None]:
            with self.paths.log.open("rb") as log:
                log.seek(max(0, os.fstat(log.fileno()).st_size - max_log_bytes))
                text = log.read(max_log_bytes).decode("utf-8", errors="replace")
            if not self.paths.pdf.is_file():
                return text, None
            copy = directory / self.paths.pdf.name
            shutil.copy2(self.paths.pdf, copy)
            return text, copy

        async with self._lock:
            return await asyncio.to_thread(capture)

    def _set_aside_pdf(self) -> str | None:
        """Move the last PDF aside, and say what its scope marker read.

        None when there was nothing to move, or the move failed, which on
        Windows it can while something holds the file open: the build then
        goes ahead as it always did.
        """
        pdf, kept = self.paths.pdf, self.paths.kept_pdf
        if not pdf.exists():
            return None
        try:
            scope = self._scope_marker.read_text(encoding="utf-8")
        except OSError:
            scope = None
        try:
            os.replace(pdf, kept)
        except OSError:
            return None
        try:
            os.replace(self.paths.synctex, self.paths.kept_synctex)
        except OSError:
            # No map to keep, or none that can be moved: the pages come
            # back without one, as they did before there was this.
            self.paths.kept_synctex.unlink(missing_ok=True)
        return scope if scope is not None else ""

    def _settle_pdf(self, scope_before: str | None) -> bool:
        """After the engine: drop the kept PDF, or put it back.

        True when it was put back, because the engine wrote none.  Its
        scope marker goes back with it, so the download route still knows
        whether that PDF is the whole document.
        """
        pdf, kept = self.paths.pdf, self.paths.kept_pdf
        if pdf.exists() and (not kept.exists() or _finished_pdf(pdf)):
            kept.unlink(missing_ok=True)
            self.paths.kept_synctex.unlink(missing_ok=True)
            return False
        if not kept.exists():
            self.paths.kept_synctex.unlink(missing_ok=True)
            return False
        try:
            os.replace(kept, pdf)
        except OSError:
            return False
        # The kept pages' own map, over whatever the stopped pass wrote,
        # which describes pages the kept PDF does not have; and no map
        # rather than that one when the kept pages had none.
        try:
            if self.paths.kept_synctex.exists():
                os.replace(self.paths.kept_synctex, self.paths.synctex)
            else:
                self.paths.synctex.unlink(missing_ok=True)
        except OSError:
            pass
        if scope_before is not None:
            self._note_pdf_scope(scope_before)
        return True

    async def _run(
        self, focus: Path | None, force_full: bool, clean: bool = False,
        typing: bool = False, *, allow_fmt: bool = True,
    ) -> CompileResult:
        started = time.monotonic()
        generation = self._generation
        self.paths.build_dir.mkdir(parents=True, exist_ok=True)

        main_source = self.paths.main.read_text(encoding="utf-8", errors="replace")
        recovered = ""
        if not clean and await asyncio.to_thread(self._torn, main_source):
            # A file the last pass cut short, or two writers left holes
            # in: the engine would stop on it at \begin{document}, and
            # every later pass with it, so it goes before this one starts.
            clean = True
            recovered = f"{self.paths.jobname}.aux was damaged"
        if clean:
            if self._warm_task is not None and not self._warm_task.done():
                self._warm_task.cancel()
                try:
                    await self._warm_task
                except (asyncio.CancelledError, Exception):
                    pass
            await asyncio.to_thread(self._clean, main_source)
            force_full = True
            self._rerun_pending = True
        scope = "full"
        only = None
        slow_document = (
            (self._full_fast_ms is not None and self._full_fast_ms > SCOPE_ABOVE_MS)
            or (
                self._full_fast_ms is None
                and self._full_ms is not None
                and self._full_ms > SCOPE_FULL_ABOVE_MS
            )
        )
        if (
            focus is not None
            and supports_partial(main_source)
            and not force_full
            and slow_document
        ):
            target = chapter_for(focus, self.paths.workdir, included_targets(main_source))
            if target:
                only, scope = target, target

        # From the real main file, never the stand-in: the stand-in is the
        # main file with its preamble rewritten, and the magic comment
        # sits above the preamble in the file the writer sees.
        engine = engine_for(main_source, self.engine_setting(), self.paths.root, workdir=self.paths.workdir)
        if self._last_engine is not None and engine != self._last_engine:
            self._require_full("engine changed")
        self._last_engine = engine
        escape = self.shell_escape()
        if self._last_escape is not None and escape != self._last_escape:
            self._rerun_pending = True
        self._last_escape = escape
        force_rerun = self._rerun_pending
        if force_rerun:
            self._require_full("rerun asked")
        full_pass = force_full or (
            self._needs_full and not (typing and self._citations_only())
        )
        if full_pass and any(self._about_citations(reason) for reason in self._full_because):
            only, scope = None, "full"
        before = None
        if self.pdf_exports is not None and full_pass and scope == "full":
            try:
                before = await asyncio.to_thread(self.pdf_exports.before, self.paths, main_source)
            except OSError:
                pass
        mark = self._full_mark
        because: list[str] = []
        if clean:
            because.append(recovered or "clean")
        elif force_full:
            because.append("forced")
        if self._needs_full:
            because.extend(self._full_because)
        self._this_full_because = tuple(because) if full_pass else ()

        # \include writes one .aux per included file, mirrored under the
        # output directory; the engine will not create those directories.
        self._mirror_build_tree(main_source)
        # What this pass will rewrite, as the last pass left it, so a
        # cancel or a timeout can put it back rather than leave a torn
        # `.aux` for the next pass to read.
        held = await asyncio.to_thread(self._snapshot, main_source)

        # Without the server's credentials, as a figure script is (Q-006).
        env = {**without_secrets(os.environ), **LOG_ENV, **self.paths.search_env()}
        if env.get("openin_any") == "p":
            env["openin_any"] = openin_policy(engine)
        miktex = is_miktex(engine, env)

        # Precompiled preamble format (.fmt) for fast pdflatex and bangtex passes.
        split: tuple[str, str] | None = None
        fmt_fp = ""
        cached_fmt: str | None = None
        default_fast_argv = type(self).fast_argv is CompileScheduler.fast_argv
        if engine in SUPPORTED_FMT_ENGINES and not miktex and allow_fmt and default_fast_argv:
            split = split_preamble(main_source)
            if split is not None:
                ver = (
                    _VERSIONS[engine] if engine in _VERSIONS
                    else await asyncio.to_thread(engine_version, engine)
                )
                fmt_fp = await asyncio.to_thread(
                    preamble_fingerprint,
                    split[0],
                    project_root=self.paths.root,
                    workdir=self.paths.workdir,
                    engine_version=ver,
                    shell_escape=escape == "on",
                    engine=engine,
                )
                if not full_pass:
                    cached_fmt = await asyncio.to_thread(self._preamble_cache.ready, fmt_fp, self.paths.root)

        if cached_fmt is not None and split is not None:
            source_file = write_body_shadow(self.paths.shadow, split[0], split[1], only)
            env = self._preamble_cache.search_env(env)
        else:
            source_file = await asyncio.to_thread(write_shadow, self.paths, only) if only else self.paths.main

        if source_file == self.paths.shadow:
            env["TEXINPUTS"] = str(self.paths.shadow_dir) + os.pathsep + env["TEXINPUTS"]
        elif only:
            scope = "full"

        if full_pass and miktex and not has_perl(env):
            # MiKTeX's latexmk is a Perl script and MiKTeX brings no Perl:
            # the passes are run by `nexttex/passes.py` instead.
            env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT), env.get("PYTHONPATH", "")]))
            argv = [
                sys.executable, "-m", "nexttex.passes",
                f"--outdir={self.paths.build_dir}", f"--jobname={self.paths.jobname}", "--",
                *self.fast_argv(source_file, engine, escape == "on", miktex=True),
            ]
        elif full_pass:
            argv = self.full_argv(source_file, engine, escape == "on", force=force_rerun, miktex=miktex)
        elif cached_fmt is not None:
            argv = self.fast_argv(source_file, engine, escape == "on", miktex=miktex, fmt=cached_fmt)
        else:
            argv = self.fast_argv(source_file, engine, escape == "on", miktex=miktex)
        from nexttex.sandbox import SandboxUnavailableError, wrap_command

        try:
            run_argv, run_env = wrap_command(
                argv,
                rw_paths=[self.paths.root, self.paths.build_dir, self.paths.workdir],
                ro_paths=[ROOT] if argv and argv[0] == sys.executable else (),
                workdir=self.paths.workdir,
                env=env,
                allow_network=False,
                include_python=bool(argv and argv[0] == sys.executable),
            )
        except SandboxUnavailableError as exc:
            logger.error("Refusing unsandboxed TeX compile in strict mode: %s", exc)
            return CompileResult(
                Outcome.NO_ENGINE, None, None, time.monotonic() - started, scope,
                "full" if full_pass else "fast", engine, escape,
            )
        log_before: tuple[int, int] | None = None
        if cached_fmt is not None:
            try:
                st = self.paths.log.stat()
                log_before = (st.st_mtime_ns, st.st_size)
            except OSError:
                log_before = None

        try:
            proc = await asyncio.create_subprocess_exec(
                *run_argv,
                cwd=str(self.paths.workdir),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env=run_env,
                # Its own process group, so cancel() can take the children too.
                start_new_session=True,
            )
        except FileNotFoundError:
            return CompileResult(
                Outcome.NO_ENGINE, None, None, time.monotonic() - started, scope,
                "full" if full_pass else "fast", engine, escape,
            )
        self._process = proc
        if generation != self._generation:
            # Superseded while this was starting up.  `cancel` reads
            # `_process`, and it was None for the whole of the setup above:
            # deciding the scope, writing the shadow file, mirroring the
            # build tree, spawning.  A build arriving in that window
            # cancelled nothing, and this one then ran to its two minute
            # timeout holding the lock the newer one was waiting on.
            await self.cancel()

        try:
            stopped = await self._watch(proc, started)
            if stopped:
                await self.cancel()
        except asyncio.CancelledError:
            # The task awaiting this build was cancelled.  The engine does
            # not know that, and left running it is a writer nothing
            # tracks: `_process` goes back to None below, so the next
            # build's `cancel` would find nothing to stop and start a
            # second engine over the same files.  Ended here, synchronously,
            # because a cancelled task should not wait on anything more.
            end_tree(proc.pid, hard=True)
            self._restore(held, main_source)
            raise
        finally:
            self._process = None
        if stopped:
            await asyncio.to_thread(self._restore, held, main_source)
            return CompileResult(
                Outcome.TIMEOUT, None, None, time.monotonic() - started, scope,
                "full" if full_pass else "fast", engine, escape,
                stopped=stopped,
            )

        killed = proc.returncode is not None and proc.returncode < 0
        if killed or generation != self._generation or self._stopped is proc:
            # Superseded while it ran.  A newer build has cancelled this
            # one and is about to run, and its result is the one that
            # counts.  The second test matters on its own: latexmk traps
            # the signal and can exit with a code of its own after killing
            # its engine mid-run, so a superseded full pass was reported
            # as finished, cleared the mark that asked for a full pass, and
            # left a torn .aux for the next fast pass to typeset against.
            # The third is the same trap reached another way: the session
            # cancels before it queues, and the newer build only takes a
            # generation once the queue lets it in, so a pass stopped in
            # that gap came back "ok" with the last good PDF put back,
            # which the preview shows as a build that stopped nowhere.
            await asyncio.to_thread(self._restore, held, main_source)
            ran = (time.monotonic() - started) * 1000
            if full_pass and scope == "full" and ran > (self._full_ms or 0.0):
                # A full pass stopped this far in took at least this long,
                # which is enough for `_citations_only`: after a restart,
                # a writer typing through every full pass would otherwise
                # never let one finish to say how long they take.
                self._full_ms = ran
            return CompileResult(
                Outcome.CANCELLED, None, None, time.monotonic() - started, scope,
                "full" if full_pass else "fast", engine, escape,
            )

        if cached_fmt is not None and proc.returncode:
            try:
                st = self.paths.log.stat()
                log_after: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
            except OSError:
                log_after = None
            raw_log = "" if log_after == log_before else await asyncio.to_thread(self._read_raw_log)
            if is_format_load_failure(raw_log, proc.returncode):
                self._preamble_cache.mark_failed(fmt_fp)
                await asyncio.to_thread(self._restore, held, main_source)
                return await self._run(
                    focus, force_full, False, typing, allow_fmt=False,
                )

        if full_pass and mark == self._full_mark:
            self._needs_full = False
            self._full_because = []
        if force_rerun:
            # The engine ran to completion under the new state, so the
            # database latexmk keeps now agrees with it.
            self._rerun_pending = False

        # Record whether the PDF on disk is the whole document or one scoped
        # chapter.  They are indistinguishable by timestamp, and a download
        # that silently handed over a nine-page fragment of a twenty-page
        # thesis would be worse than a slow one.
        self._note_pdf_scope(scope if scope != "full" else "")

        elapsed = (time.monotonic() - started) * 1000
        if scope == "full" and not full_pass:
            # Remember what a whole-document preview costs, so the decision
            # above is made from this document rather than from a guess.
            self._full_fast_ms = elapsed
        elif scope == "full":
            self._full_ms = elapsed

        # Multi-megabyte on a thesis and regex-heavy, and this is the path
        # that publishes the result to every subscriber, so parsing it inline
        # held the loop for as long as it took after every single build.
        log = await asyncio.to_thread(self._read_log)
        if log is not None:
            if full_pass:
                missing = self._biber_missing(log, env)
                if missing:
                    log.diagnostics.insert(0, Diagnostic("error", missing, file=self.paths.main))
            if full_pass and scope == "full" and proc.returncode == 0 and mark == self._full_mark:
                self._chapter_citations = await asyncio.to_thread(
                    self._citation_snapshot, included_targets(main_source)
                )
            if not full_pass and scope != "full" and log.bibliography_stale:
                current = await asyncio.to_thread(self._citation_snapshot, [scope])
                if scope not in current or current[scope] != self._chapter_citations.get(scope):
                    self._require_full("bibliography stale")
            self._note_unresolved(log, full_pass, scope=scope)

        # A PDF from a previous good build is better than none: the preview
        # keeps showing the last thing that compiled rather than going blank.
        pdf = self.paths.pdf if self.paths.pdf.exists() else None
        if (
            proc.returncode
            and log is None
            and pdf is None
            and shutil.which(engine, path=env.get("PATH")) is None
        ):
            return CompileResult(
                Outcome.NO_ENGINE, None, None, time.monotonic() - started, scope,
                "full" if full_pass else "fast", engine, escape,
            )
        outcome = Outcome.ERRORS if (log and log.errors) else Outcome.OK
        version = (
            _VERSIONS[engine] if engine in _VERSIONS
            else await asyncio.to_thread(engine_version, engine)
        )
        if (
            outcome is Outcome.OK
            and proc.returncode == 0
            and pdf is not None
            and split is not None
            and fmt_fp
            and cached_fmt is None
            and not self._preamble_cache.failed(fmt_fp)
        ):
            self._schedule_preamble_warm(
                split[0], fmt_fp, env, escape == "on", engine=engine,
            )
        return CompileResult(
            outcome, log, pdf, time.monotonic() - started, scope,
            "full" if full_pass else "fast", engine, escape, version,
            recovered=recovered, exit_code=proc.returncode, input_stamps=before,
        )

    def _schedule_preamble_warm(
        self,
        preamble: str,
        fingerprint: str,
        env: dict[str, str],
        shell_escape: bool,
        *,
        engine: str = "pdflatex",
    ) -> None:
        if self._warm_task is not None and not self._warm_task.done():
            if self._warm_fp == fingerprint:
                return
            self._warm_task.cancel()
        self._warm_fp = fingerprint

        async def warm_when_idle() -> bool:
            async with MACHINE_BUILDS.slot(background=True):
                if self._warm_fp != fingerprint:
                    return False
                return await self._preamble_cache.warm(
                    project_root=self.paths.root, workdir=self.paths.workdir,
                    preamble=preamble, fingerprint=fingerprint, env=env,
                    shell_escape=shell_escape, engine=engine,
                )

        task = asyncio.create_task(warm_when_idle())
        # Swallow cancellations/errors cleanly if nobody awaits `wait_preamble_warm`.
        task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        self._warm_task = task

    async def wait_preamble_warm(self) -> bool:
        """Await any in-flight background preamble format build (used by tests)."""
        task = self._warm_task
        if task is None:
            return False
        try:
            return await task
        except asyncio.CancelledError:
            return False

    def _read_raw_log(self) -> str:
        try:
            return self.paths.log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    async def _watch(self, proc, started: float) -> str:
        """Wait for the build's process, and say why it should be stopped
        if it should: "stalled", "ceiling", or "" once it has ended.

        The process is waited on as a task of its own and looked at every
        `WATCH_EVERY` seconds, rather than through `wait_for`, whose
        timeout is one figure for the whole build.  Being cancelled here
        cancels only that task; `_run` ends the engine itself.
        """
        ended = asyncio.ensure_future(proc.wait())
        mark = await asyncio.to_thread(progress_mark, self.paths.build_dir)
        moved = time.monotonic()
        try:
            while True:
                done, _ = await asyncio.wait({ended}, timeout=self.WATCH_EVERY)
                if done:
                    return ""
                now = time.monotonic()
                latest = await asyncio.to_thread(progress_mark, self.paths.build_dir)
                if latest != mark:
                    mark, moved = latest, now
                if now - moved >= self.timeout:
                    return "stalled"
                if now - started >= self.ceiling:
                    return "ceiling"
        finally:
            if not ended.done():
                ended.cancel()

    def _safe_build_target(self, target: str, suffix: str = "") -> Path | None:
        """Resolve an `\\include` target inside `build_dir`, rejecting absolute or escaping paths."""
        clean = (target or "").strip()
        if not clean or "\x00" in clean or clean.startswith(("/", "\\")):
            return None
        norm = clean.replace("\\", "/")
        parts = [p for p in norm.split("/") if p]
        if not parts or any(p in (".", "..") for p in parts):
            return None
        try:
            base = self.paths.build_dir.resolve()
            candidate = (self.paths.build_dir / f"{norm}{suffix}").resolve()
            if not candidate.is_relative_to(base) or candidate == base:
                return None
            return candidate
        except OSError:
            return None

    def _state_files(self, main_source: str) -> list[Path]:
        """The files one pass hands the next: this job's, less its output
        and log, and the `.aux` of every chapter it includes."""
        prefix = len(self.paths.jobname) + 1
        files = [
            path for path in job_files(self.paths.build_dir, self.paths.jobname)
            if path.name[prefix:] not in _NOT_STATE
        ]
        for target in included_targets(main_source):
            aux = self._safe_build_target(target, ".aux")
            if aux is not None and aux.is_file():
                files.append(aux)
        return files

    def _clean(self, main_source: str) -> None:
        """Remove what earlier passes left for this document and no other."""
        prefix = len(self.paths.jobname) + 1
        doomed = [
            path for path in job_files(self.paths.build_dir, self.paths.jobname)
            if path.name[prefix:] not in _KEPT_BY_CLEAN
        ]
        for target in included_targets(main_source):
            aux = self._safe_build_target(target, ".aux")
            if aux is not None:
                doomed.append(aux)
        for path in doomed:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                continue
        # Nothing a full pass assumed about the old files still holds.
        self._unresolved_after_full = None
        self._chapter_citations.clear()
        self._preamble_cache.clear()

    def _torn(self, main_source: str) -> bool:
        """Whether an `.aux` this document reads is damaged beyond reading.

        TeX writes an `.aux` a whole line at a time, so a file that does
        not end in a newline was cut off, and one holding NUL bytes had
        two writers.  Both stop the engine at \\begin{document}.  An
        unclosed brace in the writer's text leaves neither, so a genuine
        mistake never costs a clean build.
        """
        files = [self.paths.build_dir / f"{self.paths.jobname}.aux"]
        for target in included_targets(main_source):
            aux = self._safe_build_target(target, ".aux")
            if aux is not None:
                files.append(aux)
        for path in files:
            try:
                data = path.read_bytes()
            except OSError:
                continue
            if b"\0" in data or (data and not data.endswith(b"\n")):
                return True
        return False

    def _damaged(self, result: CompileResult) -> str:
        """Why a finished build must be cleaned and run again, or "".

        Two ways, both from the reports of 27 and 28 September 2026.  An
        error the engine placed in a file under the build directory, the
        "invalid character" in `si.aux` that nothing but deleting it got
        past.  And a bibliography built from an `.aux` that was incomplete
        when bibtex read it: bibtex said "I found no \\citation commands",
        wrote an empty `.bbl`, and the builds after it were fast passes
        that never run bibtex, 67 citations undefined throughout.
        """
        log = result.log
        if log is None:
            return ""
        build_dir = self.paths.build_dir.resolve()
        for error in log.errors:
            if error.file is None or not any(s in error.message for s in _TORN_ERRORS):
                continue
            try:
                inside = error.file.resolve().is_relative_to(build_dir)
            except (OSError, ValueError):
                inside = False
            if inside:
                return f"{error.file.name} was damaged"
        # Any pass, not only a full one: the full pass that ran bibtex over
        # the short file stored its 67 undefined keys as the ones a full
        # pass leaves, so `_note_unresolved` saw every fast pass after it
        # as agreeing, and none ever asked for bibtex again.
        if not log.undefined_citations:
            return ""
        job = self.paths.build_dir / self.paths.jobname
        try:
            aux = job.with_name(job.name + ".aux").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        if "\\citation{" not in aux or "\\bibdata{" not in aux:
            return ""
        bbl = job.with_name(job.name + ".bbl")
        try:
            blg = job.with_name(job.name + ".blg").read_text(encoding="utf-8", errors="replace")
        except OSError:
            blg = ""
        # Only bibtex's own word for it: an empty `.bbl` is also what a
        # missing `.bib` leaves, and cleaning would not mend that.
        if "I found no \\citation commands" in blg:
            return f"{bbl.name} was built from an incomplete {self.paths.jobname}.aux"
        return ""

    def _biber_missing(self, log: ParsedLog, env: dict) -> str:
        """Why a biblatex document's full pass has no bibliography, or "".

        latexmk runs biber when the engine leaves a `.bcf`, and with no
        biber beside it, it goes on without one and exits 0.  A 222-page
        thesis built that way came back "ok" with no errors and every
        citation a question mark, seen on 25 October 2026 on a PATH whose
        latexmk had no biber.  The engine's own word is only a warning.
        """
        job = self.paths.build_dir / self.paths.jobname
        if not job.with_name(job.name + ".bcf").exists():
            return ""
        if not (log.undefined_citations or log.bibliography_stale):
            return ""
        bbl = job.with_name(job.name + ".bbl")
        try:
            empty = bbl.stat().st_size == 0
        except OSError:
            empty = True
        if not empty:
            return ""
        if shutil.which("biber", path=env.get("PATH")) is None:
            return ("biber did not run, so the bibliography is empty: this document "
                    "uses biblatex, and there is no biber on the PATH NextTex builds with")
        return (f"biber ran but wrote no bibliography; {job.name}.blg in the build "
                "folder says why")

    def _snapshot(self, main_source: str) -> dict[Path, bytes]:
        """Those files' bytes, held in memory: tens of kilobytes on a
        thesis, and nothing on disk for the tree or git to see."""
        held: dict[Path, bytes] = {}
        for path in self._state_files(main_source):
            try:
                held[path] = path.read_bytes()
            except OSError:
                continue
        return held

    def _restore(self, held: dict[Path, bytes], main_source: str) -> None:
        """Put a cancelled pass's files back as the pass before it left them.

        The four reports of 27 and 28 September were this: an agent's edit
        started a build, its own compile a moment later cancelled that
        one, and the pdflatex killed half way through `si.aux` left the
        file cut short.  The next pass stopped on "File ended while
        scanning use of \\@newl@bel", and a bibtex run over the short
        file wrote an empty `.bbl` that every later build kept.
        """
        for path in self._state_files(main_source):
            if path not in held:
                path.unlink(missing_ok=True)
        for path, data in held.items():
            try:
                if path.read_bytes() == data:
                    continue
            except OSError:
                pass
            try:
                write_atomically(path, data)
            except OSError:
                continue

    def _citation_snapshot(self, targets: list[str]) -> dict[str, tuple[str, ...]]:
        result = {}
        for target in targets:
            try:
                name = target if target.endswith(".tex") else target + ".tex"
                path = (self.paths.workdir / name).resolve()
                if path.is_relative_to(self.paths.root.resolve()):
                    result[target] = reference_fingerprint(path.read_text(encoding="utf-8"))[0]
            except (OSError, ValueError, RuntimeError):
                continue
        return result

    def _note_unresolved(
        self, log: ParsedLog, full_pass: bool, *, scope: str = "full"
    ) -> None:
        """Decide from the log whether the next build must be a full one.

        The agent reported "built cleanly" with every citation a question
        mark, and it stayed that way across repeated builds: each was a
        fast pass, which runs no bibtex, and nothing read the log for the
        one fact that would have said so.
        """
        unresolved = frozenset(log.undefined_citations) | frozenset(
            log.undefined_references
        )
        if full_pass:
            if scope == "full":
                self._unresolved_after_full = unresolved
            return
        if scope != "full":
            # A chapter-scoped `\includeonly` pass omits other chapters and
            # backmatter refsections, which makes biblatex emit a spurious
            # "Please (re)run Biber" warning even when nothing changed.
            # Ordered chapter citations were compared off-loop in _run.
            if self._unresolved_after_full is not None and (
                unresolved - self._unresolved_after_full
            ):
                self._require_full("unresolved keys changed")
            return
        if log.bibliography_stale:
            self._require_full("bibliography stale")
            return
        if (
            self._unresolved_after_full is not None
            and unresolved != self._unresolved_after_full
        ):
            self._require_full("unresolved keys changed")

    async def on_disk(self) -> CompileResult | None:
        """The last whole build, read back from disk, when it can stand.

        Opening a project asked for a build of every previewed document,
        and on the thesis that was a 9 s full pass, then 37 s once a server
        had restarted, for a PDF already current.  This answers instead
        when the PDF is the whole document by its scope marker and its log
        asks for no rerun.  Whether any source is newer is the caller's to
        say, since it knows the project.  Nothing here changes what the next
        build does: `needs_full` is untouched, so after a restart the first
        edit still gets the full pass a cold scheduler owes.
        """
        if self._process is not None and self._process.returncode is None:
            return None
        if not self.paths.pdf.is_file() or not self.pdf_is_complete():
            return None
        log = await asyncio.to_thread(self._read_log)
        if log is None or log.rerun_needed or log.bibliography_stale:
            return None
        try:
            main_source = await asyncio.to_thread(
                self.paths.main.read_text, encoding="utf-8", errors="replace")
        except OSError:
            return None
        engine = engine_for(main_source, self.engine_setting(), self.paths.root, workdir=self.paths.workdir)
        return CompileResult(
            Outcome.ERRORS if log.errors else Outcome.OK, log, self.paths.pdf, 0.0,
            "full", "full", engine, self.shell_escape(), _VERSIONS.get(engine, ""),
        )

    def _read_log(self) -> ParsedLog | None:
        """Read and parse the engine's log, off the loop.

        The existence check this replaces was a separate call, so a log that
        went away between the two raised out of the build.  Missing and
        unreadable are the same answer here: there is nothing to say about
        what the engine did.
        """
        try:
            text = self.paths.log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return self._remap_shadow(parse_log(
            text, self.paths.root, self.paths.main, base=self.paths.workdir
        ))

    def _source_arg(self, source_file: Path) -> str:
        """Pass a bare filename for our shadow (found via TEXINPUTS) or a
        workdir-relative path when inside `workdir`, so engines honoring
        `openin_any=p` accept it."""
        try:
            if source_file.resolve() == self.paths.shadow.resolve():
                return source_file.name
        except OSError:
            pass
        try:
            rel = source_file.resolve().relative_to(self.paths.workdir.resolve())
            return rel.as_posix()
        except (ValueError, OSError):
            return str(source_file)

    def full_argv(
        self, source_file: Path, engine: str = DEFAULT_ENGINE,
        shell_escape: bool = False, force: bool = False, miktex: bool = False,
    ) -> list[str]:
        """latexmk: citations through bibtex or biber, cross-references, the lot.

        latexmk accepts `-synctex=1` and then does not pass it on to the
        engine, so a full build produced a PDF carrying no synctex data and
        double-click navigation silently stopped working -- which is exactly
        what happens the moment a citation is added.  Handing the engine its
        own command line is the only reliable way to get it back.

        `-norc` is the other thing on this line worth explaining.  latexmk
        reads `latexmkrc` and then `.latexmkrc` out of the directory it is
        run in, and this is run in the document's own directory inside the
        project: that file is arbitrary Perl, executed by a build that the
        editor starts on its own a second and a half after somebody stops
        typing.  A project is not always the
        writer's own work -- cloned, from a template, from a collaborator --
        so the file arriving is not a strange thing to imagine.

        Turning it back on is a setting on the install rather than on the
        project, because a project carrying permission to run its own code
        is the same hole with an extra step.

        `-shell-escape` is the same question with a different answer.
        minted and pythontex genuinely need it, so a project may ask for
        it in `nexttex.toml`; but the flag is passed only when this
        machine has said yes to this project, which is the `shell_escape`
        callable's "on".  The engine's own line inside latexmk's option
        carries the flag too, because that is the line that runs it.
        """
        # latexmk names each engine twice: a mode switch that picks it
        # and an option that says how to run it.  The inner flags are the
        # same for all three engines.
        mode, command = LATEXMK_ENGINE[engine]
        # latexmk expands %S through kpsewhich to an absolute path. Track
        # the actual file, but only pass the generated ASCII basename to TeX.
        shadow = source_file == self.paths.shadow
        engine_source = self.paths.shadow.name if shadow else "%S"
        source = str(source_file) if shadow else self._source_arg(source_file)
        flag = (" -shell-escape" if shell_escape else "") + ("".join(f" {f}" for f in MIKTEX_FLAGS) if miktex else "")
        argv = ["latexmk", mode, "-interaction=nonstopmode", "-file-line-error"]
        if shell_escape:
            argv.append("-shell-escape")
        if force:
            # Run the engine whether or not latexmk thinks the sources
            # changed; see `_last_escape`.
            argv.append("-g")
        if not self.allow_rc:
            argv.append("-norc")
        # logreq (loaded by biblatex) opens \jobname.run.xml for reading before
        # overwriting it, causing -recorder to record it as an INPUT; when the
        # converged pass flips active="1" -> active="0", latexmk would run a
        # completely redundant 4th engine pass unless that status attribute is
        # ignored in hash calculation.
        argv += [
            "-e",
            '$hash_calc_ignore_pattern{\'xml\'} = \'active="[01]"\';',
            f"{command}={engine}{flag} -synctex=1 -interaction=nonstopmode "
            f"-file-line-error %O {engine_source}",
            f"-jobname={self.paths.jobname}",
            f"-outdir={self.paths.build_dir}", source,
        ]
        return argv

    def fast_argv(
        self, source_file: Path, engine: str = DEFAULT_ENGINE,
        shell_escape: bool = False, miktex: bool = False, fmt: str | None = None,
    ) -> list[str]:
        """One engine pass: what an ordinary edit gets."""
        fmt_args = [f"-fmt={fmt}"] if fmt else []
        return [
            engine, *fmt_args, *(["-shell-escape"] if shell_escape else []),
            *(MIKTEX_FLAGS if miktex else ()),
            "-interaction=nonstopmode", "-file-line-error",
            "-synctex=1", f"-jobname={self.paths.jobname}",
            f"-output-directory={self.paths.build_dir}", self._source_arg(source_file),
        ]

    SCOPE_MARKER = ".nexttex-scope"

    @property
    def _scope_marker(self) -> Path:
        r"""Whether *this document's* PDF is whole, or an \includeonly slice.

        Namespaced by jobname.  Every other file in the build directory
        already is -- latexmk names them after the job -- but this one was
        not, so two documents sharing a build directory each read the
        other's answer, and the download route served a fragment believing
        it was the whole thing.
        """
        return self.paths.build_dir / f"{self.paths.jobname}{self.SCOPE_MARKER}"

    def _note_pdf_scope(self, scope: str) -> None:
        marker = self._scope_marker
        try:
            marker.write_text(scope, encoding="utf-8")
        except OSError:
            pass

    def pdf_is_complete(self) -> bool:
        """Was the PDF on disk produced by a build of the whole document?"""
        marker = self._scope_marker
        try:
            return marker.read_text(encoding="utf-8").strip() == ""
        except OSError:
            # No marker: an older build, or one made outside NextTex. Assume
            # the worst rather than serve a fragment.
            return False

    def _mirror_build_tree(self, main_source: str) -> None:
        base = self.paths.build_dir.resolve()
        for target in included_targets(main_source):
            dest = self._safe_build_target(target)
            if dest is None:
                continue
            parent = dest.parent
            if parent == base or parent.is_relative_to(base):
                parent.mkdir(parents=True, exist_ok=True)

    def _remap_shadow(self, log: ParsedLog) -> ParsedLog:
        """Point diagnostics at the real main file, not the stand-in.

        Each file resolved once rather than once per diagnostic, and run in
        the worker thread that parses the log, not on the loop (Q-043).
        """
        shadow = self.paths.shadow.resolve()
        is_shadow: dict[Path, bool] = {}
        for diagnostic in log.diagnostics:
            path = diagnostic.file
            if path is None:
                continue
            if path not in is_shadow:
                try:
                    is_shadow[path] = path.resolve() == shadow
                except OSError:
                    is_shadow[path] = False
            if is_shadow[path]:
                diagnostic.file = self.paths.main
        return log

    def cleanup(self) -> None:
        if self._warm_task is not None and not self._warm_task.done():
            self._warm_task.cancel()
        self.paths.shadow.unlink(missing_ok=True)
        # Legacy stand-in files older builds left beside the main file or root.
        (self.paths.main.parent / shadow_name(self.paths.main)).unlink(missing_ok=True)
        (self.paths.root / LEGACY_SHADOW).unlink(missing_ok=True)
