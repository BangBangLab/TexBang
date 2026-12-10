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
