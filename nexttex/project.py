"""Writing projects: what NextTex knows about a directory of LaTeX.

A project is any directory of LaTeX. Every `.tex` file in it that has a
`\\documentclass` and a `\\begin{document}` of its own, and that no other
file reads, is a document with its own PDF; there is no "main" one. NextTex
does not own the directory, does not move it, and does not require it to be
laid out in any particular way: the dissertation this was built alongside is
a git repository with its own Makefile, and it must keep working exactly as
it did before it was ever opened here.

Everything NextTex adds lives in two places: an optional `nexttex.toml` at
the project root, which the user may commit, and a `.nexttex/` directory for
generated state, which they should not.
"""

from __future__ import annotations

import json
import os
from . import sshpaths
import re
import threading
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path, PurePosixPath, PureWindowsPath

from .atomic import write_atomically
from .compile import ENGINES
from .paths import instance_name, shares_home, state_home

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore

CONFIG_NAME = "nexttex.toml"
STATE_DIR = ".nexttex"

# Where the registry of known projects lives.  Follows the XDG convention so
# it sits with a user's other application state rather than in their home
# directory root.  Defined in `paths.py` and re-exported here, because the
# installer needs them and cannot import this module: it runs before there
# is a virtual environment, and the `tomli` fallback above would not be
# importable yet.


# Files the editor opens without reading them first.  Not the list of what
# it can open: that is anything whose bytes are text, which `kind_of_file`
# decides by reading the head of the file.  This list only says which names
# are text often enough that the read is not worth making.
TEXT_SUFFIXES = {
    ".tex", ".ltx", ".sty", ".cls", ".bib", ".bst", ".md", ".txt",
    ".toml", ".yaml", ".yml", ".json", ".cfg", ".gitignore",
    # The figure scripts the agent writes and the style sheet beside them.
    # The README promised these could be opened and changed; while they
    # were not here the file route refused them as binary and the editor
    # showed a download card.  The columns a figure is drawn from are text
    # too, and a dataset too large for a shared document becomes a blob at
    # `MAX_TEXT_BYTES` in the collaboration store rather than here.
    # `.dat` is not here: as often as not it is a program's unformatted
    # binary, so it is read like any name this list does not know.
    ".py", ".mplstyle", ".csv", ".tsv",
}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf", ".eps"}
# Names that are binary often enough to say so without reading them.  The
# same list is `BINARY` in `frontend/src/panes/file-kinds.ts`, which has no
# bytes to read and answers from the name alone; the vitest beside it holds
# the two together.  Quantum chemistry's checkpoints are here by name
# (`.chk`, `.gbw`, `.rwf`) because they are the binaries most likely to sit
# beside a thesis.
BINARY_SUFFIXES = {
    ".zip", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".7z", ".rar", ".tar",
    ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".odt", ".ods", ".odp",
    ".npy", ".npz", ".h5", ".hdf5", ".nc", ".pkl", ".pickle", ".parquet",
    ".feather", ".mat", ".sqlite", ".db",
    ".pyc", ".o", ".so", ".a", ".dll", ".dylib", ".exe", ".class", ".wasm", ".bin",
    ".tif", ".tiff", ".bmp", ".heic", ".heif", ".avif", ".ico",
    ".mp3", ".mp4", ".wav", ".mov", ".avi", ".ogg", ".webm",
    ".ttf", ".otf", ".woff", ".woff2", ".dvi", ".xdv",
    ".chk", ".gbw", ".rwf", ".trr", ".xtc", ".dcd", ".tpr", ".edr", ".cpt",
}

#: How much of a file is read to decide whether it is text.
SNIFF_BYTES = 8192


def kind_of(name: str) -> str:
    """Text, image, or binary, from a file's name alone.

    The answer for a name with no file behind it, and the fast half of
    `kind_of_file`, which is what a file on disk is asked.  A name nothing
    lists is text here: that is the guess that costs least when it is wrong.

    An extensionless name is text. It is a README, a LICENSE, a Makefile or
    a `.gitkeep` far more often than it is a binary, and being wrong the
    other way costs the writer a file they cannot open. The interface has
    always said so, in `frontend/src/panes/file-kinds.ts`, and this side
    said the opposite: `Path(".gitignore").suffix` is empty, so the entry
    for it in `TEXT_SUFFIXES` never matched anything.

    The two disagreeing was not cosmetic. A file the collaboration layer
    calls binary gets no shared document, and blob transfer carries history
    blobs by content address and never file bodies, so it was named in a
    share's manifest and offered on the join card and then never arrived:
    the Windows laptop was offered four files and got three, and the one
    that went missing was `figures/.gitkeep`, whose whole job is to carry
    an empty directory.
    """
    suffix = Path(name).suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in BINARY_SUFFIXES:
        return "binary"
    return "text"


def looks_like_text(head: bytes, whole: bool) -> bool:
    """Whether these first bytes of a file are UTF-8 text.

    A NUL is the mark of a binary; no text format a writer keeps uses one.
    Otherwise the bytes must decode as UTF-8, the encoding the file route
    reads and writes, so a file called text here is one the editor can
    open.  When `head` is only the start of the file, a character cut in
    two at its end is forgiven, since the next byte would have finished it.
    """
    if b"\0" in head:
        return False
    try:
        head.decode("utf-8")
    except UnicodeDecodeError as error:
        cut = error.reason == "unexpected end of data"
        return not whole and cut and error.start >= len(head) - 3
    return True


#: `kind_of_file`'s answers by path, each with the size and time it was
#: read at, so a tree asked again after every change reads only what moved.
_SNIFFED: dict[str, tuple[int, int, str]] = {}


def kind_of_file(path: Path, size: int | None = None, mtime_ns: int | None = None) -> str:
    """Text, image, or binary, for a file on disk.

    The name answers when it can: an image, a known binary, or a suffix in
    `TEXT_SUFFIXES`.  Any other name is decided by its first bytes, so a
    program's input or output, a molecule's `.xyz`, a Fortran source or a
    file with a suffix nobody here has heard of opens in the editor when it
    is text and is offered as a download when it is not.  A file that
    cannot be read is called by its name.
    """
    suffix = path.suffix.lower()
    by_name = kind_of(path.name)
    if by_name != "text" or not suffix or suffix in TEXT_SUFFIXES:
        return by_name
    if size is None or mtime_ns is None:
        try:
            stat = path.stat()
        except OSError:
            return by_name
        size, mtime_ns = stat.st_size, stat.st_mtime_ns
    key = str(path)
    known = _SNIFFED.get(key)
    if known and known[0] == size and known[1] == mtime_ns:
        return known[2]
    try:
        with open(path, "rb") as handle:
            head = handle.read(SNIFF_BYTES)
    except OSError:
        return by_name
    kind = "text" if looks_like_text(head, whole=size <= len(head)) else "binary"
    if len(_SNIFFED) > 50_000:
        _SNIFFED.clear()
    _SNIFFED[key] = (size, mtime_ns, kind)
    return kind

# Directories never worth showing in a file tree.  Build output is the big
# one: a LaTeX build directory mirrors the whole chapter tree in .aux files.
IGNORED_DIRS = {
    ".git", ".svn", "__pycache__", "node_modules", ".venv", "venv",
    "site-packages", ".ipynb_checkpoints", ".nexttex", ".DS_Store",
    ".agents", ".claude",
}

#: The file every Python virtual environment carries at its top, whatever
#: the environment is called.  `env`, `.env`, `myenv` are all plausible
#: names for a folder of a writer's own, so the name is not the rule; the
#: marker is.
VENV_MARKER = "pyvenv.cfg"


def ignored_directory(path: Path) -> bool:
    """Whether a directory is machinery rather than the writer's work.

    By name for the well known ones, and by the `pyvenv.cfg` marker for a
    virtual environment under any name: a project with a bare environment
    folder inside it would otherwise adopt every `.py` in it as a text
    file, up to the two megabyte bound each, and watch them all.
    """
    if path.name in IGNORED_DIRS:
        return True
    try:
        return (path / VENV_MARKER).is_file()
    except OSError:
        return False


def under_ignored_directory(root: Path, relative: Path) -> bool:
    """Ignore the directory event itself, even after removal, and its contents."""
    if relative.name in IGNORED_DIRS:
        return True
    here = root
    for part in relative.parts[:-1]:
        here = here / part
        if ignored_directory(here):
            return True
    return False


def walk_project_files(
    root: Path,
    *,
    excluded=None,
    build_dir: Path | None = None,
    extra_ignored_dirs: frozenset[str] = frozenset(),
    skip_symlinks: bool = False,
) -> list[Path]:
    """Walk non-ignored files in a project in deterministic sorted order."""
    found: list[Path] = []
    for parent, dirnames, filenames in os.walk(root):
        here = Path(parent)
        dirnames[:] = sorted(
            name for name in dirnames
            if name not in extra_ignored_dirs
            and not ignored_directory(here / name)
            and not (build_dir is not None and here / name == build_dir)
            and not (skip_symlinks and (here / name).is_symlink())
        )
        for name in sorted(filenames):
            path = here / name
            if excluded is not None and excluded(path):
                continue
            found.append(path)
    return found

# Individual files that are NextTex's own machinery rather than the user's
# work. The preview stand-in in particular is written and rewritten on every
# scoped build; showing it would invite someone to edit it.
IGNORED_FILES = {".DS_Store"}

#: Files whose *name begins* with one of these is ours too.  A prefix rather
#: than a fixed name because the preview stand-in is now named after the
#: document it stands in for, and a project may have several.
IGNORED_PREFIXES = (".nexttex-preview",)


#: The leftovers of a TeX build, left out of a share when a `.tex` of the
#: same stem is beside them. `.bbl` is not among them: a journal's upload
#: can need it, and it is the one leftover a writer may mean to send.
TEX_LEFTOVERS = (
    ".synctex.gz", ".fdb_latexmk", ".run.xml",
    ".aux", ".log", ".out", ".toc", ".lof", ".lot", ".fls", ".blg", ".bcf",
)

#: Folders of build output, left out of a share wherever they are.
BUILD_FOLDERS = ("build", "out")

#: The most patterns a project's list holds, and the longest one.
NOT_SHARED_MOST = 200
NOT_SHARED_LONGEST = 300


def clean_not_shared(raw: object) -> list[str] | None:
    """A not-shared list as kept, or None for one that is refused whole.

    Each entry is a name, a `folder/`, a `*.ext`, or a path in the project,
    `**` allowed. Never a path that leaves the project, an absolute one, or
    one naming a drive: the list travels with the project to other
    machines, and the matcher only ever compares names, but a list that
    says `../` is a list somebody meant something else by.
    """
    if not isinstance(raw, list) or len(raw) > NOT_SHARED_MOST:
        return None
    kept: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            return None
        pattern = item.strip().replace("\\", "/")
        if not pattern or len(pattern) > NOT_SHARED_LONGEST:
            return None
        if pattern.startswith("/") or ":" in pattern or "\0" in pattern:
            return None
        if any(part == ".." for part in pattern.split("/")):
            return None
        if pattern not in kept:
            kept.append(pattern)
    return kept



class PathRefused(PermissionError):
    """A path the project refuses, as opposed to one the system does.

    A `PermissionError` so that every route catching that answers it as
    before. Kept apart because the two need different handling where a
    write is retried: the collaboration store never retries a refused
    path, since it names the same place next time, and until 24 November
    2026 it took the operating system's "Access is denied" for one of
    these, which on Windows is OneDrive holding a file for a moment."""

class NotShared:
    """Whether a project path is one a share leaves out.

    The project's own list from `nexttex.toml`, and, unless the writer
    switched them off, the defaults: folders named `build` or `out`, and
    TeX's leftovers beside a `.tex` of the same stem. A calculation's
    `regen.log` has no `regen.tex` beside it and stays shared.

    A pattern with no slash but a trailing one names a folder anywhere; with
    none at all, a file or folder name anywhere, `*` allowed. One with a
    slash inside is a path from the project's root, a folder and everything
    in it when it ends in `/`, and `**` reaches across folders.
    """

    def __init__(self, root: Path, patterns: list[str], defaults: bool) -> None:
        self.root = root
        self.patterns = list(patterns)
        self.defaults = defaults

    def __call__(self, relative: str, is_dir: bool = False) -> bool:
        from fnmatch import fnmatchcase

        parts = [p for p in relative.split("/") if p]
        if not parts:
            return False
        last = len(parts) - 1
        for pattern in self.patterns:
            folder = pattern.endswith("/")
            body = pattern.rstrip("/")
            if "/" in body:
                glob = body.replace("**", "*")
                for k in range(1, len(parts) + 1):
                    if folder and not (k - 1 < last or is_dir):
                        continue
                    if fnmatchcase("/".join(parts[:k]), glob):
                        return True
            else:
                for k, part in enumerate(parts):
                    if folder and not (k < last or is_dir):
                        continue
                    if fnmatchcase(part, body):
                        return True
        if not self.defaults:
            return False
        for k, part in enumerate(parts):
            if part in BUILD_FOLDERS and (k < last or is_dir):
                return True
        if is_dir:
            return False
        name = parts[-1]
        for suffix in TEX_LEFTOVERS:
            if name.endswith(suffix) and len(name) > len(suffix):
                beside = self.root.joinpath(*parts[:-1], name[: -len(suffix)] + ".tex")
                try:
                    return beside.is_file()
                except OSError:
                    return False
        return False


def is_ours(name: str) -> bool:
    """Whether a file is NextTex's own machinery rather than the writer's."""
    return name in IGNORED_FILES or name.startswith(IGNORED_PREFIXES)


# Files inside a project that are instructions to a program rather than part
# of the writing, and that some program runs without anybody asking it to.
#
# A project is not always the writer's own work.  It can be cloned, it can
# arrive from a template, and since collaboration it can be *sent*: a peer
# proposes a path and a body, and the receiving install writes it.  The path
# fence above stops that leaving the project, and for a .tex file that is the
# whole story.  For these it is not:
#
#   .git/config       a `core.fsmonitor` value is a command, and it runs on
#                     the next `git status` -- which this app runs after
#                     every build.  No LaTeX pass needed.
#   .git/hooks/*      the same, on the next commit.
#   latexmkrc         arbitrary Perl, read from the working directory on
#                     every full build.  `-norc` now refuses to read it, but
#                     a writer running latexmk in a terminal has no such
#                     protection.
#   Makefile          arbitrary shell, for the writer who types `make`.
#   .envrc            arbitrary shell, on entering the directory, for anyone
#                     with direnv.
#   .claude/          settings the agent SDK loads, and settings may declare
#                     hooks, and a hook is a command.
#   .nexttex/         this app's own record: the trash ledger names where a
#                     restore puts things, and the history is what an undo
#                     comes out of.
#
# Not in this list, deliberately: `nexttex.toml`, because two people working
# on one document want the same main file, and the dangerous half of it is
# fixed by validating what it says rather than by refusing to receive it;
# `.gitignore`, which is shared and harmless; and `CLAUDE.md`, which steers
# the agent but is no more able to than any chapter it reads, since the
# permission fence is a PreToolUse hook and the SDK documents that as running
# for every call whatever the settings say.
CONTROL_DIRS = {".git", ".nexttex", ".claude", ".agents"}
CONTROL_FILES = {
    "latexmkrc", ".latexmkrc",
    "Makefile", "makefile", "GNUmakefile",
    ".envrc",
}
_CONTROL_FILES_LOWER = frozenset(name.lower() for name in CONTROL_FILES)


def is_control_dir_path(relative: str | Path) -> bool:
    """Whether any segment of `relative` names an internal control directory."""
    return any(part.lower() in CONTROL_DIRS for part in Path(relative).parts)


def is_control_path(relative: str | Path) -> bool:
    """Whether this path inside a project is one of the above.

    Takes a path already known to be inside the project.  Callers that start
    from something a peer or a browser said should use
    `Project.resolve_for_write`, which resolves first: a symlink is how you
    would otherwise reach `.git/config` by a name that does not mention it.
    """
    parts = Path(relative).parts
    if not parts:
        return False
    return is_control_dir_path(relative) or parts[-1].lower() in _CONTROL_FILES_LOWER


def _toml(value: str) -> str:
    """A TOML basic string.  Project names are typed by people, and a quote
    in one used to produce a file the parser then silently discarded --
    taking the project's main file with it."""
    escaped = (
        str(value)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


#: How many headings may carry a limit, and how long a title may be. A
#: thesis has a few dozen sections; the bound is what a hand-edited
#: `nexttex.toml`, which travels between machines, is held to.
MAX_LIMITS = 200
MAX_TITLE = 300

#: The most warning shapes one document hides, and the longest one: the
#: table travels in `nexttex.toml`, and a warning longer than this is not
#: one a writer chose to hide by its words.
HIDDEN_MOST = 50
HIDDEN_LONGEST = 300
_NUMBERS = re.compile(r"\d+(?:\.\d+)?")


def warning_shape(message: str) -> str:
    """A warning with its numbers as `#`, so hiding one hides its kind:
    "Overfull \\hbox (3.2pt too wide) in paragraph at lines 12--14" and
    its every other width and line read the same."""
    return _NUMBERS.sub("#", " ".join(str(message or "").split()))


def hidden_by(message: str, shapes: list[str]) -> bool:
    """Whether a warning is one of the shapes a document hides. A shape is
    found anywhere in the warning, so a hand-written fragment of one, as an
    agent or a writer might put in the file, hides it too."""
    shaped = warning_shape(message)
    return any(shape and shape in shaped for shape in shapes)


def clean_hidden_warnings(raw: object) -> dict[str, list[str]] | None:
    """`raw` as the hidden-warnings table, document to shapes, or None when
    it is not one. A document is a path inside the project; a shape is
    kept in `warning_shape`'s form, at most `HIDDEN_LONGEST` characters,
    `HIDDEN_MOST` to a document."""
    if not isinstance(raw, dict):
        return None
    kept: dict[str, list[str]] = {}
    for document, shapes in raw.items():
        if not isinstance(document, str) or not isinstance(shapes, list):
            return None
        path = document.strip().replace("\\", "/")
        if (not path or path.startswith("/") or ":" in path or "\0" in path
                or any(part == ".." for part in path.split("/"))):
            return None
        listed: list[str] = []
        for shape in shapes:
            if not isinstance(shape, str):
                return None
            shape = warning_shape(shape)
            if not shape or len(shape) > HIDDEN_LONGEST:
                return None
            if shape not in listed:
                listed.append(shape)
        if len(listed) > HIDDEN_MOST:
            return None
        if listed:
            kept[path] = listed
    return kept


def clean_limits(raw: object) -> dict[str, int] | None:
    """`raw` as word limits, or None when it is not a table of them.

    A title is a non-empty string of at most `MAX_TITLE` characters, and a
    limit a whole number from 1 to 100,000; a pair that is not both is
    dropped, and a table of more than `MAX_LIMITS` keeps the first."""
    if not isinstance(raw, dict):
        return None
    kept: dict[str, int] = {}
    for title, words in raw.items():
        if len(kept) >= MAX_LIMITS:
            break
        if not isinstance(title, str) or not title.strip() or len(title) > MAX_TITLE:
            continue
        if isinstance(words, bool) or not isinstance(words, int) or not 0 < words <= 100_000:
            continue
        kept[title.strip()] = words
    return kept


@dataclass
class ProjectConfig:
    """The contents of nexttex.toml, with defaults for everything."""

    name: str = ""
    build_dir: str = "build"
    # A command the project defines for its own correctness checks -- the
    # dissertation uses this for its margin and reference verification.
    check_command: str = ""
    # Directories excluded from the tree beyond the built-in list.
    exclude: list[str] = field(default_factory=list)
    #: What a share leaves out, as `NotShared` reads it. Kept in this file
    #: so every member agrees on it. A path on it is still in the tree.
    not_shared: list[str] = field(default_factory=list)
    #: Whether build folders and TeX's leftovers are left out as well.
    not_shared_defaults: bool = True
    #: Warnings a document's builds leave out, document path to the shapes
    #: `warning_shape` gives: noise the writer has seen and set aside, such
    #: as hyperref's "Suppressing link with empty target" in a chapter
    #: that numbers itself with `\newlabel`. Never errors.
    hide_warnings: dict[str, list[str]] = field(default_factory=dict)
    #: What an older `nexttex.toml` said the documents were: its `main` and
    #: then its `previews`, in that order.  Read once and never written.
    #: Which documents are on the preview strip is viewer state now, kept
    #: per install in `.nexttex/previews.json` (see `PreviewList`), because
    #: this file is shared with collaborators and a preview that follows one
    #: writer's editor must not grow the strip on another's screen.  The
    #: session seeds its list from this the first time it opens a project
    #: that has no list of its own, so nobody loses the document they had.
    inherited_documents: list[str] = field(default_factory=list, repr=False)

    # Three switches the writer sets from the settings card.  Per project
    # rather than per browser: whether a document compiles as you type is a
    # fact about the document -- a 40-file dissertation takes nineteen
    # seconds to build and a one-page note takes one -- not about the
    # machine it is being read on.
    autocompile: bool = True
    mark_errors: bool = True
    # Off by default.  chktex is right often enough to be worth reading and
    # wrong often enough that marking every finding in the text is noise
    # while writing; the drawer keeps all of them either way.
    mark_warnings: bool = False
    #: Which engine builds the project's documents: "pdflatex", "xelatex",
    #: "lualatex" or "bangtex", or "" for the default.  A `% !TeX program` line at
    #: the top of a document wins over this, because that line travels
    #: with the file into every other editor.  Anything else on load is
    #: read as the default rather than refused, since a malformed config
    #: must not make the project unopenable.
    engine: str = ""
    #: Whether the project asks for `-shell-escape`, which minted and
    #: pythontex need.  A request and never a permission: this file
    #: travels with the project, and a project is not always the writer's
    #: own work, so the machine says yes separately, once per project, in
    #: `Settings.shell_escape_allowed`.  The build passes the flag only
    #: when both hold.
    shell_escape: bool = False
    #: Two facts about the venue, read by the submission check.  In this
    #: file rather than the browser because a co-author submitting from
    #: another machine needs the same answers.  A page limit of 0 is no
    #: limit; `blind` makes an author, an affiliation or an
    #: acknowledgement a row.
    page_limit: int = 0
    blind: bool = False
    #: Whether the venue asks for PDF/A, which makes the submission check
    #: look for pdfx or a \DocumentMetadata that names a PDF/A standard.
    pdfa: bool = False
    #: Which language the prose is spelled in: "" to follow the main
    #: document's babel or polyglossia line, English when it has none;
    #: "en" for English whatever the preamble says; or one of the lists
    #: `nexttex/dictionaries.py` fetches. Here because every collaborator
    #: needs the same answer.
    language: str = ""
    #: Word limits by heading, `{"Abstract": 250}`: a section, or the
    #: abstract, whose title is a key here shows its count against the
    #: number in the Sections drawer. Keyed by the title as the outline
    #: cleans it, since that is what the writer sees and what survives a
    #: section moving; a table of its own, `[project.limits]`, which an
    #: older NextTex reads past.
    word_limits: dict[str, int] = field(default_factory=dict)
    #: Whether this project's history keeps every version rather than
    #: thinning older ones to one an hour, a day, a week.  Off by default,
    #: since thinning is what keeps a long project's history small; on for
    #: a project that needs a complete audit trail.  Here rather than in
    #: the install's settings because every collaborator's copy of the
    #: history should keep the same versions.
    keep_all_versions: bool = False

    @classmethod
    def load(cls, root: Path) -> "ProjectConfig":
        path = root / CONFIG_NAME
        if not path.exists():
            return cls(name=root.name)
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except Exception:
            # A malformed config must not make the project unopenable.
            return cls(name=root.name)
        section = data.get("project", data)
        inherited = [
            kept for raw in [section.get("main"), *section.get("previews", [])]
            if (kept := cls._inside(raw))
        ]
        return cls(
            name=section.get("name") or root.name,
            build_dir=cls._inside(section.get("build_dir")) or "build",
            check_command=section.get("check_command", ""),
            exclude=list(section.get("exclude", [])),
            not_shared=clean_not_shared(section.get("not_shared", [])) or [],
            not_shared_defaults=section.get("not_shared_defaults") is not False,
            hide_warnings=clean_hidden_warnings(section.get("hide_warnings", {})) or {},
            inherited_documents=list(dict.fromkeys(inherited)),
            autocompile=bool(section.get("autocompile", True)),
            mark_errors=bool(section.get("mark_errors", True)),
            mark_warnings=bool(section.get("mark_warnings", False)),
            engine=cls._engine(section.get("engine")),
            shell_escape=section.get("shell_escape") is True,
            page_limit=cls._count(section.get("page_limit")),
            blind=section.get("blind") is True,
            pdfa=section.get("pdfa") is True,
            language=cls._language(section.get("language")),
            word_limits=cls._limits(section.get("limits")),
            keep_all_versions=section.get("keep_all_versions") is True,
        )

    @staticmethod
    def _limits(raw: object) -> dict[str, int]:
        """The word limits a config holds, each a heading's title and a
        whole number of words; anything else in the table is dropped."""
        return clean_limits(raw) or {}

    @staticmethod
    def _language(raw: object) -> str:
        """A spelling language NextTex has, or "" to follow the preamble."""
        from .dictionaries import LANGUAGES

        return raw if isinstance(raw, str) and (raw == "en" or raw in LANGUAGES) else ""

    @staticmethod
    def _count(raw: object) -> int:
        """A non-negative whole number from the config, or 0.  A bool is an
        int in Python and is not a page count."""
        if isinstance(raw, bool) or not isinstance(raw, int):
            return 0
        return raw if 0 <= raw <= 100_000 else 0

    @staticmethod
    def _engine(raw: object) -> str:
        name = str(raw or "").strip().lower()
        return name if name in ENGINES else ""

    @staticmethod
    def _inside(value: object) -> str:
        """A project-relative path from the config, or "" if it is not one.

        `nexttex.toml` is a file in the project, and a project is not always
        the writer's own work: it can be cloned, come from a template, or
        arrive from a collaborator, who can also edit it afterwards, since
        this file is deliberately shared rather than refused.

        What that reached: `build_dir` becomes `latexmk -outdir=`, so
        `../../` aims a build at somewhere outside the project, and a
        document name is read straight off the disk, so `../../../etc/passwd`
        is opened as the document.  Both are refused here rather than at
        each use, because every later reader takes these as ordinary
        relative paths.

        Absolute paths, parent segments, and anything that is not a string
        all fail the same way: by falling back to the default, which is what
        the rest of `load` already does for a config it cannot parse.
        """
        if not isinstance(value, str) or not value.strip():
            return ""
        candidate = PurePosixPath(value.replace("\\", "/"))
        if candidate.is_absolute() or ".." in candidate.parts:
            return ""
        if PureWindowsPath(value).is_absolute():
            return ""
        return value

    def save(self, root: Path) -> None:
        """Write nexttex.toml.

        Every field this class knows about is written, and only those: a key
        somebody added by hand that NextTex has never heard of does not
        survive.  The docstring here used to claim otherwise, which was the
        more dangerous kind of wrong -- it read as a guarantee, and the
        first field added after it would have been silently erased the next
        time a settings switch was toggled.
        """
        lines = [
            "# NextTex reads this when the project is opened.",
            "[project]",
            f"name = {_toml(self.name)}",
            f"build_dir = {_toml(self.build_dir)}",
            # Written whether or not they are true.  The optional fields
            # below are omitted when falsy, which is right for a string or a
            # list and wrong for a switch: `autocompile = false` would be
            # dropped on every save and the setting would never stick.
            f"autocompile = {str(self.autocompile).lower()}",
            f"mark_errors = {str(self.mark_errors).lower()}",
            f"mark_warnings = {str(self.mark_warnings).lower()}",
        ]
        if self.engine:
            lines.append(f"engine = {_toml(self.engine)}")
        if self.shell_escape:
            lines.append("shell_escape = true")
        if self.page_limit:
            lines.append(f"page_limit = {int(self.page_limit)}")
        if self.blind:
            lines.append("blind = true")
        if self.pdfa:
            lines.append("pdfa = true")
        if self.language:
            lines.append(f"language = {_toml(self.language)}")
        if self.keep_all_versions:
            lines.append("keep_all_versions = true")
        if self.check_command:
            lines.append(f"check_command = {_toml(self.check_command)}")
        if self.exclude:
            listed = ", ".join(_toml(item) for item in self.exclude)
            lines.append(f"exclude = [{listed}]")
        if self.not_shared:
            listed = ", ".join(_toml(item) for item in self.not_shared)
            lines.append(f"not_shared = [{listed}]")
        if not self.not_shared_defaults:
            lines.append("not_shared_defaults = false")
        if self.word_limits:
            lines.append("")
            lines.append("[project.limits]")
            for title, words in self.word_limits.items():
                lines.append(f"{_toml(title)} = {int(words)}")
        if self.hide_warnings:
            lines.append("")
            lines.append("[project.hide_warnings]")
            for document, shapes in self.hide_warnings.items():
                listed = ", ".join(_toml(shape) for shape in shapes)
                lines.append(f"{_toml(document)} = [{listed}]")
        # `main` and `previews` are not written.  A toml that still has them
        # loses them on its first save, after the session has read them
        # into `.nexttex/previews.json`; see `inherited_documents`.
        write_atomically(root / CONFIG_NAME, "\n".join(lines) + "\n")


@dataclass
class Project:
    root: Path
    config: ProjectConfig

    @classmethod
    def open(cls, root: Path | str) -> "Project":
        root = Path(root).expanduser().resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"not a directory: {root}")
        config = ProjectConfig.load(root)
        remote = sshpaths.origin(root).get("source")
        if remote and config.name == root.name:
            config.name = PurePosixPath(remote["path"]).name or remote["alias"]
        return cls(root=root, config=config)

    @property
    def id(self) -> str:
        """A stable, filesystem-safe identifier derived from the path."""
        return id_for(self.root)

    @property
    def artifact_root(self) -> Path:
        remote = sshpaths.container(self.root)
        if remote is not None:
            return remote / "artifacts"
        workspace = os.environ.get("OMNITEX_ROOT")
        if workspace and not self.root.is_relative_to(Path(workspace)):
            return Path(workspace) / ".omnitex" / "external-projects" / self.id
        return self.root

    @property
    def build_dir(self) -> Path:
        return self.artifact_root / self.config.build_dir

    @property
    def state_dir(self) -> Path:
        path = self.artifact_root / STATE_DIR
        path.mkdir(parents=True, exist_ok=True)
        # A .gitignore of "*" ignores everything here including itself, no
        # matter what the project's own .gitignore says.  Without it, a
        # project whose .gitignore predates NextTex would have every version
        # blob and every deleted file swept into its next commit.
        ignore = path / ".gitignore"
        if not ignore.exists():
            try:
                ignore.write_text("*\n", encoding="utf-8")
            except OSError:
                pass
        return path

    # -- path safety ----------------------------------------------------
    def resolve(self, relative: str, root: Path | None = None) -> Path:
        """Resolve a client-supplied path, refusing to leave the project.

        Every path from the browser goes through here.  `..` segments and
        absolute paths are the obvious attack; a symlink pointing outside
        the project is the one that is easy to forget, which is why this
        resolves fully before comparing rather than just normalising.

        `root` is the root already resolved, for a caller checking many
        paths at once; see `resolve_for_write`.
        """
        candidate = (self.root / relative).resolve()
        root = root if root is not None else self.root.resolve()
        if candidate != root and root not in candidate.parents:
            raise PathRefused(f"path escapes the project: {relative}")
        return candidate

    def resolve_for_read(self, relative: str, root: Path | None = None) -> Path:
        """`resolve`, and then refuse internal control directories (`.git`, `.nexttex`, `.claude`, `.agents`)."""
        root = root if root is not None else self.root.resolve()
        target = self.resolve(relative, root)
        if is_control_dir_path(target.relative_to(root)):
            raise PathRefused(f"access to control directory is not allowed: {relative}")
        return target

    def resolve_for_write(self, relative: str, root: Path | None = None) -> Path:
        """`resolve`, and then refuse the files that are instructions.

        For writes whose path was proposed by somebody other than the person
        at the keyboard: a collaborating peer, or an upload.  Resolving first
        matters, because a symlink is how `.git/config` gets written under a
        name that does not say `.git`.

        A caller fencing many paths in one go passes `root`, resolved once:
        each call otherwise resolves the root twice beside the path itself,
        and on 18 and 29 November 2026 a collaboration store fencing every
        file it had not seen before spent up to 5 s of the event loop in
        `realpath` at a load average near 200. Resolved anew for each batch,
        never kept: a root that moves is refused, not followed.
        """
        root = root if root is not None else self.root.resolve()
        target = self.resolve(relative, root)
        if is_control_path(target.relative_to(root)):
            raise PathRefused(f"not a file this project accepts: {relative}")
        return target

    def relative(self, path: Path) -> str:
        # With forward slashes on every platform: the browser, the manifest
        # and the history all name files that way, and `str()` of a path
        # on Windows said `chapters\\one.tex`, which a tab showed (Q-071).
        return Path(path).resolve().relative_to(self.root.resolve()).as_posix()

    def _relative_below(self, path: Path) -> str:
        """The relative path of something reached by walking from the root.

        No resolve: the caller built this path by stepping down from
        `self.root`, which is already absolute, and following a symlinked
        chapter directory to wherever it points would name the file
        something the file tree cannot open.
        """
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return self.relative(path)

    # -- the file tree --------------------------------------------------
    def _excluded(self, path: Path) -> bool:
        name = path.name
        if ignored_directory(path) or is_ours(name):
            return True
        if name in set(self.config.exclude):
            return True
        # The build directory is excluded by configuration rather than by
        # name, since a project can call it anything.  Compared as built
        # rather than as resolved: both sides descend from the same root, so
        # resolving them was four `realpath` calls per entry in the tree.
        if path == self.build_dir:
            return True
        return False

    def tree(self) -> dict:
        """The project's files, as a nested structure for the file tree.

        One `scandir` per folder, whose entries already know whether they
        are a folder and, on Windows, their size. It was `iterdir` with a
        `stat` for the sort, another for the exclusion, another for the
        kind and a fourth for the size, and the configured exclusions built
        into a set again for every entry: 275 ms on a project with fifty
        folders of a hundred data files each, asked after every change to
        the project's shape. Same answer, entry for entry.
        """
        excluded = set(self.config.exclude)
        build_dir = self.build_dir

        def skipped(name: str, path: Path, is_dir: bool) -> bool:
            if name in IGNORED_DIRS or is_ours(name) or name in excluded:
                return True
            if is_dir:
                if path == build_dir:
                    return True
                try:
                    return (path / VENV_MARKER).is_file()
                except OSError:
                    return False
            return False

        root = self.root.resolve()

        def leaves(path: Path) -> bool:
            """Whether a link resolves outside the project."""
            try:
                target = path.resolve()
            except (OSError, RuntimeError):
                return True
            return target != root and root not in target.parents

        not_shared = self.not_shared

        def walk(directory: Path, prefix: str, outside: bool = False,
                 held_out: bool = False) -> list[dict]:
            entries: list[dict] = []
            try:
                with os.scandir(directory) as found:
                    listed = []
                    for entry in found:
                        try:
                            is_dir = entry.is_dir()
                        except OSError:
                            is_dir = False
                        listed.append((entry, is_dir))
            except OSError:
                return entries
            # Folders first, then by name without case, as before.
            listed.sort(key=lambda item: (not item[1], item[0].name.lower()))
            for entry, is_dir in listed:
                name = entry.name
                path = directory / name
                if skipped(name, path, is_dir):
                    continue
                relative = prefix + name
                # A link to somewhere outside the project, or anything under
                # one. Listed, since it is the writer's and TeX reads it,
                # and marked: a share leaves it out, because what it points
                # at is not the project's to send, and the path refused to
                # read it, so a joiner got an empty file of its name.
                try:
                    linked = entry.is_symlink()
                except OSError:
                    linked = False
                out = outside or (linked and leaves(path))
                unshared = (
                    not out and (held_out or not_shared(relative, is_dir))
                )
                if is_dir:
                    entries.append({
                        "name": name,
                        "path": relative,
                        "type": "dir",
                        "children": walk(path, relative + "/", out, unshared),
                        **({"link": "outside"} if out else {}),
                        **({"notShared": True} if unshared else {}),
                    })
                else:
                    try:
                        stat = entry.stat()
                        size, mtime = stat.st_size, stat.st_mtime
                        kind = kind_of_file(path, size, stat.st_mtime_ns)
                    except OSError:
                        size, mtime = 0, 0.0
                        kind = kind_of(name)
                    entries.append({
                        "name": name,
                        "path": relative,
                        "type": "file",
                        "kind": kind,
                        "size": size,
                        # So a thumbnail cached per file is redrawn when
                        # the file is, and not before.
                        "mtime": mtime,
                        **({"link": "outside"} if out else {}),
                        **({"notShared": True} if unshared else {}),
                    })
            return entries

        return {
            "name": self.config.name,
            "path": "",
            "type": "dir",
            "children": walk(self.root, ""),
        }

    def as_dict(self) -> dict:
        return {
            **sshpaths.origin(self.root),
            "id": self.id,
            "name": self.config.name,
            "root": str(self.root),
            "buildDir": self.config.build_dir,
            "checkCommand": self.config.check_command,
            "autocompile": self.config.autocompile,
            "markErrors": self.config.mark_errors,
            "markWarnings": self.config.mark_warnings,
            "engine": self.config.engine,
            "shellEscapeAsked": self.config.shell_escape,
            "pageLimit": self.config.page_limit,
            "blind": self.config.blind,
            "pdfa": self.config.pdfa,
            "language": self.config.language,
            "wordLimits": dict(self.config.word_limits),
            "keepAllVersions": self.config.keep_all_versions,
            "notShared": list(self.config.not_shared),
            "notSharedDefaults": self.config.not_shared_defaults,
            "hiddenWarnings": {document: list(shapes)
                               for document, shapes in self.config.hide_warnings.items()},
        }

    @property
    def not_shared(self) -> NotShared:
        """The matcher for what a share leaves out, as the config says now."""
        key = (tuple(self.config.not_shared), self.config.not_shared_defaults)
        held = getattr(self, "_not_shared", None)
        if held is None or held[0] != key:
            held = (key, NotShared(self.root, list(key[0]), key[1]))
            self._not_shared = held
        return held[1]


# ---------------------------------------------------------------------------
# The registry of known projects.


@dataclass
class RegistryEntry:
    path: str
    name: str
    last_opened: float = 0.0
    # `active`, `archived` or `trashed`.  Archived is out of the way and
    # kept; trashed is on the way out, until the writer deletes the entry
    # for good.  A registry written before the states existed reads as all
    # active, which is what it was.
    state: str = "active"
    state_at: float = 0.0


PROJECT_STATES = ("active", "archived", "trashed")


def id_for(root: Path | str) -> str:
    """The identifier of the project at a path, without opening it.

    Opening one reads its config, and a session opening a project with no
    preview list then guesses its document, which walks the whole tree
    reading the first four kilobytes of every .tex it finds.  The project
    list did that for every project on the screen, and again for every
    entry it stepped past while looking one up by id.
    """
    import hashlib

    return hashlib.sha256(
        str(Path(root).expanduser().resolve()).encode()
    ).hexdigest()[:12]


class Registry:
    """Which projects this NextTex instance knows about.

    Projects are registered, not imported: the registry stores a path and
    nothing else, so removing a project from NextTex never touches the files.
    """

    def __init__(self, path: Path | None = None):
        self.path = path or (state_home() / "projects.json")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _read(self) -> list[RegistryEntry]:
        with self._lock:
            if not self.path.exists():
                return []
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                return []
            # Only the fields this version knows about.  A registry written by
            # a newer NextTex carries keys we have never heard of, and passing
            # those to the dataclass would raise -- taking down the project
            # list, which is the first thing every screen reads.
            known = {field for field in RegistryEntry.__dataclass_fields__}
            entries = []
            for item in raw:
                if not isinstance(item, dict) or "path" not in item:
                    continue
                fields = {k: v for k, v in item.items() if k in known}
                fields.setdefault("name", Path(str(fields["path"])).name)
                try:
                    entries.append(RegistryEntry(**fields))
                except (TypeError, ValueError):
                    continue
            return entries

    def _write(self, entries: list[RegistryEntry]) -> None:
        with self._lock:
            write_atomically(
                self.path,
                json.dumps([asdict(e) for e in entries], indent=2),
                durable=False,
            )

    def list(self) -> list[dict]:
        entries = self._read()
        result = []
        # Most recently opened first; two opened in the same moment, which
        # a hand-written registry or a seeded one can hold, by name and
        # then by path, so the order is a function of the entries and not
        # of the order they were written in.
        for entry in sorted(
            entries, key=lambda e: (-e.last_opened, e.name.casefold(), e.path)
        ):
            exists = Path(entry.path).is_dir()
            result.append({
                **sshpaths.origin(Path(entry.path)),
                "path": entry.path,
                "name": entry.name,
                "lastOpened": entry.last_opened,
                "state": entry.state if entry.state in PROJECT_STATES else "active",
                "stateAt": entry.state_at,
                # A project whose directory has gone is shown, not silently
                # dropped: the user moved it, and should be told so.
                "missing": not exists,
                # Identified whether or not the folder is still there.  This
                # used to be null for a missing project, which meant the one
                # thing you can still usefully do with a dead entry --
                # remove it, or say where the folder went -- was the one
                # thing with no id to address it by, and the Remove button
                # quietly did nothing.  A registry entry is a path, and it
                # has an identity even when nothing is at the end of it.
                "id": id_for(entry.path),
            })
        return result

    def add(self, root: Path | str) -> Project:
        """Register a folder, or touch the entry it already has.

        A folder already in the list keeps its entry's state: adding it
        wrote a fresh entry over one that was archived or in the trash, so
        the project came back as active without the Restore the projects
        screen offers for exactly that (Q-026). `relocate` already carried
        the state across. Opening the project afterwards is still what
        makes it active, as it is from the archive's own view.
        """
        project = Project.open(root)
        with self._lock:
            entries, state, state_at = [], "active", 0.0
            existing_when: float | None = None
            for entry in self._read():
                if Path(entry.path) == project.root:
                    state, state_at = entry.state, entry.state_at
                    existing_when = entry.last_opened
                    continue
                entries.append(entry)
            entries.append(RegistryEntry(
                path=str(project.root),
                name=project.config.name,
                last_opened=time.time() if existing_when is None else existing_when,
                state=state,
                state_at=state_at,
            ))
            self._write(entries)
        return project

    def relocate(self, old: Path | str, new: Path | str) -> Project:
        """Point an existing entry at a different folder.

        The project is opened first and the registry written only if that
        succeeds, so a move that turns out to be wrong leaves the list
        exactly as it was rather than dropping an entry on the way.

        The entry keeps when it was last opened: the folder moved, the
        project did not become a new one, and the list is ordered by when
        each was last worked on.
        """
        project = Project.open(new)
        target = Path(old).expanduser().resolve()
        with self._lock:
            kept, when = [], None
            state, state_at = "active", 0.0
            for entry in self._read():
                here = Path(entry.path)
                if here == target:
                    when = entry.last_opened
                    # The folder moved; the project did not leave the archive.
                    state, state_at = entry.state, entry.state_at
                    continue
                # An entry already pointing at the destination is replaced by
                # this one rather than duplicated: two entries at one path share
                # an id, and the second would shadow the first everywhere.
                if here == project.root:
                    continue
                kept.append(entry)
            kept.append(RegistryEntry(
                path=str(project.root),
                name=project.config.name,
                last_opened=time.time() if when is None else when,
                state=state,
                state_at=state_at,
            ))
            self._write(kept)
        return project

    def set_state(self, root: Path | str, state: str) -> bool:
        """Archive a project, put it in the trash, or make it active
        again.  Answers whether an entry was there to change.  Nothing on
        disk but the registry is touched: a project is registered, not
        imported, and that holds in every state."""
        if state not in PROJECT_STATES:
            raise ValueError(f"not a project state: {state}")
        target = Path(root).expanduser().resolve()
        with self._lock:
            entries = self._read()
            for entry in entries:
                if Path(entry.path) == target:
                    if entry.state != state:
                        entry.state = state
                        entry.state_at = time.time()
                        self._write(entries)
                    return True
            return False

    def rename(self, root: Path | str, name: str) -> bool:
        """Give an entry the name the projects screen shows.  The folder
        is not touched; the name the project carries is its
        `nexttex.toml`, which the caller writes.  Answers whether an
        entry was there to rename."""
        target = Path(root).expanduser().resolve()
        with self._lock:
            entries = self._read()
            for entry in entries:
                if Path(entry.path) == target:
                    if entry.name != name:
                        entry.name = name
                        self._write(entries)
                    return True
            return False

    def remove(self, root: Path | str) -> None:
        target = Path(root).expanduser().resolve()
        with self._lock:
            self._write([e for e in self._read() if Path(e.path) != target])

    def touch(self, root: Path | str) -> None:
        target = Path(root).expanduser().resolve()
        with self._lock:
            entries = self._read()
            for entry in entries:
                if Path(entry.path) == target:
                    entry.last_opened = time.time()
                    self._write(entries)
                    return

    def path_for(self, project_id: str) -> Path | None:
        """Where an entry points, without needing anything to be there.

        `find` opens the project and so cannot answer for one whose folder
        has been moved or deleted -- which is exactly when a caller needs to
        know the path, to drop the entry or to repoint it.
        """
        for entry in self._read():
            if id_for(entry.path) == project_id:
                return Path(entry.path)
        return None

    def find(self, project_id: str) -> Project | None:
        for entry in self._read():
            root = Path(entry.path)
            if not root.is_dir():
                continue
            if id_for(root) == project_id:
                return Project.open(root)
        return None


# ---------------------------------------------------------------------------
# Documents: which files are previewed, and which one to start with.


def guess_document(root: Path) -> str | None:
    """The best file to preview when nothing has said which.

    A document is a `.tex` with `\\documentclass` and `\\begin{document}`;
    a project can contain many .tex files and only some of them compile.
    Conventional names and a place at the root win ties.  None when the
    folder has no document at all, which is what a brand new project is
    until the template is loaded: guessing `main.tex` for it, as this used
    to, meant registering a file that was not there.
    """
    candidates: list[tuple[int, str]] = []
    for path in sorted(root.rglob("*.tex")):
        if under_ignored_directory(root, path.relative_to(root)):
            continue
        if is_ours(path.name):
            continue
        try:
            head = path.read_text(encoding="utf-8", errors="replace")[:4000]
        except OSError:
            continue
        if "\\documentclass" not in head:
            continue
        score = 0
        if "\\begin{document}" in head:
            score += 10
        if path.parent == root:
            score += 5
        if path.stem in {"main", "thesis", "dissertation", "paper", "report"}:
            score += 5
        candidates.append((score, path.relative_to(root).as_posix()))
    if not candidates:
        return None
    return max(candidates)[1]


class PreviewList:
    """The documents on the preview strip, in order, for this install.

    Kept in `.nexttex/previews.json` rather than `nexttex.toml` because it is
    viewer state, like the editor's open tabs: the toml is shared with
    collaborators, and the preview follows whichever file is being written,
    so a list kept there would grow on every screen the project is open on
    whenever one writer changed tabs.  `.nexttex/` is never synced.

    `load` distinguishes a list that was never written (None) from an empty
    one, because the first is the cue to inherit what an older toml said.
    """

    NAME = "previews.json"

    def __init__(self, state_dir: Path):
        self.path = state_dir / self.NAME

    def load(self) -> list[str] | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, str) and item]

    def save(self, names: list[str]) -> None:
        try:
            write_atomically(self.path, json.dumps(list(names)), durable=False)
        except OSError:
            # Losing the list costs a guess at the next open, not the work.
            pass
