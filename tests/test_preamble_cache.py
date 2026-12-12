"""Precompiled pdflatex preamble format (.fmt) cache tests."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from nexttex import synctex
from nexttex.compile import (
    CompileScheduler,
    Outcome,
    ProjectPaths,
    SCOPE_FULL_ABOVE_MS,
    _machine_build_limit,
    write_shadow,
)
from nexttex.preamble_cache import (
    PreambleCache,
    is_format_load_failure,
    preamble_fingerprint,
    split_preamble,
    write_body_shadow,
)

needs_pdflatex = pytest.mark.skipif(
    shutil.which("pdflatex") is None, reason="pdflatex is needed"
)


def _paths(root: Path, main_rel: str = "main.tex") -> ProjectPaths:
    return ProjectPaths(root=root, main=root / main_rel, build_dir=root / "build")


def test_split_preamble_handles_normal_commented_and_ineligible_sources():
    src = (
        "\\documentclass{article}\n"
        "% \\begin{document} inside comment\n"
        "\\usepackage{amsmath}\n"
        "\\begin{document}\n"
        "Hello.\n"
        "\\end{document}\n"
    )
    parts = split_preamble(src)
    assert parts is not None
    preamble, body = parts
    assert "\\usepackage{amsmath}" in preamble
    assert body.startswith("\\begin{document}")

    # Single-line document has no room to align lines with \includeonly.
    assert split_preamble("\\documentclass{article}\\begin{document}Hi\\end{document}") is None
    # Unsafe preamble constructs opt out cleanly.
    assert split_preamble("\\documentclass{article}\n\\includeonly{c1}\n\\begin{document}\nHi\n\\end{document}\n") is None
    assert split_preamble("\\documentclass{article}\n\\begin{filecontents}{a.bib}\n\\end{filecontents}\n\\begin{document}\nHi\n\\end{document}\n") is None


def test_preamble_fingerprint_invalidates_on_preamble_or_local_style_change(tmp_path):
    (tmp_path / "custom.sty").write_text("% v1\n", encoding="utf-8")
    (tmp_path / "macros.tex").write_text("\\newcommand{\\foo}{1}\n", encoding="utf-8")
    preamble = "\\documentclass{article}\n\\usepackage{custom}\n\\input{macros}\n"

    fp1 = preamble_fingerprint(
        preamble, project_root=tmp_path, workdir=tmp_path,
        engine_version="pdfTeX 3.14", shell_escape=False,
    )
    # Changing a local .sty changes the fingerprint.
    (tmp_path / "custom.sty").write_text("% version 2 longer\n", encoding="utf-8")
    fp2 = preamble_fingerprint(
        preamble, project_root=tmp_path, workdir=tmp_path,
        engine_version="pdfTeX 3.14", shell_escape=False,
    )
    assert fp2 != fp1

    # Changing a preamble \input file changes the fingerprint.
    (tmp_path / "macros.tex").write_text("\\newcommand{\\foo}{22}\n", encoding="utf-8")
    fp3 = preamble_fingerprint(
        preamble, project_root=tmp_path, workdir=tmp_path,
        engine_version="pdfTeX 3.14", shell_escape=False,
    )
    assert fp3 != fp2

    # Toggling shell_escape changes the fingerprint.
    fp4 = preamble_fingerprint(
        preamble, project_root=tmp_path, workdir=tmp_path,
        engine_version="pdfTeX 3.14", shell_escape=True,
    )
    assert fp4 != fp3

    # Switching engines or updating a local font file changes the fingerprint.
    fp_bt1 = preamble_fingerprint(
        preamble, project_root=tmp_path, workdir=tmp_path,
        engine_version="BangTex 0.1.0", shell_escape=False, engine="bangtex",
    )
    assert fp_bt1 != fp3
    (tmp_path / "local.otf").write_bytes(b"font-v1")
    fp_bt2 = preamble_fingerprint(
        preamble, project_root=tmp_path, workdir=tmp_path,
        engine_version="BangTex 0.1.0", shell_escape=False, engine="bangtex",
    )
    assert fp_bt2 != fp_bt1
    (tmp_path / "local.otf").write_bytes(b"font-v2-modified")
    fp_bt3 = preamble_fingerprint(
        preamble, project_root=tmp_path, workdir=tmp_path,
        engine_version="BangTex 0.1.0", shell_escape=False, engine="bangtex",
    )
    assert fp_bt3 != fp_bt2


def test_write_body_shadow_preserves_exact_line_numbers_and_zero_synctex_shift(tmp_path):
    preamble = "\\documentclass{article}\n\\usepackage{amsmath}\n\\usepackage{graphicx}\n"
    body = "\\begin{document}\nLine five.\n\\include{ch1}\n\\end{document}\n"
    main = tmp_path / "main.tex"
    shadow = tmp_path / ".nexttex-preview-main.tex"
    main.write_text(preamble + body, encoding="utf-8")

    write_body_shadow(shadow, preamble, body, only=None)
    assert shadow.read_text(encoding="utf-8").splitlines() == [
        "", "", "", "\\begin{document}", "Line five.", "\\include{ch1}", "\\end{document}",
    ]
    assert synctex.shadow_shift(shadow, main) is None

    write_body_shadow(shadow, preamble, body, only="ch1")
    lines = shadow.read_text(encoding="utf-8").splitlines()
    assert lines[2] == "\\includeonly{ch1}"
    assert lines[3] == "\\begin{document}"
    assert lines[4] == "Line five."
    assert synctex.shadow_shift(shadow, main) is None


def test_is_format_load_failure_distinguishes_fmt_errors_from_user_tex_errors():
    assert is_format_load_failure("Fatal format file error; I'm stymied", 1) is True
    assert is_format_load_failure("", 1) is True
    assert is_format_load_failure("! Undefined control sequence.\nl.12 \\bogus", 1) is False
    assert is_format_load_failure("Fatal format file error", 0) is False


def test_write_shadow_handles_multiline_documentclass_options_and_crlf(tmp_path):
    main = tmp_path / "main.tex"
    main.write_bytes(
        b"\\documentclass[\r\n"
        b"  doctor, % comment with ] bracket\r\n"
        b"]{XJTU-thesis}\r\n"
        b"\\begin{document}\r\n"
        b"\\include{Main_Spine/c1}\r\n"
        b"\\end{document}\r\n"
    )
    paths = _paths(tmp_path)
    shadow = write_shadow(paths, "Main_Spine/c1")
    text = shadow.read_text(encoding="utf-8")
    assert "]{XJTU-thesis}\n\\includeonly{Main_Spine/c1}\n\\begin{document}" in text
    assert synctex.shadow_shift(shadow, main) == 4


def test_machine_build_limit_defaults_and_clamps():
    assert _machine_build_limit("", cpu_count=64) == 32
    assert _machine_build_limit("", cpu_count=1) == 1
    assert _machine_build_limit("48", cpu_count=64) == 48
    assert _machine_build_limit("999", cpu_count=64) == 64
    assert _machine_build_limit("invalid", cpu_count=16) == 8
    assert _machine_build_limit("0", cpu_count=16) == 8


@pytest.mark.asyncio
async def test_slow_full_build_enables_immediate_chapter_scoping_on_first_fast_edit(
    tmp_path, monkeypatch
):
    (tmp_path / "ch1.tex").write_text("\\section{One}\nHello.\n", encoding="utf-8")
    (tmp_path / "ch2.tex").write_text("\\section{Two}\nWorld.\n", encoding="utf-8")
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n\\include{ch1}\n\\include{ch2}\n\\end{document}\n",
        encoding="utf-8",
    )
    scheduler = CompileScheduler(_paths(tmp_path))
    scheduler._needs_full = False
    scheduler._full_fast_ms = None
    scheduler._full_ms = SCOPE_FULL_ABOVE_MS + 1000.0

    seen_args: list[list[str]] = []

    class Done:
        returncode = 0
        pid = 0

        async def wait(self):
            return 0

    async def fake_exec(*argv, **_):
        seen_args.append(list(argv))
        return Done()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    result = await scheduler.build(focus=tmp_path / "ch1.tex")
    assert result.scope == "ch1"
    assert "\\includeonly{ch1}" in scheduler.paths.shadow.read_text(encoding="utf-8")
    assert seen_args


@needs_pdflatex
def test_pdflatex_warms_uses_and_recovers_from_corrupt_preamble_fmt(tmp_path):
    (tmp_path / "ch1.tex").write_text("\\section{One}\nChapter one.\n", encoding="utf-8")
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\usepackage{amsmath}\n"
        "\\begin{document}\n"
        "Line four text.\n"
        "\\include{ch1}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    paths = _paths(tmp_path)
    scheduler = CompileScheduler(paths)

    async def run_flow():
        # 1. Full build succeeds and schedules background .fmt warming.
        first = await scheduler.build(force_full=True)
        assert first.outcome is Outcome.OK
        warmed = await scheduler.wait_preamble_warm()
        assert warmed is True
        assert scheduler._preamble_cache.fmt_file.is_file()

        # 2. Subsequent fast build uses the cached .fmt and keeps exact SyncTeX lines.
        second = await scheduler.build(force_full=False)
        assert second.outcome is Outcome.OK
        assert second.engine_pass == "fast"
        assert paths.shadow.exists()
        assert synctex.shadow_shift(paths.shadow, paths.main) is None

        # 3. Corrupting the cached .fmt triggers transparent fallback to plain pdflatex.
        scheduler._preamble_cache.fmt_file.write_bytes(b"corrupted-format-bytes")
        third = await scheduler.build(force_full=False)
        assert third.outcome is Outcome.OK
        assert not scheduler._preamble_cache.fmt_file.exists()

        # 4. Clean build clears cache directory cleanly.
        fourth = await scheduler.build(force_full=True, clean=True)
        assert fourth.outcome is Outcome.OK
        await scheduler.wait_preamble_warm()
        scheduler.cleanup()

    asyncio.run(run_flow())


@needs_pdflatex
def test_pdflatex_preamble_fmt_works_for_subfolder_document(tmp_path):
    sub = tmp_path / "paper"
    sub.mkdir()
    (sub / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\usepackage{amsmath}\n"
        "\\begin{document}\n"
        "Subfolder document.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    paths = _paths(tmp_path, "paper/main.tex")
    scheduler = CompileScheduler(paths)

    async def run_flow():
        first = await scheduler.build(force_full=True)
        assert first.outcome is Outcome.OK
        assert await scheduler.wait_preamble_warm() is True
        second = await scheduler.build(force_full=False)
        assert second.outcome is Outcome.OK
        scheduler.cleanup()

    asyncio.run(run_flow())


@pytest.mark.asyncio
async def test_preamble_cache_warm_configures_bangtex_plain_fmt_and_rejects_unsupported(
    tmp_path, monkeypatch
):
    cache = PreambleCache(tmp_path / "build", "main")
    preamble = "\\documentclass{article}\n\\usepackage{fontspec}\n"

    # Unsupported engines return False without launching a subprocess.
    assert await cache.warm(
        project_root=tmp_path, workdir=tmp_path, preamble=preamble,
        fingerprint="fp-xe", env={}, engine="xelatex",
    ) is False
    assert await cache.warm(
        project_root=tmp_path, workdir=tmp_path, preamble=preamble,
        fingerprint="fp-lua", env={}, engine="lualatex",
    ) is False

    captured: list[tuple[list[str], dict[str, str]]] = []

    class FakeProc:
        returncode = 0
        pid = 0

        async def wait(self):
            argv = captured[0][0]
            scratch = Path(next(a.split("=", 1)[1] for a in argv if a.startswith("-output-directory=")))
            (scratch / "main.fmt").write_bytes(b"plain-fmt-data")
            (scratch / "main.fls").write_text(f"INPUT {scratch / argv[-1]}\n")
            return 0

    async def fake_exec(*argv, env=None, **_):
        captured.append((list(argv), dict(env or {})))
        return FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(
        "nexttex.sandbox.wrap_command",
        lambda argv, *, env=None, **_: (list(argv), dict(env or {})),
    )

    ok = await cache.warm(
        project_root=tmp_path,
        workdir=tmp_path,
        preamble=preamble,
        fingerprint="fp-bt",
        env={"openin_any": "p"},
        engine="bangtex",
    )
    assert ok is True
    assert cache.ready("fp-bt") == "main_preamble"
    assert len(captured) == 1
    argv, env = captured[0]
    assert argv[0] == "bangtex"
    assert "-ini" in argv
    assert "&xelatex" in argv
    assert env["BANGTEX_PLAIN_FMT"] == "1"
    assert env["openin_any"] == "r"


@pytest.mark.skipif(shutil.which("bangtex") is None, reason="bangtex is needed")
def test_bangtex_warms_uses_and_recovers_from_corrupt_preamble_fmt(tmp_path):
    (tmp_path / "ch1.tex").write_text("\\section{One}\nChapter one.\n", encoding="utf-8")
    (tmp_path / "main.tex").write_text(
        "% !TeX program = xelatex\n"
        "\\documentclass{article}\n"
        "\\usepackage{fontspec}\n"
        "\\begin{document}\n"
        "Line five text.\n"
        "\\include{ch1}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    paths = _paths(tmp_path)
    scheduler = CompileScheduler(paths, engine_setting=lambda: "bangtex")

    async def run_flow():
        first = await scheduler.build(force_full=True)
        assert first.outcome is Outcome.OK
        assert first.engine == "bangtex"
        warmed = await scheduler.wait_preamble_warm()
        assert warmed is True
        assert scheduler._preamble_cache.fmt_file.is_file()
        assert scheduler._preamble_cache.fmt_file.read_bytes()[:2] != b"\x1f\x8b"

        second = await scheduler.build(force_full=False)
        assert second.outcome is Outcome.OK
        assert second.engine == "bangtex"
        assert second.engine_pass == "fast"
        assert synctex.shadow_shift(paths.shadow, paths.main) is None

        scheduler._preamble_cache.fmt_file.write_bytes(b"corrupted-format-bytes")
        third = await scheduler.build(force_full=False)
        assert third.outcome is Outcome.OK
        assert not scheduler._preamble_cache.fmt_file.exists()

        scheduler.cleanup()

    asyncio.run(run_flow())


def test_scoped_fast_pass_ignores_spurious_biblatex_stale_warning(tmp_path):
    from nexttex.latexlog import Diagnostic, ParsedLog

    scheduler = CompileScheduler(_paths(tmp_path))
    scheduler._needs_full = False
    scheduler._full_because.clear()
    scheduler._note_unresolved(ParsedLog(), full_pass=True, scope="full")

    # Omitted chapters/refsections in `\includeonly` make biblatex report stale;
    # that alone must not force a full rebuild on the next chapter edit.
    scheduler._note_unresolved(
        ParsedLog(bibliography_stale=True), full_pass=False, scope="Main_Spine/c1"
    )
    assert not scheduler.needs_full

    # Introducing an actually new undefined citation inside the chapter still
    # asks for a full build.
    scheduler._note_unresolved(
        ParsedLog(
            diagnostics=[
                Diagnostic("warning", "Citation 'newkey2026' on page 1 undefined")
            ],
            bibliography_stale=True,
        ),
        full_pass=False,
        scope="Main_Spine/c1",
    )
    assert scheduler.needs_full
    assert scheduler._full_because == ["unresolved keys changed"]


def test_unclosed_options_do_not_stall_the_service(tmp_path):
    import subprocess
    import sys

    (tmp_path / "main.tex").write_text("\\documentclass[\n" + "%" * 50000 + "\n{article}\n")
    subprocess.run([
        sys.executable, "-c",
        "from pathlib import Path; from nexttex.compile import ProjectPaths,write_shadow; "
        f"root = Path({str(tmp_path)!r}); paths=ProjectPaths(root,root/'main.tex',root/'build'); "
        "assert write_shadow(paths, 'one') == paths.main",
    ], timeout=4, check=True)


def test_cache_rejects_missing_or_incomplete_recorder_and_new_inputs(tmp_path):
    cache = PreambleCache(tmp_path / "build", "main")
    cache.cache_dir.mkdir(parents=True)
    entry = cache.cache_dir / "entry.tex"
    entry.touch()
    cache.fmt_file.touch()
    (tmp_path / "style.tex").write_text("first")
    before = cache._files(tmp_path)
    recorder = cache.cache_dir / "main.fls"
    with pytest.raises(FileNotFoundError):
        cache._metadata(tmp_path, tmp_path, entry, before, "fp")
    recorder.write_text("INPUT style.tex\n")
    with pytest.raises(ValueError):
        cache._metadata(tmp_path, tmp_path, entry, before, "fp")
    recorder.write_text(f"INPUT {entry}\nINPUT style.tex\n")
    cache.stamp_file.write_text(cache._metadata(tmp_path, tmp_path, entry, before, "fp"))
    assert cache.ready("fp") == "main_preamble"
    (tmp_path / "optional.tex").touch()
    assert cache.ready("fp") is None
    (tmp_path / "optional.tex").unlink()
    (tmp_path / "style.tex").write_text("other")
    assert cache.ready("fp") is None
    assert cache._metadata(tmp_path, tmp_path, entry, before, "fp") is None


@pytest.mark.parametrize("engine", ["pdflatex", "xelatex", "bangtex"])
@pytest.mark.asyncio
async def test_chapter_latexmk_uses_the_real_shadow(tmp_path, engine):
    if not all(shutil.which(p) for p in (engine, "pdftotext", "latexmk")):
        pytest.skip("TeX and Poppler required")
    import subprocess

    paths = _paths(tmp_path, "sub/main.tex")
    paths.workdir.mkdir()
    paths.main.write_text("\\documentclass{article}\n\\begin{document}\n"
                          "\\include{a}\n\\include{b}\n\\end{document}\n")
    (paths.workdir / "a.tex").write_text("Included")
    (paths.workdir / "b.tex").write_text("Excluded")
    (paths.workdir / "main_preview.tex").write_text("Wrong")
    scheduler = CompileScheduler(paths, engine_setting=lambda: engine)
    scheduler._full_ms = SCOPE_FULL_ABOVE_MS + 10
    result = await scheduler.build(focus=paths.workdir / "a.tex")
    assert result.scope == "a" and result.engine_pass == "full"
    assert result.exit_code == 0
    output = subprocess.check_output(["pdftotext", paths.pdf, "-"])
    assert b"Included" in output and b"Excluded" not in output
    assert paths.synctex.exists()
    scheduler.cleanup()


@pytest.mark.parametrize("engine", ["bangtex", "pdflatex"])
@pytest.mark.asyncio
async def test_cached_jobname_shadow_and_nested_style_input(tmp_path, engine):
    if not all(shutil.which(p) for p in (engine, "pdftotext", "latexmk")):
        pytest.skip("TeX and Poppler required")
    import subprocess

    paths = _paths(tmp_path)
    paths.main.write_text("\\documentclass{article}\n\\usepackage{local}\n"
                          "\\edef\\savedname{\\jobname}\n\\begin{document}\n"
                          "\\savedname: \\writer\n\\end{document}\n")
    (tmp_path / "local.sty").write_text("\\input{defs.tex}\n")
    defs = tmp_path / "defs.tex"
    defs.write_text("\\def\\writer{Alice}\n")
    (tmp_path / "main_preview.tex").write_text("\\documentclass{article}\\begin{document}Wrong\\end{document}")
    (tmp_path / paths.shadow.name).write_text("\\documentclass{article}\\begin{document}Collision\\end{document}")
    scheduler = CompileScheduler(paths, engine_setting=lambda: engine)
    assert (await scheduler.build(force_full=True)).exit_code == 0
    assert await scheduler.wait_preamble_warm()
    assert (await scheduler.build()).exit_code == 0
    assert paths.shadow.exists()
    assert b"main: Alice" in subprocess.check_output(["pdftotext", paths.pdf, "-"])
    defs.write_text("\\def\\writer{Bobby}\n")
    assert (await scheduler.build()).exit_code == 0
    assert b"main: Bobby" in subprocess.check_output(["pdftotext", paths.pdf, "-"])
    scheduler.cleanup()


@pytest.mark.asyncio
async def test_warm_waits_for_machine_slot_and_gives_priority_to_builds(tmp_path, monkeypatch):
    from nexttex import compile as compiler

    queue = compiler.BuildQueue(1)
    monkeypatch.setattr(compiler, "MACHINE_BUILDS", queue)
    events = []

    async def warm(**options):
        assert queue.active == 1
        events.append(options["fingerprint"])
        await asyncio.sleep(0)
        return True

    async def normal():
        async with queue.slot():
            events.append("normal")

    schedulers = [CompileScheduler(_paths(tmp_path / str(i))) for i in range(3)]
    async with queue.slot():
        for i, scheduler in enumerate(schedulers):
            monkeypatch.setattr(scheduler._preamble_cache, "warm", warm)
            scheduler._schedule_preamble_warm("preamble", str(i), {}, False)
        await asyncio.sleep(0)
        assert not events
        schedulers[-1].cleanup()
        task = asyncio.create_task(normal())
        await asyncio.sleep(0)
    await task
    await asyncio.gather(*(s.wait_preamble_warm() for s in schedulers))
    assert events == ["normal", "0", "1"]
    assert not queue.active and not queue.waiting


def test_citation_order_is_part_of_the_edit_fingerprint(tmp_path):
    scheduler = CompileScheduler(_paths(tmp_path))
    scheduler._needs_full = False
    scheduler._full_because.clear()
    scheduler.note_edit(tmp_path / "one.tex", r"\cite{b,a}", r"\cite{a,b}")
    assert scheduler.needs_full


@pytest.mark.asyncio
async def test_biber_reordered_chapter_settles_to_whole_document(tmp_path):
    import subprocess

    if not all(shutil.which(p) for p in ("biber", "latexmk", "pdflatex", "pdftotext", "kpsewhich")):
        pytest.skip("biblatex and Poppler required")
    if subprocess.run(["kpsewhich", "biblatex.sty"]).returncode:
        pytest.skip("biblatex required")
    paths = _paths(tmp_path)
    paths.main.write_text(
        "\\documentclass{article}\n\\usepackage[backend=biber,sorting=none]{biblatex}\n"
        "\\addbibresource{refs.bib}\n\\begin{document}\n"
        "\\include{one}\n\\include{two}\n\\printbibliography\n\\end{document}\n"
    )
    chapter = tmp_path / "one.tex"
    chapter.write_text("Alpha \\cite{alice}. Beta \\cite{bob}.\n")
    (tmp_path / "two.tex").write_text("Other chapter.\n")
    (tmp_path / "refs.bib").write_text(
        "@book{alice,author={Alice},title={First},year={2001}}\n"
        "@book{bob,author={Bob},title={Second},year={2002}}\n"
    )
    scheduler = CompileScheduler(paths)
    first = await scheduler.build(force_full=True)
    assert first.exit_code == 0
    await scheduler.wait_preamble_warm()
    scheduler._full_ms = SCOPE_FULL_ABOVE_MS + 100
    chapter.write_text("Beta \\cite{bob}. Alpha \\cite{alice}.\n")
    result = await scheduler.build(focus=chapter)
    assert result.scope == "one" and result.engine_pass == "fast"
    assert result.log.bibliography_stale and scheduler.needs_full
    assert (await scheduler.build(force_full=True)).exit_code == 0
    text = subprocess.check_output(["pdftotext", paths.pdf, "-"])
    assert b"Beta [1]" in text and b"Alpha [2]" in text
    scheduler.cleanup()
