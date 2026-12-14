"""Which documents a file belongs to.

A project used to have one compiled document, so the question never arose:
every save rebuilt the only thing there was to rebuild. With a dissertation
and its supplementary information side by side, a save has to rebuild the
documents that actually read the saved file and leave the others alone --
editing `chapter3.tex` must not spend eighteen seconds rebuilding an `esi.pdf`
that has never heard of it.

Nothing here touches the compiler or the server. It reads LaTeX source and
answers two questions: what does this document pull in, and which files in
this project could stand on their own as documents.

The scanning is deliberately shallow. A real TeX parser would have to expand
macros to know what `\\input\\chapterfile` means, and a writer who does that
is not served by a wrong answer delivered confidently -- so an unrecognised
file falls back to a rule that over-builds rather than under-builds, and the
comment on `owners` says which way and why.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from .texscan import is_live as _live

#: A command is reachable only if no comment starts before it on its line.
#: A percent starts a comment, so nothing after one is real; but `\%` is a
#: *printed* percent sign and the line goes on. `^[^%\n]*` could not tell
#: them apart, so a sentence like "we recovered 95\% of it" made every
#: `\input` after it on that line invisible to the dependency scan and to
#: the chapter scoping: a chapter silently stopped being rebuilt when its
#: parent line gained a percent.
#:
#: The first fix put the distinction into the patterns themselves, as a
#: line-anchored head of "either an ordinary character or a backslash and
#: whatever it escapes". That is correct and it is slow: the head is a
#: general group repeated per character rather than one character-class
#: run, and it backtracks through every line to find the command, so the
#: dependency scan took two and a half times as long and opening a project
#: went from 94 ms to 250 ms on the bench. It also found one command per
#: line, the last, since the anchor cannot match twice on one line. The
#: patterns are now plain scanners for the command, and `uncommented`
#: checks the prefix of the line for each hit, which costs a short
#: backwards scan per command found rather than a backtrack per character
#: of the file, and finds every command on a line.


def uncommented(pattern: re.Pattern, text: str):
    """Every match of `pattern` that is not behind a comment on its line."""
    for match in pattern.finditer(text):
        start = match.start()
        if _live(text, text.rfind("\n", 0, start) + 1, start):
            yield match


#: Everything that can pull one file into another.
#:
#: `\\subfile` and `\\includestandalone` matter more than they look: both name
#: a file that carries its own `\\documentclass`, and without them every
#: `figures/plot.tex` in a project using the standalone or subfiles class
#: would be offered as a document to preview in its own right.
SCAN = re.compile(
    r"""
    \\(?:
        (?P<inc>include|input|subfile|includestandalone)\s*\{(?P<incarg>[^}]*)\}
      | (?P<imp>import|subimport|subimportfrom)\s*\{(?P<dir>[^}]*)\}\s*\{(?P<file>[^}]*)\}
      | (?P<bib>bibliography|addbibresource)\s*\{(?P<bibarg>[^}]*)\}
      | (?P<gfx>includegraphics)\s*(?:\[[^\]]*\]\s*)?\{(?P<gfxarg>[^}]*)\}
    )
    """,
    re.X,
)

#: `\\input foo` without braces is legal and reasonably common in older
#: preambles, and the braced pattern above cannot see it.
BARE_INPUT = re.compile(r"\\input\s+([^\s{}\\%]+)")

DOCUMENTCLASS = re.compile(r"\\documentclass")
BEGIN_DOCUMENT = re.compile(r"\\begin\s*\{document\}")

#: Tried in order against a figure named without a suffix: pdflatex's own
#: order, and then SVG, which the `svg` package draws.
GRAPHIC_SUFFIXES = (".pdf", ".png", ".jpg", ".jpeg", ".eps", ".svg")

#: `\\graphicspath{{dir1/}{dir2/}}`, permitting optional whitespace between braces.
GRAPHICSPATH = re.compile(r"\\graphicspath\s*\{((?:\s*\{[^{}]*\})*)\s*\}")

#: Tried in order against a reference that names no suffix of its own.
SUFFIXES = {
    "inc": (".tex", ".ltx"),
    "imp": (".tex", ".ltx"),
    "bib": (".bib",),
    "gfx": GRAPHIC_SUFFIXES,
}


def graphics_dirs_from_text(text: str) -> list[str]:
    """Every `\\graphicspath` directory named in `text`, in order, ignoring comments."""
    found: list[str] = []
    for match in uncommented(GRAPHICSPATH, text):
        for one in re.findall(r"\{([^{}]*)\}", match.group(1)):
            one = one.strip()
            if one and one not in found:
                found.append(one)
    return found


#: Suffixes TeX supplies itself, so a source names the file by its stem:
#: `\\includegraphics{plot}`, `\\usepackage{house}`, `\\bibliographystyle{ours}`.
#: Any other file is mentioned only by its whole name.
IMPLIED_SUFFIXES = frozenset({
    ".pdf", ".png", ".jpg", ".jpeg", ".eps", ".ps", ".svg", ".mps", ".jbig2", ".jb2",
    ".bib", ".sty", ".cls", ".bst", ".bbx", ".cbx", ".lbx", ".dbx", ".def", ".cfg",
    ".clo", ".fd", ".otf", ".ttf", ".pgf", ".tikz",
})

#: A run of the characters a file name or path is written with.
NAME_TOKEN = re.compile(r"[A-Za-z0-9_.\-/]+")


def names_in(text: str) -> frozenset[str]:
    """Every name a text could be using for a file: each path-like token,
    its last component, and that component without its suffix."""
    found: set[str] = set()
    for token in NAME_TOKEN.findall(text):
        base = token.rsplit("/", 1)[-1]
        found.add(base)
        stem, dot, _suffix = base.rpartition(".")
        if dot and stem:
            found.add(stem)
    return frozenset(found)


def is_standalone(text: str) -> bool:
    """Could this text be compiled on its own?

    Both markers are required. `\\documentclass` alone is satisfied by a
    figure written for the standalone class, which is a document in the
    narrow sense and never one a writer wants a preview tab for.
    """
    return (
        next(uncommented(DOCUMENTCLASS, text), None) is not None
        and next(uncommented(BEGIN_DOCUMENT, text), None) is not None
    )


def references(text: str) -> list[tuple[str, str]]:
    """Every file this text names, as `(kind, reference)` pairs.

    The reference is exactly what was written -- resolving it needs to know
    which file it was written in, which is `resolve`'s job.
    """
    found: list[tuple[str, str]] = []
    for match in uncommented(SCAN, text):
        if match.group("inc"):
            found.append(("inc", match.group("incarg")))
        elif match.group("imp"):
            # \import{dir/}{file} -- the two arguments are joined, and the
            # directory is relative to the importing file like any other.
            found.append(("imp", match.group("dir") + match.group("file")))
        elif match.group("bib"):
            # \addbibresource takes one; \bibliography takes a comma list.
            for one in match.group("bibarg").split(","):
                if one.strip():
                    found.append(("bib", one.strip()))
        elif match.group("gfx"):
            found.append(("gfx", match.group("gfxarg")))
    for match in uncommented(BARE_INPUT, text):
        found.append(("inc", match.group(1)))
    return found


def resolve(root: Path, source: Path, kind: str, reference: str) -> Path | None:
    """Where a reference points, or None if it leaves the project.

    Relative to the referring file first and the project root second, which
    is what TeX itself does. `\\usepackage{amsmath}` and friends are not
    scanned at all: they resolve into the TeX tree, and a dependency that
    lives outside the project is one a writer cannot edit here anyway.
    """
    reference = reference.strip().replace("\\", "/")
    if not reference or reference.startswith("/"):
        return None
    bases = [source.parent, root]
    names = [reference]
    if not Path(reference).suffix:
        names += [reference + suffix for suffix in SUFFIXES.get(kind, (".tex",))]
    for base in bases:
        for name in names:
            candidate = (base / name).resolve()
            try:
                candidate.relative_to(root.resolve())
            except ValueError:
                continue  # escapes the project
            if candidate.is_file():
                return candidate
    return None


class DependencyGraph:
    """What each document reads, cached per file and rebuilt as files change.

    Two layers. The per-file edges are cached against the file's size and
    modification time, so a save re-parses one file rather than the project.
    The document-to-files map is derived from those edges by a walk, and is
    thrown away whenever any edge changes -- on a forty-file thesis that walk
    is a few hundred steps and costs less than deciding whether to do it.
    """

    def __init__(self, root: Path, skip: Callable[[Path], bool] | None = None):
        self.root = root.resolve()
        self._skip = skip or (lambda _: False)
        self._edges: dict[str, tuple[tuple[int, int], list[str]]] = {}
        # What each file's text references, before resolving any of it to a
        # file. Valid while the file's size and time are, whatever happens
        # elsewhere, so `invalidate` keeps it: a rename or an upload changes
        # what a reference resolves to and never what the text says. It
        # used to clear the parse with the resolution, and re-parsing a
        # thesis after every structural change was three quarters of the
        # cost of telling the browser what can be previewed.
        self._refs: dict[str, tuple[tuple[int, int], list[tuple[str, str]]]] = {}
        # Whether each file stands alone as a document, under the same
        # stamp: the candidates list read every unread `.tex` again on each
        # structural change.
        self._alone: dict[str, tuple[tuple[int, int], bool]] = {}
        # The names each source uses, under the same stamp, for a file the
        # walk cannot place: see `owners`.
        self._names: dict[str, tuple[tuple[int, int], frozenset[str]]] = {}
        self._walked: dict[tuple[str, ...], dict[str, set[str]]] = {}
        self._parented: dict[str, list[str]] | None = None

    # -- cache maintenance --------------------------------------------------

    def note_changed(self, relative: str) -> None:
        self._edges.pop(relative, None)
        self._refs.pop(relative, None)
        self._names.pop(relative, None)
        self._walked.clear()
        self._parented = None

    def invalidate(self) -> None:
        """Everything. For a rename, a delete, or an upload."""
        self._edges.clear()
        self._walked.clear()
        self._parented = None

    # -- the graph ----------------------------------------------------------

    def _relative(self, path: Path) -> str | None:
        try:
            return path.resolve().relative_to(self.root).as_posix()
        except ValueError:
            return None

    def _edges_for(self, relative: str) -> list[str]:
        path = self.root / relative
        try:
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            return []
        cached = self._edges.get(relative)
        if cached and cached[0] == stamp:
            return cached[1]
        parsed = self._refs.get(relative)
        if parsed and parsed[0] == stamp:
            found = parsed[1]
        else:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return []
            found = references(text)
            self._refs[relative] = (stamp, found)
        out: list[str] = []
        for kind, reference in found:
            target = resolve(self.root, path, kind, reference)
            if target is None:
                continue
            name = self._relative(target)
            if name and name not in out:
                out.append(name)
        self._edges[relative] = (stamp, out)
        return out

    def _walk(self, documents: Sequence[str]) -> dict[str, set[str]]:
        """For each document, every file it reads, transitively."""
        key = tuple(documents)
        cached = self._walked.get(key)
        if cached is not None:
            return cached
        result: dict[str, set[str]] = {}
        for document in documents:
            seen = {document}
            queue = [document]
            while queue:
                current = queue.pop()
                for edge in self._edges_for(current):
                    if edge in seen:
                        continue
                    seen.add(edge)
                    # Only .tex files can pull in further files; a .bib or a
                    # figure is a leaf, and opening one to look would be a
                    # wasted read on every walk.
                    if edge.endswith((".tex", ".ltx")):
                        queue.append(edge)
            result[document] = seen
        self._walked[key] = result
        return result

    def owners(self, relative: str, documents: Sequence[str]) -> list[str]:
        """Which of `documents` should be rebuilt when `relative` changes.

        The fallbacks are the interesting part, and they are deliberately
        asymmetric:

        * An unrecognised `.tex` goes to the **first** document only. The
          usual unknown is a file the writer has just created and not yet
          `\\input` anywhere, and attributing it to every document would turn
          one build into several for the commonest case there is.
        * Anything else unrecognised -- a class or style file, a figure
          behind `\\graphicspath`, a listing read by `\\inputminted`, a
          pgfplots table -- goes to every document whose sources **mention
          its name**: the whole file name, or its stem where TeX supplies
          the suffix itself (`IMPLIED_SUFFIXES`). The walk follows only
          `\\input` and its kin, and under-attributing an asset produces a
          preview that silently stops updating, which is the worst way this
          feature can fail; the name is what every other way of reading a
          file has to write down.
        * A file no source mentions goes to **none**. It used to go to
          every document, and a calculation writing scratch files inside the
          project folder on 29 October 2026 queued a full build of all five
          documents on each of its writes for over two hours. A Markdown
          note was the first case of this rule, given its own before.
        """
        reach = self._walk(documents)
        matched = [name for name in documents if relative in reach[name]]
        if matched:
            return matched
        if relative.endswith((".tex", ".ltx")):
            return list(documents[:1])
        base = relative.rsplit("/", 1)[-1]
        stem, dot, suffix = base.rpartition(".")
        wanted = {base}
        if dot and stem and f".{suffix.lower()}" in IMPLIED_SUFFIXES:
            wanted.add(stem)
        return [
            name for name in documents
            if any(
                wanted & self._names_for(source)
                for source in reach[name]
                if source.endswith((".tex", ".ltx"))
            )
        ]

    def _names_for(self, relative: str) -> frozenset[str]:
        """The names one source uses, cached against its size and time."""
        path = self.root / relative
        try:
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            return frozenset()
        cached = self._names.get(relative)
        if cached and cached[0] == stamp:
            return cached[1]
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return frozenset()
        found = names_in(text)
        self._names[relative] = (stamp, found)
        return found

    def reverse(self, documents: Sequence[str]) -> dict[str, list[str]]:
        """Every known file mapped to the documents that read it.

        Shipped to the browser so the editor can mark the right preview
        stale the moment a key is pressed, rather than waiting for the
        server to say so a debounce later.
        """
        reach = self._walk(documents)
        out: dict[str, list[str]] = {}
        for document in documents:
            for name in reach[document]:
                out.setdefault(name, []).append(document)
        return out

    def _source_files(self) -> list[Path]:
        """Every `.tex` or `.ltx` in the project, skipping what cannot be one.

        A descent rather than `rglob("*")`, and the difference is not tidiness.
        `rglob` lists everything and leaves the filtering until afterwards, so
        it walked the whole of `.git` and the whole build directory, including
        every object file and every intermediate, on a path that runs when a
        writer opens a project.  Pruning a directory before descending into it
        is the same rule applied one step earlier.

        The rules are the ones that were applied after the fact before.
        Anything hidden, and anything under a hidden directory, is skipped:
        this is not tidiness either, because NextTex writes its own stand-in
        beside the main file when it builds part of a document, and that file
        is a copy of `main.tex`, so it has a documentclass, nothing reads it,
        and it was being offered to the writer as a second document to
        preview.  Caught against a real dissertation.

        The same rule that `Project.tree` applies with `_excluded`, expressed
        for a second walker, which is a thing worth noticing if either
        changes.
        """
        found: list[Path] = []

        def descend(directory: Path) -> None:
            try:
                entries = sorted(os.scandir(directory), key=lambda e: e.name)
            except OSError:
                return
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                path = Path(entry.path)
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if not self._skip(path):
                            descend(path)
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if path.suffix.lower() not in (".tex", ".ltx"):
                    continue
                if self._skip(path):
                    continue
                found.append(path)

        descend(self.root)
        return found

    def reachable(self, documents: Sequence[str]) -> set[str]:
        """Every file any of these documents reads."""
        reach = self._walk(documents)
        return {name for files in reach.values() for name in files}

    # -- climbing -----------------------------------------------------------

    def _parents(self) -> dict[str, list[str]]:
        """Every file mapped to the source files that read it, project-wide.

        The forward walk starts from the documents already registered, so it
        cannot answer "who reads this file" for a document nobody has
        previewed yet.  This inverts every source file's edges instead, and
        is cached until an edge changes: the per-file edges are already
        cached against size and mtime, so rebuilding it after a save is a
        stat per file and one parse.
        """
        cached = self._parented
        if cached is not None:
            return cached
        out: dict[str, list[str]] = {}
        for path in self._source_files():
            name = self._relative(path)
            if name is None:
                continue
            for edge in self._edges_for(name):
                readers = out.setdefault(edge, [])
                if name not in readers:
                    readers.append(name)
        self._parented = out
        return out

    def root_of(self, relative: str, prefer: Sequence[str] = ()) -> str | None:
        """The document a file belongs to, climbing to the top of the chain.

        A file nothing reads is its own root, and is a document if it stands
        alone.  A file something reads belongs to whatever reads it, and if
        that is itself read by another, to that one, until a file nobody
        reads: a chapter `\\input` by a part `\\input` by the thesis previews
        the thesis.  A `\\subfile` chapter has a documentclass of its own and
        is still read by its parent, so the parent wins, which is what a
        writer opening the chapter wants on the page.

        Several roots can read one file, a shared block of text between two
        variants of a resume being the case.  `prefer` breaks the tie: the
        first root listed there that is reachable wins, so a caller passes
        the document on screen and then the others already previewed, and
        the preview never changes under the writer for a file both show.
        After that the tie goes to the first root by path, so the answer is
        the same on every open.  None for a fragment nothing reads and that
        cannot stand alone: there is nothing to preview for it.
        """
        parents = self._parents()
        roots: list[str] = []
        seen = {relative}
        stack = [relative]
        while stack:
            current = stack.pop()
            above = [name for name in parents.get(current, []) if name not in seen]
            if not above and not parents.get(current):
                roots.append(current)
                continue
            if not above:
                # Every reader is already on the path: a cycle with no way
                # out, which the writer's TeX would loop on too.  The file
                # itself is the best answer there is.
                roots.append(current)
            for name in above:
                seen.add(name)
                stack.append(name)
        rank = {name: index for index, name in enumerate(prefer)}
        roots.sort(key=lambda name: (rank.get(name, len(rank)), name))
        if relative not in roots:
            # Tried last.  A file whose only readers loop back to it is as
            # much a root as anything on the loop, and the one that can
            # build is the answer.
            roots.append(relative)
        for name in roots:
            # A preferred root is a registered document, so it stands alone
            # by construction and need not be read again.
            if name in rank:
                return name
            try:
                text = (self.root / name).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if is_standalone(text):
                return name
        return None

    # -- finding documents --------------------------------------------------

    def standalone_candidates(self, documents: Sequence[str]) -> list[str]:
        """Files that could be previewed as documents in their own right.

        A file qualifies when it carries both `\\documentclass` and
        `\\begin{document}`, is not already one of `documents`, and nothing
        already reads it. The last clause is what keeps a subfiles chapter
        and a standalone figure off the list: both are documents by the
        letter of it, and neither is one anybody wants a preview tab for.

        `reachable` includes the documents themselves, which is what excludes
        the ones already registered -- this is a list of what could be added,
        so what is already there does not belong on it.
        """
        read = self.reachable(documents)
        found: list[str] = []
        for path in self._source_files():
            name = self._relative(path)
            if name is None or name in read:
                continue
            if self._stands_alone(name, path):
                found.append(name)
        return found

    def _stands_alone(self, name: str, path: Path) -> bool:
        try:
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            return False
        cached = self._alone.get(name)
        if cached and cached[0] == stamp:
            return cached[1]
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        answer = is_standalone(text)
        self._alone[name] = (stamp, answer)
        return answer


def documents_in(root: Path, texts: Iterable[tuple[str, str]]) -> list[str]:
    """The standalone documents among `(relative path, text)` pairs.

    The text-only half of `standalone_candidates`, for callers that have
    already read the files -- `ProjectConfig._guess_main` scores every `.tex`
    in a project and should not read them all twice.
    """
    return [name for name, text in texts if is_standalone(text)]
