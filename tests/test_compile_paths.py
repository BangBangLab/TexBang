"""Which build path an edit takes, and how a document is scoped.

The rule these protect: testing whether a file *contains* a citation puts
every real chapter on the slow path forever, because every real chapter cites
something.  What matters is whether the set of keys changed.
"""

import time
from pathlib import Path

import pytest

from nexttex.compile import (
    CompileScheduler,
    ProjectPaths,
    included_targets,
    reference_fingerprint,
    supports_partial,
)

CHAPTER = r"""\section{Theory}
The wavefunction \cite{smith2020} evolves. See \ref{fig:one}.
\label{sec:theory}
"""


def scheduler(tmp_path: Path) -> CompileScheduler:
    paths = ProjectPaths(
        root=tmp_path, main=tmp_path / "main.tex", build_dir=tmp_path / "build"
    )
    return CompileScheduler(paths)


def test_typing_prose_beside_a_citation_stays_on_the_fast_path(tmp_path):
    build = scheduler(tmp_path)
    build._needs_full = False
    build.note_edit(tmp_path / "ch.tex", CHAPTER + "More prose.\n", CHAPTER)
    assert build._needs_full is False


def test_a_new_citation_key_forces_a_full_build(tmp_path):
    build = scheduler(tmp_path)
    build._needs_full = False
    build.note_edit(
        tmp_path / "ch.tex",
        CHAPTER.replace("smith2020", "smith2020,jones2021"),
        CHAPTER,
    )
    assert build._needs_full is True


def test_a_new_label_forces_a_full_build(tmp_path):
    build = scheduler(tmp_path)
    build._needs_full = False
    build.note_edit(tmp_path / "ch.tex", CHAPTER + r"\label{sec:new}", CHAPTER)
    assert build._needs_full is True


def test_editing_the_bibliography_forces_a_full_build(tmp_path):
    build = scheduler(tmp_path)
    build._needs_full = False
    build.note_edit(tmp_path / "references.bib", "@article{a,}", "")
    assert build._needs_full is True


def test_without_a_baseline_it_assumes_the_worst(tmp_path):
    build = scheduler(tmp_path)
    build._needs_full = False
    build.note_edit(tmp_path / "ch.tex", CHAPTER, None)
    assert build._needs_full is True


def test_each_reason_for_a_full_pass_is_named(tmp_path):
    # Thesis edits ran whole-document passes in November, 906 s of them
    # cancelled, and the build line could not say why.
    build = scheduler(tmp_path)
    assert build._full_because == ["first build"]
    build._needs_full, build._full_because = False, []
    build.note_edit(tmp_path / "ch.tex", CHAPTER + "More prose.\n", CHAPTER)
    assert build._full_because == []
    build.note_edit(tmp_path / "ch.tex", CHAPTER + "\\input{other}\n", CHAPTER)
    build.note_edit(
        tmp_path / "ch.tex", CHAPTER.replace("smith2020", "jones2021"), CHAPTER)
    # A label is a reference too, already named.
    build.note_edit(tmp_path / "ch.tex", CHAPTER + r"\label{sec:new}", CHAPTER)
    build.note_edit(tmp_path / "references.bib", "@article{a,}", "")
    build.note_edit(tmp_path / "main.tex", "x", "y")
    build.note_edit(tmp_path / "ch.tex", CHAPTER, None)
    build.note_edit(tmp_path / "ch.tex", None, CHAPTER)
    # A second edit with the same reason is not listed twice.
    build.note_edit(tmp_path / "main.tex", "x", "z")
    assert build._full_because == [
        "structure changed in ch.tex",
        "references changed in ch.tex",
        ".bib edited: references.bib",
        "main file edited",
        "no previous text for ch.tex",
        "no text given for ch.tex",
    ]


@pytest.mark.asyncio
async def test_a_full_build_reports_its_reasons(tmp_path, monkeypatch):
    import nexttex.compile as compile_module
    from nexttex.compile import Outcome

    build = scheduler(tmp_path)
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}x\\end{document}\n")
    build._needs_full, build._full_because = False, []
    build.note_edit(tmp_path / "main.tex", "x", "y")

    async def no_engine(*args, **kwargs):
        raise FileNotFoundError("latexmk")

    monkeypatch.setattr(compile_module.asyncio, "create_subprocess_exec", no_engine)
    result = await build.build(force_full=True)
    assert result.outcome is Outcome.NO_ENGINE
    assert result.engine_pass == "full"
    assert result.full_because == ("forced", "main file edited")


def test_fingerprint_ignores_where_the_keys_appear():
    a, b = reference_fingerprint(CHAPTER)
    moved, moved_labels = reference_fingerprint(
        "\\label{sec:theory}\n" + CHAPTER.replace("\\label{sec:theory}\n", "")
    )
    assert (a, b) == (moved, moved_labels)


def test_partial_builds_need_include_not_input():
    assert supports_partial(r"\include{chapters/one}")
    assert not supports_partial(r"\input{chapters/one}")


def test_included_targets_are_listed_in_order():
    source = r"""
    \include{chapters/01_introduction/01_introduction}
    % \include{chapters/commented_out}
    \include{chapters/02_theory/02_theory}
    """
    assert included_targets(source) == [
        "chapters/01_introduction/01_introduction",
        "chapters/02_theory/02_theory",
    ]


def test_a_full_build_asks_the_engine_for_synctex_data(tmp_path):
    """latexmk accepts -synctex=1 and quietly does not pass it on, so the
    engine has to be given its own command line.  Without this, adding a
    citation -- which forces a full build -- silently breaks double-click
    navigation until the next fast build."""
    from nexttex.compile import CompileScheduler

    build = scheduler(tmp_path)
    argv = build.full_argv(tmp_path / "main.tex")
    directive = next((a for a in argv if a.startswith("-pdflatex=")), "")
    assert "-synctex=1" in directive


def test_a_full_build_refuses_the_project_its_own_rc_file(tmp_path):
    """latexmk reads `latexmkrc` and then `.latexmkrc` out of the directory it
    runs in, which is the project root, and that file is arbitrary Perl.  The
    editor starts a build on its own a second and a half after somebody stops
    typing, so a project carrying one runs it without anybody deciding to --
    and a project is not always the writer's own work: it can be cloned, come
    from a template, or arrive from a collaborator."""
    build = scheduler(tmp_path)
    assert "-norc" in build.full_argv(tmp_path / "main.tex")


def test_the_rc_file_can_be_turned_back_on(tmp_path):
    """A project that genuinely needs one is a real thing to have.  The switch
    is on the install rather than in `nexttex.toml`, because a project
    carrying permission to run its own code is the same hole with a step in
    front of it."""
    paths = ProjectPaths(
        root=tmp_path, main=tmp_path / "main.tex", build_dir=tmp_path / "build"
    )
    build = CompileScheduler(paths, allow_rc=True)
    assert "-norc" not in build.full_argv(tmp_path / "main.tex")


def test_the_fast_path_never_read_one_anyway(tmp_path):
    """`fast_argv` is bare pdflatex, which has no rc file, so an ordinary
    keystroke was never the exposure -- only the full build was."""
    build = scheduler(tmp_path)
    assert build.fast_argv(tmp_path / "main.tex")[0] == "pdflatex"


def test_the_engine_is_asked_not_to_read_outside_the_project():
    r"""Asserted as a request, not as a fence, which is the honest shape of it.

    `openin_any=p` is passed for the engines that honour it.  The one this was
    developed against, pdfTeX 1.40.29 with kpathsea 6.4.2, reports the value
    back through `kpsewhich` and then ignores it: an absolute `\input` landed
    in the PDF under every setting, including "r", which only forbids
    dotfiles.  So this test says the variable is sent, and deliberately does
    not claim the file is unreachable, because on that engine it is not.
    """
    from nexttex.compile import LOG_ENV

    assert LOG_ENV["openin_any"] == "p"


def test_an_edit_during_a_build_still_gets_its_full_pass(tmp_path, monkeypatch):
    """The bug this defends against: a bibliography edit made while a full
    build was already running had its rebuild cancelled by that build
    finishing, and the new citation printed as [?] until something else
    happened to touch the preamble."""
    import asyncio

    scheduler = _scheduler(tmp_path)
    assert scheduler._needs_full is True

    started = asyncio.Event()
    let_it_finish = asyncio.Event()

    class SlowBuild:
        returncode = 0
        pid = 1

        async def wait(self):
            started.set()
            await let_it_finish.wait()
            return 0

    async def fake_exec(*args, **kwargs):
        return SlowBuild()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    async def scenario():
        build = asyncio.create_task(scheduler.build())
        await asyncio.wait_for(started.wait(), 2)
        # Mid-build, the writer edits the bibliography.
        scheduler.note_edit(tmp_path / "references.bib")
        let_it_finish.set()
        await asyncio.wait_for(build, 2)

    asyncio.run(scenario())
    assert scheduler._needs_full is True, "the newer edit still needs a full pass"


def test_a_build_with_nothing_new_behind_it_clears_the_flag(tmp_path, monkeypatch):
    """The other half: it must still stop asking for full builds forever."""
    import asyncio

    scheduler = _scheduler(tmp_path)

    class Build:
        returncode = 0
        pid = 1

        async def wait(self):
            return 0

    monkeypatch.setattr(
        asyncio, "create_subprocess_exec",
        lambda *a, **k: asyncio.sleep(0, result=Build()),
    )
    asyncio.run(scheduler.build())
    assert scheduler._needs_full is False


def _scheduler(tmp_path):
    from nexttex.compile import CompileScheduler, ProjectPaths

    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}x\\end{document}\n",
        encoding="utf-8",
    )
    return CompileScheduler(ProjectPaths(
        root=tmp_path, main=tmp_path / "main.tex", build_dir=tmp_path / "build",
    ))


def test_a_build_superseded_while_it_starts_up_stops_itself(tmp_path):
    """`cancel` reads `_process`, and that is None for the whole of a
    build's setup: deciding the scope, writing the shadow file, mirroring
    the build tree, spawning. A build arriving in that window cancelled
    nothing, and the older one then ran to its two minute timeout holding
    the lock the newer one was waiting on.

    `sleep` stands in for the engine. What is under test is the handover,
    not LaTeX, and a real build would make this depend on an installed
    engine and take as long as one.
    """
    import asyncio

    from nexttex.compile import Outcome

    (tmp_path / "main.tex").write_text(r"\documentclass{article}", encoding="utf-8")
    build = scheduler(tmp_path)
    build.timeout = 30

    # Long enough that finishing on its own is not an explanation.
    monkeypatched = ["sleep", "20"]
    build.fast_argv = lambda source, *rest, **more: monkeypatched
    build.full_argv = lambda source, *rest, **more: monkeypatched

    original = build._mirror_build_tree

    def supersede(main_source):
        # Exactly the window: after the lock, before the process exists.
        build._generation += 1
        return original(main_source)

    build._mirror_build_tree = supersede

    started = time.monotonic()
    result = asyncio.run(build.build())
    took = time.monotonic() - started

    assert result.outcome is Outcome.CANCELLED
    assert took < 10, f"it ran for {took:.1f}s rather than stopping"


def test_a_helper_shared_by_every_chapter_is_not_attributed_to_the_first(tmp_path):
    """Flat chapters are the ordinary layout, and this was the ordinary case.

    `chapter_for` matched a file to an `\\include` target by containing
    directory. With `chapters/01_intro`, `chapters/02_theory` and the rest
    all sitting in one directory, a helper under `chapters/` matched every
    one of them equally, and the loop kept the first. A fast build was then
    scoped to a chapter that has nothing to do with the file being edited:
    the writer's change was not in the pages that came back and nothing
    said why.

    Not scoped is the honest answer, and the caller already builds the
    whole document for it.
    """
    from nexttex.compile import chapter_for

    root = tmp_path
    targets = ["chapters/01_intro", "chapters/02_theory", "chapters/03_method"]
    helper = root / "chapters" / "shared_macros.tex"
    helper.parent.mkdir(parents=True)
    helper.write_text("")

    assert chapter_for(helper, root, targets) is None


def test_a_chapter_with_a_directory_of_its_own_still_scopes(tmp_path):
    """The case the directory match exists for, which must keep working."""
    from nexttex.compile import chapter_for

    root = tmp_path
    targets = ["chapters/01_intro/main", "chapters/02_theory/main"]
    helper = root / "chapters" / "02_theory" / "figures.tex"
    helper.parent.mkdir(parents=True)
    helper.write_text("")

    assert chapter_for(helper, root, targets) == "chapters/02_theory/main"


def test_an_exact_match_still_wins(tmp_path):
    from nexttex.compile import chapter_for

    root = tmp_path
    targets = ["chapters/01_intro", "chapters/02_theory"]
    chapter = root / "chapters" / "02_theory.tex"
    chapter.parent.mkdir(parents=True)
    chapter.write_text("")

    assert chapter_for(chapter, root, targets) == "chapters/02_theory"


def _engine_leaving(tmp_path, monkeypatch, logs: list[str]):
    """A fake engine that leaves the next log from `logs` behind each run."""
    import asyncio

    scheduler = _scheduler(tmp_path)
    (tmp_path / "build").mkdir(exist_ok=True)

    class Build:
        returncode = 0
        pid = 1

        async def wait(self):
            (tmp_path / "build" / "main.log").write_text(logs.pop(0), encoding="utf-8")
            return 0

    monkeypatch.setattr(
        asyncio, "create_subprocess_exec",
        lambda *a, **k: asyncio.sleep(0, result=Build()),
    )
    return scheduler


CLEAN = "(./main.tex\nOutput written on build/main.pdf (2 pages, 100 bytes).\n)\n"
UNDEFINED = (
    "(./main.tex\n"
    "LaTeX Warning: Citation `smith2020' on page 1 undefined on input line 4.\n"
    ")\n"
)
STALE = "(./main.tex\nLaTeX Warning: Please (re)run BibTeX.\n)\n"


def test_a_key_a_fast_pass_cannot_resolve_earns_a_full_one(tmp_path, monkeypatch):
    """The agent reported "built cleanly" with every citation a question
    mark, across repeated builds: each was a fast pass, which runs no
    bibtex, and nothing read the log for the fact that would have said so."""
    import asyncio

    scheduler = _engine_leaving(tmp_path, monkeypatch, [CLEAN, UNDEFINED])
    asyncio.run(scheduler.build())          # the session's first build is full
    assert scheduler._needs_full is False
    asyncio.run(scheduler.build())          # a fast pass, and a key it cannot reach
    assert scheduler._needs_full is True


def test_a_key_the_bibliography_never_had_does_not_make_every_build_full(tmp_path, monkeypatch):
    """A misspelled key survives every full pass.  Asking "was anything
    undefined" would turn every keystroke into a latexmk run; the rule is
    that the set changed since the last full pass."""
    import asyncio

    scheduler = _engine_leaving(tmp_path, monkeypatch, [UNDEFINED, UNDEFINED])
    asyncio.run(scheduler.build())
    assert scheduler._unresolved_after_full == frozenset({"smith2020"})
    assert scheduler._needs_full is False
    asyncio.run(scheduler.build())          # fast, same key still undefined
    assert scheduler._needs_full is False


def test_the_engine_asking_for_bibtex_earns_a_full_pass(tmp_path, monkeypatch):
    import asyncio

    scheduler = _engine_leaving(tmp_path, monkeypatch, [CLEAN, STALE])
    asyncio.run(scheduler.build())
    asyncio.run(scheduler.build())
    assert scheduler._needs_full is True


# A chapter that pulls in a table and defines a macro of its own, as the
# thesis's chapter 7 does.  `note_edit` compared two `re.Match` objects with
# `!=`, which is true for any two matches, so every edit to a file like this
# asked for a full pass: from 30 October 2026 each keystroke in chapter 7
# was a 9 s full build, and 757 s of them were cancelled by the next one.
STRUCTURED = r"""\section{NexusQC}
\newcommand{\nqc}{\textsc{NexusQC}}
Prose about \nqc{} and its design.
\input{tables/timings}
"""


def test_prose_in_a_file_that_inputs_another_stays_on_the_fast_path(tmp_path):
    build = scheduler(tmp_path)
    build._needs_full = False
    edited = STRUCTURED.replace("its design.", "its design, which is modular.")
    build.note_edit(tmp_path / "ch.tex", edited, STRUCTURED)
    assert build._needs_full is False


def test_changing_what_a_file_inputs_forces_a_full_build(tmp_path):
    build = scheduler(tmp_path)
    build._needs_full = False
    edited = STRUCTURED.replace("tables/timings", "tables/memory")
    build.note_edit(tmp_path / "ch.tex", edited, STRUCTURED)
    assert build._needs_full is True


def test_redefining_a_macro_forces_a_full_build(tmp_path):
    build = scheduler(tmp_path)
    build._needs_full = False
    edited = STRUCTURED.replace(r"\textsc{NexusQC}", r"\textsf{NexusQC}")
    build.note_edit(tmp_path / "ch.tex", edited, STRUCTURED)
    assert build._needs_full is True


def test_adding_an_input_forces_a_full_build(tmp_path):
    build = scheduler(tmp_path)
    build._needs_full = False
    build.note_edit(tmp_path / "ch.tex", CHAPTER + "\\input{extra}\n", CHAPTER)
    assert build._needs_full is True


def test_editing_the_main_file_still_forces_a_full_build(tmp_path):
    build = scheduler(tmp_path)
    build._needs_full = False
    build.note_edit(tmp_path / "main.tex", "x" + STRUCTURED, STRUCTURED)
    assert build._needs_full is True


def _watched(tmp_path, argv):
    """A scheduler whose engine is `argv`, watched every tenth of a second."""
    (tmp_path / "main.tex").write_text(r"\documentclass{article}", encoding="utf-8")
    build = scheduler(tmp_path)
    build.WATCH_EVERY = 0.1
    build.fast_argv = lambda source, *rest, **more: argv
    build.full_argv = lambda source, *rest, **more: argv
    return build


def _writer(seconds: float) -> list[str]:
    """An engine that writes to the build directory every 0.1 s for
    `seconds`, the way a slow pass over a long document does."""
    import sys
    return [sys.executable, "-c", (
        "import time, pathlib\n"
        "end = time.monotonic() + %r\n"
        "out = pathlib.Path('build') / 'main.log'\n"
        "out.parent.mkdir(exist_ok=True)\n"
        "while time.monotonic() < end:\n"
        "    with out.open('a') as f: f.write('[1]')\n"
        "    time.sleep(0.1)\n" % seconds
    )]


def test_a_slow_build_that_keeps_writing_is_not_stopped(tmp_path):
    """The thesis's full passes took 111 to 119 s under a load of 190 and
    were killed at 120 s, whole-build, every one.  A build whose files keep
    changing is working, however long it takes, so the stall window is
    measured from the last change."""
    import asyncio

    from nexttex.compile import Outcome

    # The window is longer than an interpreter takes to start on a loaded
    # host, and the writer runs for well over twice it.
    build = _watched(tmp_path, _writer(7.0))
    build.paths.build_dir.mkdir(exist_ok=True)
    build.timeout = 3.0
    result = asyncio.run(build.build())

    assert result.outcome is not Outcome.TIMEOUT
    assert result.duration >= 6.5


def test_a_build_that_writes_nothing_is_stopped_as_stalled(tmp_path):
    import asyncio

    from nexttex.compile import Outcome

    build = _watched(tmp_path, ["sleep", "20"])
    build.timeout = 0.5
    started = time.monotonic()
    result = asyncio.run(build.build())

    assert result.outcome is Outcome.TIMEOUT and result.stopped == "stalled"
    assert result.as_dict()["stopped"] == "stalled"
    assert time.monotonic() - started < 10


def test_a_build_that_writes_for_ever_is_stopped_at_the_ceiling(tmp_path):
    import asyncio

    from nexttex.compile import Outcome

    build = _watched(tmp_path, _writer(60))
    build.paths.build_dir.mkdir(exist_ok=True)
    build.timeout = 3.0
    build.ceiling = 5.0
    started = time.monotonic()
    result = asyncio.run(build.build())

    assert result.outcome is Outcome.TIMEOUT and result.stopped == "ceiling"
    assert time.monotonic() - started < 20


def test_a_keystroke_on_a_long_document_skips_a_full_pass_owed_only_to_the_bibliography(
    tmp_path, monkeypatch,
):
    """From 17 to 30 November 2026 the thesis, with its bibliography stale,
    ran a 4 to 50 s full pass on every keystroke, and the next keystroke
    cancelled it: 1939 s thrown away and a preview that did not move.  A
    keystroke takes a fast pass instead, still owing the full one, which
    the settling build after it runs; anything else still gets it."""
    import asyncio

    scheduler = _engine_leaving(tmp_path, monkeypatch, [CLEAN, STALE, STALE, CLEAN])
    asyncio.run(scheduler.build())                      # first build, full
    scheduler._full_ms = 40_000.0                       # as the thesis measures
    asyncio.run(scheduler.build())                      # fast; asks for bibtex
    assert scheduler._full_because == ["bibliography stale"]

    typed = asyncio.run(scheduler.build(typing=True))
    assert typed.engine_pass == "fast"
    assert scheduler.needs_full, "the full pass is still owed"
    settled = asyncio.run(scheduler.build())            # the settling build
    assert settled.engine_pass == "full"
    assert not scheduler.needs_full


def test_a_keystroke_on_a_short_document_keeps_its_full_pass(tmp_path, monkeypatch):
    """A full pass of a few pages is a second: it resolves the citation in
    the one build, and there is nothing to save."""
    import asyncio

    scheduler = _engine_leaving(tmp_path, monkeypatch, [CLEAN, STALE, CLEAN])
    asyncio.run(scheduler.build())
    scheduler._full_ms = 900.0
    asyncio.run(scheduler.build())
    assert asyncio.run(scheduler.build(typing=True)).engine_pass == "full"


def test_a_keystroke_owed_a_full_pass_for_anything_else_gets_it(tmp_path, monkeypatch):
    import asyncio

    scheduler = _engine_leaving(tmp_path, monkeypatch, [CLEAN, STALE, CLEAN])
    asyncio.run(scheduler.build())
    scheduler._full_ms = 40_000.0
    asyncio.run(scheduler.build())
    scheduler._require_full("main file edited")
    assert asyncio.run(scheduler.build(typing=True)).engine_pass == "full"
