"""Which engine a document is built with.

pdflatex was the only engine for a long time, hardcoded in both argv
builders.  A paper in a non-Latin script or one whose venue hands out a
font needs fontspec, and fontspec needs XeTeX or LuaTeX, so a document can
now say which engine it wants: the `% !TeX program` line every other
editor honours, then the project's `engine` key, then pdflatex.
"""

import asyncio
import os
import shutil
from pathlib import Path

import pytest

from nexttex.compile import (
    ENGINES,
    CompileScheduler,
    Outcome,
    ProjectPaths,
    engine_for,
    engine_in,
)
from nexttex.project import ProjectConfig


def paths_in(tmp_path: Path) -> ProjectPaths:
    return ProjectPaths(
        root=tmp_path, main=tmp_path / "main.tex", build_dir=tmp_path / "build"
    )


# -- reading the choice --------------------------------------------------

@pytest.mark.parametrize("line,expected", [
    ("% !TeX program = xelatex", "xelatex"),
    ("%!TEX program=lualatex", "lualatex"),
    ("% !TeX TS-program = XeLaTeX", "xelatex"),
    ("%  ! TeX  program  =  pdflatex", "pdflatex"),
    ("% !TeX program = bangtex", "bangtex"),
    ("% !TeX TS-program = BangTex", "bangtex"),
    ("% !TeX program = typst", ""),
    ("% !TeX root = main.tex", ""),
    ("", ""),
])
def test_the_magic_comment_is_read_in_every_spelling_editors_use(line, expected):
    assert engine_in(line + "\n\\documentclass{article}\n") == expected


def test_a_magic_comment_deep_in_the_file_does_not_count():
    """The first lines are where every editor looks, and where a writer
    puts it on purpose; a line quoted in a comment forty lines down is
    somebody's note, not a choice."""
    text = "\\documentclass{article}\n" + "% filler\n" * 30 + "% !TeX program = xelatex\n"
    assert engine_in(text) == ""


def test_the_comment_wins_over_the_setting_and_the_setting_over_the_default():
    assert engine_for("% !TeX program = lualatex\n", "xelatex") == "lualatex"
    assert engine_for("\\documentclass{article}\n", "xelatex") == "xelatex"
    assert engine_for("\\documentclass{article}\n", "") == "pdflatex"
    # A setting that names nothing NextTex runs is the default, not an error.
    assert engine_for("\\documentclass{article}\n", "typst") == "pdflatex"


def test_chinese_default_and_explicit_overrides():
    assert engine_for(r"\documentclass[UTF8]{ctexart}") == "xelatex"
    assert engine_for(r"\usepackage{amsmath, xeCJK, graphicx}") == "xelatex"
    assert engine_for(r"% \documentclass{ctexbook}") == "pdflatex"
    assert engine_for(r"\documentclass{ctexrep}", "lualatex") == "lualatex"
    assert engine_for(r"\documentclass{ctexart}", "bangtex") == "bangtex"
    assert engine_for(r"\documentclass{article}", "bangtex") == "bangtex"
    # BangTex is a drop-in XeLaTeX replacement, so an explicit BangTex setting
    # overrides `% !TeX program = xelatex`, while non-XeLaTeX magic comments win.
    assert engine_for("% !TeX program = xelatex\n\\documentclass{article}\n", "bangtex") == "bangtex"
    assert engine_for("% !TeX program = lualatex\n\\documentclass{article}\n", "bangtex") == "lualatex"
    assert engine_for("% !TeX program = pdflatex\n\\documentclass{article}\n", "bangtex") == "pdflatex"


def test_local_class_loading_ctex_or_xecjk_selects_xelatex(tmp_path):
    (tmp_path / "thesis.cls").write_text(
        "\\NeedsTeXFormat{LaTeX2e}\n"
        "\\LoadClass[UTF8]{ctexbook}\n",
        encoding="utf-8",
    )
    main = "\\documentclass[doctor]{thesis}\n\\begin{document}\nHi\n\\end{document}\n"
    assert engine_for(main, "", tmp_path) == "xelatex"
    # An explicit engine setting or magic comment still overrides auto-detection.
    assert engine_for(main, "lualatex", tmp_path) == "lualatex"
    assert engine_for("% !TeX program = pdflatex\n" + main, "", tmp_path) == "pdflatex"


def test_local_class_in_subfolder_and_path_traversal_guard(tmp_path):
    outside = tmp_path / "outside"
    project = tmp_path / "project"
    sub = project / "paper"
    outside.mkdir()
    sub.mkdir(parents=True)
    (outside / "secret.cls").write_text("\\RequirePackage{xeCJK}\n", encoding="utf-8")
    (sub / "local-cjk.cls").write_text("\\RequirePackage{xeCJK}\n", encoding="utf-8")

    # Never reads classes outside project_root.
    assert engine_for("\\documentclass{../outside/secret}\n", "", project) == "pdflatex"
    # Finds a local class beside a subfolder document inside project_root.
    assert engine_for("\\documentclass{local-cjk}\n", "", project, workdir=sub) == "xelatex"
    # Plain non-CJK local class stays on pdflatex.
    (project / "plain.cls").write_text("\\LoadClass{article}\n", encoding="utf-8")
    assert engine_for("\\documentclass{plain}\n", "", project) == "pdflatex"


# -- the command lines ----------------------------------------------------

@pytest.mark.parametrize("engine,mode,command", [
    ("pdflatex", "-pdf", "-pdflatex"),
    ("xelatex", "-pdfxe", "-pdfxelatex"),
    ("lualatex", "-pdflua", "-pdflualatex"),
    ("bangtex", "-pdfxe", "-pdfxelatex"),
])
def test_the_full_pass_names_the_engine_twice_the_way_latexmk_wants(tmp_path, engine, mode, command):
    """latexmk 4.88: a mode switch picks the engine and an option says how
    to run it, and the inner flags, synctex included, are the same for all
    three."""
    argv = CompileScheduler(paths_in(tmp_path)).full_argv(tmp_path / "main.tex", engine)
    assert argv[:2] == ["latexmk", mode]
    inner = [a for a in argv if a.startswith(f"{command}=")]
    assert inner == [
        f"{command}={engine} -synctex=1 -interaction=nonstopmode -file-line-error %O %S"
    ]
    assert not any(a.startswith("-pdflatex=") for a in argv if command != "-pdflatex")
    assert "-e" in argv
    e_idx = argv.index("-e")
    assert "$hash_calc_ignore_pattern{'xml'}" in argv[e_idx + 1]


@pytest.mark.parametrize("engine", ENGINES)
def test_the_fast_pass_is_one_run_of_the_chosen_engine(tmp_path, engine):
    argv = CompileScheduler(paths_in(tmp_path)).fast_argv(tmp_path / "main.tex", engine)
    assert argv[0] == engine
    assert "-synctex=1" in argv


def test_the_engine_is_asked_for_at_each_build_not_copied_at_construction(tmp_path):
    """The settings card changes the project's config in place; the
    scheduler reads it through a callable so the next build sees the
    change without a restart."""
    config = ProjectConfig(engine="")
    build = CompileScheduler(paths_in(tmp_path), engine_setting=lambda: config.engine)
    assert engine_for("", build.engine_setting()) == "pdflatex"
    config.engine = "lualatex"
    assert engine_for("", build.engine_setting()) == "lualatex"


# -- the project's key ------------------------------------------------------

def test_the_engine_key_round_trips_through_the_toml(tmp_path):
    config = ProjectConfig(name="T", engine="xelatex")
    config.save(tmp_path)
    text = (tmp_path / "nexttex.toml").read_text(encoding="utf-8")
    assert 'engine = "xelatex"' in text
    assert ProjectConfig.load(tmp_path).engine == "xelatex"


def test_no_engine_key_is_written_for_the_default(tmp_path):
    ProjectConfig(name="T").save(tmp_path)
    assert "engine" not in (tmp_path / "nexttex.toml").read_text(encoding="utf-8")


def test_an_engine_nextTex_does_not_run_is_read_as_the_default(tmp_path):
    """A malformed value must not make the project unopenable, and a value
    from an editor with more engines than this one is not malformed."""
    (tmp_path / "nexttex.toml").write_text(
        '[project]\nname = "T"\nengine = "Typst"\n', encoding="utf-8"
    )
    assert ProjectConfig.load(tmp_path).engine == ""


# -- a real build ----------------------------------------------------------

needs_xelatex = pytest.mark.skipif(
    shutil.which("xelatex") is None, reason="xelatex is needed"
)


def fontspec_project(root: Path, first_line: str = "") -> ProjectPaths:
    (root / "main.tex").write_text(
        (first_line + "\n" if first_line else "")
        + "\\documentclass{article}\n"
        "\\usepackage{fontspec}\n"
        "\\begin{document}\n"
        "Hello.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    return paths_in(root)


@needs_xelatex
def test_a_fontspec_document_builds_under_xelatex_when_its_first_line_asks(tmp_path):
    paths = fontspec_project(tmp_path, "% !TeX program = xelatex")
    result = asyncio.run(CompileScheduler(paths).build())
    assert result.engine == "xelatex"
    assert result.outcome is Outcome.OK, result.log.raw_tail if result.log else result
    assert paths.pdf.exists()
    assert result.as_dict()["engine"] == "xelatex"


def _minimal_pdf_bytes() -> bytes:
    """Build a valid single-page PDF suitable for \\includegraphics."""
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 72 72] /Resources << >> /Contents 4 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Length 0 >>\nstream\n\nendstream\nendobj\n",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(buf)


@pytest.mark.skipif(shutil.which("bangtex") is None, reason="bangtex is needed")
def test_bangtex_builds_fontspec_and_fast_pass_with_synctex(tmp_path):
    paths = fontspec_project(tmp_path)
    scheduler = CompileScheduler(paths, engine_setting=lambda: "bangtex")
    full = asyncio.run(scheduler.build())
    assert full.engine == "bangtex"
    assert full.outcome is Outcome.OK, full.log.raw_tail if full.log else full
    assert "BangTex" in full.engine_version
    assert paths.pdf.exists()
    assert paths.synctex.exists()

    # Follow-up fast pass runs bangtex directly and produces a fresh PDF + SyncTeX.
    fast = asyncio.run(scheduler.build())
    assert fast.engine == "bangtex"
    assert fast.engine_pass == "fast"
    assert fast.outcome is Outcome.OK, fast.log.raw_tail if fast.log else fast
    assert paths.pdf.exists()
    assert paths.synctex.exists()


@pytest.mark.skipif(
    shutil.which("bangtex") is None or os.name != "posix",
    reason="bangtex on POSIX is needed",
)
def test_bangtex_resolves_casefold_graphics_and_output_directory_listings(tmp_path):
    """Regression test for BangTex Kpathsea texmf_casefold_search and
    Web2C -output-directory lookup in \\filesize/listings across full and
    fast passes."""
    vi_dir = tmp_path / "Materials" / "VI"
    vi_dir.mkdir(parents=True)
    (vi_dir / "xjtu.pdf").write_bytes(_minimal_pdf_bytes())

    codes_dir = tmp_path / "Codes"
    codes_dir.mkdir()
    (codes_dir / "PSO.m").write_text("function y = pso(x)\n", encoding="utf-8")

    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\usepackage{graphicx}\n"
        "\\usepackage{listings}\n"
        "\\newwrite\\lstout\n"
        "\\begin{document}\n"
        "\\includegraphics{Materials/VI/XJTU.pdf}\n"
        "\\lstinputlisting{./Codes/pso.m}\n"
        "\\immediate\\openout\\lstout=\\jobname.listing\n"
        "\\immediate\\write\\lstout{z = 42}\n"
        "\\immediate\\closeout\\lstout\n"
        "\\lstinputlisting{\\jobname.listing}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )

    paths = paths_in(tmp_path)
    scheduler = CompileScheduler(paths, engine_setting=lambda: "bangtex")

    full = asyncio.run(scheduler.build())
    assert full.engine == "bangtex"
    assert full.engine_pass == "full"
    assert full.outcome is Outcome.OK, full.log.raw_tail if full.log else full
    assert paths.pdf.exists()
    assert paths.synctex.exists()

    fast = asyncio.run(scheduler.build())
    assert fast.engine == "bangtex"
    assert fast.engine_pass == "fast"
    assert fast.outcome is Outcome.OK, fast.log.raw_tail if fast.log else fast
    assert paths.pdf.exists()
    assert paths.synctex.exists()


def test_bangtex_uses_restricted_openin_any_and_reports_missing_binary(tmp_path, monkeypatch):
    from nexttex import compile as build_module

    paths = fontspec_project(tmp_path)
    seen_env: list[dict[str, str]] = []

    class Failed:
        returncode = 12
        pid = 0

        async def wait(self):
            return 12

    async def fake_exec(*_argv, **kwargs):
        seen_env.append(dict(kwargs.get("env") or {}))
        return Failed()

    real_which = shutil.which
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(
        build_module.shutil,
        "which",
        lambda name, path=None: None if name == "bangtex" else real_which(name, path=path),
    )

    scheduler = CompileScheduler(paths, engine_setting=lambda: "bangtex")
    result = asyncio.run(scheduler.build())
    assert seen_env and seen_env[-1].get("openin_any") == "r"
    assert result.outcome is Outcome.NO_ENGINE
    assert result.engine == "bangtex"


@pytest.mark.skipif(shutil.which("pdflatex") is None, reason="pdflatex is needed")
def test_the_same_document_under_pdflatex_is_explained_not_just_failed(tmp_path):
    """The drawer's rule keys on fontspec's own message, taken from a real
    log rather than typed."""
    from nexttex.explain import explain

    paths = fontspec_project(tmp_path)
    result = asyncio.run(CompileScheduler(paths).build())
    assert result.engine == "pdflatex"
    assert result.outcome is Outcome.ERRORS
    messages = [d.message for d in result.log.errors]
    found = [explain(m) for m in messages]
    assert any(f and f["title"] == "This package needs xelatex or lualatex" for f in found), messages


def test_changing_the_engine_makes_the_next_build_a_full_one(tmp_path, monkeypatch):
    """The `.aux` files of one engine are not the other's; a fast pass
    over them can leave stale numbers, so the switch is a full pass."""
    paths = fontspec_project(tmp_path)
    config = ProjectConfig(engine="pdflatex")
    build = CompileScheduler(paths, engine_setting=lambda: config.engine)
    seen: list[list[str]] = []

    class Done:
        returncode = 0
        pid = 0

        async def wait(self):
            return 0

    async def fake_exec(*argv, **_):
        args = list(argv)
        if args and args[0].endswith("bwrap") and "--" in args:
            args = args[args.index("--") + 1:]
        seen.append(args)
        return Done()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    asyncio.run(build.build())          # the first build is always full
    build._needs_full = False
    asyncio.run(build.build())
    assert seen[-1][0] == "pdflatex", "a quiet second build is a fast pass"
    config.engine = "xelatex"
    asyncio.run(build.build())
    assert seen[-1][0] == "latexmk" and "-pdfxe" in seen[-1]


# -- the engine's version ---------------------------------------------------

def test_the_engines_version_is_asked_once_per_process_and_rides_on_every_result(tmp_path, monkeypatch):
    from nexttex import compile as build_module

    calls: list[list[str]] = []

    class Out:
        stdout = "pdfTeX 3.141592653-2.6-1.40.29 (TeX Live 2026)\nkpathsea version 6.4.2\n"
        stderr = ""

    def fake_run(argv, **_):
        calls.append(list(argv))
        return Out()

    monkeypatch.setattr(build_module, "_VERSIONS", {})
    monkeypatch.setattr(build_module.subprocess, "run", fake_run)
    assert build_module.engine_version("pdflatex") == "pdfTeX 3.141592653-2.6-1.40.29 (TeX Live 2026)"
    assert build_module.engine_version("pdflatex").startswith("pdfTeX")
    assert calls == [["pdflatex", "--version"]]

    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}x\\end{document}\n", encoding="utf-8"
    )

    class Done:
        returncode = 0
        pid = 0

        async def wait(self):
            return 0

    async def fake_exec(*argv, **_):
        return Done()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    build = CompileScheduler(paths_in(tmp_path))
    result = asyncio.run(build.build())
    assert result.as_dict()["engineVersion"] == "pdfTeX 3.141592653-2.6-1.40.29 (TeX Live 2026)"
    asyncio.run(build.build())
    assert len(calls) == 1, "a second build must not spawn a second --version"


def test_an_engine_that_cannot_be_run_has_no_version_and_no_error(monkeypatch):
    from nexttex import compile as build_module

    monkeypatch.setattr(build_module, "_VERSIONS", {})
    assert build_module.engine_version("no-such-engine-here") == ""


def test_a_build_superseded_while_it_ran_is_cancelled_whatever_its_engine_returned(tmp_path, monkeypatch):
    """latexmk traps the signal a superseding build sends and can exit with
    a code of its own after killing its engine mid-run, so a superseded
    full pass was reported as finished: it cleared the mark that asked for
    a full pass and left a torn .aux for the next fast pass to typeset
    against, which is how a fast pass right after a whole build found
    every citation undefined."""
    from nexttex import compile as build_module

    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}x\\end{document}\n", encoding="utf-8"
    )
    build = CompileScheduler(paths_in(tmp_path))

    class Trapped:
        returncode = 0
        pid = 0

        async def wait(self):
            # A newer build arrives while this one runs.
            build._generation += 1
            return 0

    async def fake_exec(*argv, **_):
        return Trapped()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(build_module, "_VERSIONS", {"pdflatex": "pdfTeX"})
    assert build._needs_full is True
    result = asyncio.run(build.build())
    assert result.outcome is build_module.Outcome.CANCELLED
    assert build._needs_full is True, "a killed full pass must not count as one"



def test_a_build_the_session_cancels_before_it_queues_is_cancelled(tmp_path, monkeypatch):
    """The session stops the build in flight before it queues, and the
    newer build only takes a generation once the queue lets it in.  A pass
    stopped in that gap whose latexmk exited with a code of its own came
    back "ok", with no errors and the last good PDF put back, which the
    preview showed as "This build stopped" with nowhere named; and its torn
    `.aux` stayed, so every build after it cleaned and began again."""
    from nexttex import compile as build_module

    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}x\\end{document}\n", encoding="utf-8"
    )
    paths = paths_in(tmp_path)
    paths.build_dir.mkdir(parents=True)
    aux = paths.build_dir / "main.aux"
    aux.write_text("\\relax\n", encoding="utf-8")
    build = CompileScheduler(paths)
    for name in ("end_tree", "descendants"):
        monkeypatch.setattr(build_module, name, lambda *_, **__: [])

    async def gone(_pids, timeout=3.0):
        return None

    monkeypatch.setattr(build_module, "_outlived", gone)

    class Trapped:
        returncode = None
        pid = 999_999_999
        waited = False

        async def wait(self):
            if not self.waited:
                self.waited = True
                # Halfway through a line when the signal lands.
                aux.write_text("\\relax\n\\newlabel{a}{{1}{", encoding="utf-8")
                # A newer build stops this one, and has no generation yet.
                await build.cancel()
            self.returncode = 0
            return 0

    async def fake_exec(*argv, **_):
        return Trapped()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(build_module, "_VERSIONS", {"pdflatex": "pdfTeX"})
    assert build._needs_full is True
    result = asyncio.run(build.build())
    assert result.outcome is build_module.Outcome.CANCELLED
    assert build._needs_full is True, "a stopped full pass must not count as one"
    assert aux.read_text(encoding="utf-8") == "\\relax\n", "the torn .aux is put back"
