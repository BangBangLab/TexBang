"""The three things the dissertation surfaced on its first real day.

All three were invisible against a one-file example project, which is why
they shipped: a `main.tex` that inputs nothing cannot be mis-attributed, a
document that builds in one second never makes you want to stop it
building, and a project with no warnings has none to be distracted by.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess

import pytest

from nexttex.config import ensure_tex_on_path
from server import main as server_main

# The TeX tree is not on the default PATH here any more than it is for the
# app, and chktex lives in it.  Put it there before deciding to skip, or
# these tests skip on the one machine they were written for.
ensure_tex_on_path()

chktex = pytest.mark.skipif(
    shutil.which("chktex") is None, reason="chktex is not installed here"
)

MAIN = """\\documentclass{article}
\\begin{document}
%% ======== a comment banner, and nothing else on this line ========
\\input{chapters/one}
\\end{document}
"""

# A space before a \label, which chktex objects to, on line 3 of the chapter
# -- which is the banner comment's line in main.tex.  That coincidence is
# the whole bug: the finding was reported against main.tex at the chapter's
# own line number, and landed on a comment, where chktex never looks.
#
# Deliberately a warning the project's own .chktexrc leaves switched on;
# most of the obvious ones (straight quotes, for instance) are silenced
# there, and a fixture built on a silenced warning tests nothing.
CHAPTER = """Some prose.
More prose.
A line with \\label{a } in it.
"""


def with_chapter(client, project_dir, project):
    (project_dir / "main.tex").write_text(MAIN, encoding="utf-8")
    (project_dir / "chapters").mkdir(exist_ok=True)
    (project_dir / "chapters" / "one.tex").write_text(CHAPTER, encoding="utf-8")
    return project["id"]


@chktex
def test_chktex_only_reports_the_file_that_was_asked_about(
    client, project_dir, opened
):
    """The negative half is the one that matters.

    A test that only checked the chapter's warning is found would pass
    against the broken code too -- it found the warning, it just filed it
    under the wrong document.
    """
    project_id = with_chapter(client, project_dir, opened)

    main = client.get(f"/api/projects/{project_id}/lint", params={"path": "main.tex"})
    assert main.status_code == 200, main.text
    assert main.json()["diagnostics"] == [], (
        "main.tex has no problems of its own; every finding here belongs to "
        "a file it inputs"
    )

    chapter = client.get(
        f"/api/projects/{project_id}/lint", params={"path": "chapters/one.tex"}
    )
    found = chapter.json()["diagnostics"]
    assert found, "the chapter's own warning should be reported when it is open"
    assert {item["file"] for item in found} == {"chapters/one.tex"}
    assert all(item["line"] == 3 for item in found), found


@chktex
def test_a_lint_warning_arrives_with_its_english(client, project_dir, opened):
    # The number chktex prints was parsed and discarded, so the drawer
    # showed chktex's own wording and nothing else, while a LaTeX error in
    # the same list came with a title, an explanation and a fix.
    project_id = with_chapter(client, project_dir, opened)
    chapter = client.get(
        f"/api/projects/{project_id}/lint", params={"path": "chapters/one.tex"}
    )
    found = chapter.json()["diagnostics"]
    explained = [item for item in found if item.get("explain")]
    assert explained, f"no warning came with an explanation: {found}"
    said = explained[0]["explain"]
    assert set(said) == {"title", "detail", "fix"}
    assert said["title"] and said["detail"] and said["fix"]


@chktex
def test_chktex_is_told_not_to_follow_inputs(client, project_dir, opened):
    """Belt and braces, and this is the belt.

    Verified against the tool rather than assumed: `-I0` is what makes the
    common case right, and `%f` is only the guard that catches it if this
    flag ever goes away.
    """
    project_id = with_chapter(client, project_dir, opened)
    without = subprocess.run(
        ["chktex", "-q", "-f", "%f:%l\n", "main.tex"],
        cwd=project_dir, capture_output=True, text=True,
    ).stdout
    with_flag = subprocess.run(
        ["chktex", "-q", "-I0", "-f", "%f:%l\n", "main.tex"],
        cwd=project_dir, capture_output=True, text=True,
    ).stdout
    assert without.strip(), "the fixture should produce a finding somewhere"
    assert not with_flag.strip()
    _ = project_id


def test_the_three_switches_round_trip(client, project_dir, opened):
    project_id = opened["id"]
    response = client.post(
        f"/api/projects/{project_id}/settings",
        json={"autocompile": False, "markWarnings": True},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        # The project's name rides along, so a rename reaches the window.
        "name": opened["name"],
        # Every previewed document, and the one in front.  A project that
        # has not asked for a second one still reports the one it has.
        "previews": ["main.tex"],
        "visible": "main.tex",
        "autocompile": False,
        "markErrors": True,
        "markWarnings": True,
        "engine": "",
        "shellEscape": "off",
        # The submission check's two venue facts ride on the same payload.
        "pageLimit": 0,
        "blind": False,
        "pdfa": False,
        "language": "",
        "wordLimits": {},
        "keepAllVersions": False,
        "notShared": [],
        "notSharedDefaults": True,
        "hiddenWarnings": {},
    }

    # Written, not just held in memory.  `save()` writes its optional fields
    # only when they are truthy, which is right for a string and wrong for a
    # switch: `autocompile = false` used to be dropped on every save.
    written = (project_dir / "nexttex.toml").read_text(encoding="utf-8")
    assert "autocompile = false" in written
    assert "mark_warnings = true" in written

    # And they come back with the project.
    reopened = client.post(f"/api/projects/{project_id}/open").json()
    assert reopened["autocompile"] is False
    assert reopened["markWarnings"] is True


def test_a_partial_update_leaves_the_others_alone(client, opened):
    project_id = opened["id"]
    client.post(f"/api/projects/{project_id}/settings", json={"markErrors": False})
    body = client.post(
        f"/api/projects/{project_id}/settings", json={"autocompile": False}
    ).json()
    assert body["markErrors"] is False
    assert body["autocompile"] is False


def test_the_engine_is_chosen_on_the_card_and_travels_with_the_project(
    client, project_dir, opened
):
    """One of the three engines, or "" for the default; written into the
    project's own toml so a co-author's machine builds it the same way."""
    project_id = opened["id"]
    body = client.post(
        f"/api/projects/{project_id}/settings", json={"engine": "xelatex"}
    ).json()
    assert body["engine"] == "xelatex"
    written = (project_dir / "nexttex.toml").read_text(encoding="utf-8")
    assert 'engine = "xelatex"' in written
    assert client.post(f"/api/projects/{project_id}/open").json()["engine"] == "xelatex"
    # BangTex round-trips the same way.
    body = client.post(
        f"/api/projects/{project_id}/settings", json={"engine": "bangtex"}
    ).json()
    assert body["engine"] == "bangtex"
    assert 'engine = "bangtex"' in (project_dir / "nexttex.toml").read_text(encoding="utf-8")
    assert client.post(f"/api/projects/{project_id}/open").json()["engine"] == "bangtex"
    # Back to the default: the key leaves the file rather than saying "".
    body = client.post(f"/api/projects/{project_id}/settings", json={"engine": ""}).json()
    assert body["engine"] == ""
    assert "engine" not in (project_dir / "nexttex.toml").read_text(encoding="utf-8")


@pytest.mark.parametrize("bad", ["typst", "XELATEX", "xelatex; rm -rf /", "../x"])
def test_an_engine_nextTex_does_not_run_is_refused_not_written(client, project_dir, opened, bad):
    project_id = opened["id"]
    response = client.post(f"/api/projects/{project_id}/settings", json={"engine": bad})
    assert response.status_code == 400, response.text
    toml = project_dir / "nexttex.toml"
    assert not toml.exists() or "engine" not in toml.read_text(encoding="utf-8")


def test_nothing_is_scheduled_when_compiling_as_you_type_is_off(client, opened):
    """Gated in the scheduler rather than in the editor.

    Only two of the many callers are the writer's own keystrokes; the rest
    are the agent's edits, uploads, restores and template loads, and a
    switch that let those keep building would not be the switch it says it
    is.
    """
    session = server_main.SESSIONS[opened["id"]]

    async def schedule(on: bool):
        # The debounce is per document now -- a project can have several
        # previewed, and each waits on its own timer.
        session.project.config.autocompile = on
        for state in session.documents.values():
            state.debounce = None
        session.schedule_compile()
        await asyncio.sleep(0)
        pending = [
            state for state in session.documents.values()
            if state.debounce is not None and not state.debounce.done()
        ]
        for state in pending:
            state.debounce.cancel()
        return bool(pending)

    assert asyncio.run(schedule(False)) is False
    assert asyncio.run(schedule(True)) is True


def test_the_raw_log_can_be_read_without_leaving_the_drawer(client, opened, tmp_path):
    """R-094. `build/` is excluded from the file tree, deliberately, so the
    full latexmk log was unreachable from the app entirely: no route, and
    no way to open the file.

    Section 7 of the design document rejects a bottom console with
    Problems, Output and Terminal tabs, so the log goes inside the row it
    belongs to rather than into a panel of its own.
    """
    session = server_main.SESSIONS[opened["id"]]
    session.paths.build_dir.mkdir(parents=True, exist_ok=True)
    session.paths.log.write_text("This is pdfTeX\n! Undefined control sequence.\n",
                                 encoding="utf-8")

    answer = client.get(f"/api/projects/{opened['id']}/log")
    assert answer.status_code == 200, answer.text
    assert "Undefined control sequence" in answer.json()["text"]
    # Which TeX wrote it rides beside the text, from the build that wrote
    # it; nothing has built here, so the fields are present and empty.
    assert answer.json()["engine"] == ""
    assert answer.json()["engineVersion"] == ""


def test_a_log_that_is_not_there_is_not_an_error(client, opened):
    """A project that has never built has no log, and saying so is the
    answer rather than a 404 the drawer would have to translate."""
    session = server_main.SESSIONS[opened["id"]]
    if session.paths.log.exists():
        session.paths.log.unlink()
    answer = client.get(f"/api/projects/{opened['id']}/log")
    assert answer.status_code == 200
    assert answer.json()["text"] == ""


def test_a_document_nobody_has_is_refused(client, opened):
    answer = client.get(f"/api/projects/{opened['id']}/log?document=../../etc/passwd")
    assert answer.status_code in (400, 403, 404)


@pytest.mark.skipif(not shutil.which("texcount"), reason="texcount is not installed")
def test_a_range_of_lines_is_counted_by_the_same_counter(client, opened):
    """R-100. A selection and a section are counted by texcount over the
    lines they cover, not by a regular expression in the browser.

    A second counter that disagrees with this one by a few percent on the
    same prose is worse than no second scope: the writer has no way to tell
    which of the two numbers is the one their supervisor will get.
    """
    session = server_main.SESSIONS[opened["id"]]
    target = session.project.root / "counted.tex"
    target.write_text(
        "\\section{One}\nAlpha beta gamma delta.\n"
        "\\section{Two}\nEpsilon zeta.\n",
        encoding="utf-8",
    )

    whole = client.get(
        f"/api/projects/{opened['id']}/words?path=counted.tex&scope=file"
    ).json()
    part = client.get(
        f"/api/projects/{opened['id']}/words?path=counted.tex&scope=selection"
        "&first=1&last=2"
    ).json()
    assert whole["words"] is not None and part["words"] is not None
    assert 0 < part["words"] < whole["words"]

    # And the temporary file it counts is not left behind, nor anywhere a
    # writer or a collaborator could see it.
    assert not list(session.project.build_dir.glob(".words-*"))
    assert not list(session.project.root.glob(".words-*"))


def test_a_count_of_unchanged_files_is_answered_without_texcount(
    client, opened, tmp_path, monkeypatch,
):
    """The browser asks for a count after every build and whenever the
    caret crosses a heading, and each ask was a texcount process; over a
    thesis that is seconds. An answer is kept while the files it read are
    unchanged. A stand-in texcount records each run."""
    import os
    import stat

    runs = tmp_path / "runs.txt"
    fake = tmp_path / "bin" / "texcount"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\necho run >> {runs}\necho 42\n", encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    from server.routers import build as build_router

    monkeypatch.setattr(build_router, "_texcount", lambda: str(fake))

    session = server_main.SESSIONS[opened["id"]]
    target = session.project.root / "counted.tex"
    target.write_text("Alpha beta.\n", encoding="utf-8")
    base = f"/api/projects/{opened['id']}/words"
    count = lambda: len(runs.read_text().splitlines()) if runs.exists() else 0

    for _ in range(3):
        assert client.get(f"{base}?path=counted.tex&scope=file").json()["words"] == 42
    assert count() == 1
    for _ in range(2):
        client.get(f"{base}?path=counted.tex&scope=selection&first=1&last=1")
    assert count() == 2
    for _ in range(2):
        assert client.get(f"{base}?scope=document").json()["words"] == 42
    assert count() == 3

    # A file it read changes, and the next ask counts again.
    target.write_text("Alpha beta gamma.\n", encoding="utf-8")
    later = target.stat().st_mtime_ns + 10**9
    os.utime(target, ns=(later, later))
    client.get(f"{base}?path=counted.tex&scope=file")
    assert count() == 4
    main = session.project.root / "main.tex"
    main.write_text(main.read_text() + "\n% more\n", encoding="utf-8")
    later = main.stat().st_mtime_ns + 10**9
    os.utime(main, ns=(later, later))
    client.get(f"{base}?scope=document")
    assert count() == 5


def test_word_limits_are_kept_with_the_project(client, project_dir, opened):
    """The Sections drawer sends the whole table; it is written under
    `[project.limits]`, comes back with the project, and a table holding
    anything but titles and whole numbers is refused whole, since it goes
    into a file the project carries to other machines."""
    project_id = opened["id"]
    limits = {"Abstract": 250, 'A "quoted" title': 1200}
    response = client.post(
        f"/api/projects/{project_id}/settings", json={"wordLimits": limits},
    )
    assert response.status_code == 200, response.text
    assert response.json()["wordLimits"] == limits
    written = (project_dir / "nexttex.toml").read_text(encoding="utf-8")
    assert "[project.limits]" in written and '"Abstract" = 250' in written
    reopened = client.post(f"/api/projects/{project_id}/open").json()
    assert reopened["wordLimits"] == limits

    for bad in ({"Abstract": 0}, {"Abstract": "250"}, {"": 10}, {"Abstract": True}, {"x" * 400: 5}):
        refused = client.post(
            f"/api/projects/{project_id}/settings", json={"wordLimits": bad},
        )
        assert refused.status_code == 400, bad
    assert client.post(f"/api/projects/{project_id}/open").json()["wordLimits"] == limits

    cleared = client.post(f"/api/projects/{project_id}/settings", json={"wordLimits": {}})
    assert cleared.json()["wordLimits"] == {}
    assert "limits" not in (project_dir / "nexttex.toml").read_text(encoding="utf-8")


def test_keeping_every_version_is_a_project_setting(client, project_dir, opened):
    """The History drawer's switch: written into `nexttex.toml`, reported
    back, and read by the project's history at once."""
    project_id = opened["id"]
    assert client.post(f"/api/projects/{project_id}/open").json()["keepAllVersions"] is False
    body = client.post(
        f"/api/projects/{project_id}/settings", json={"keepAllVersions": True},
    ).json()
    assert body["keepAllVersions"] is True
    assert "keep_all_versions = true" in (project_dir / "nexttex.toml").read_text(encoding="utf-8")
    assert server_main.session_for(project_id).history.keep_all() is True
    body = client.post(
        f"/api/projects/{project_id}/settings", json={"keepAllVersions": False},
    ).json()
    assert body["keepAllVersions"] is False
    assert server_main.session_for(project_id).history.keep_all() is False


def test_the_not_shared_list_is_kept_and_refused_outside_the_project(client, opened, project_dir):
    """The list of what a share leaves out travels in `nexttex.toml`, so an
    entry that names somewhere outside the project is refused whole."""
    project_id = opened["id"]
    url = f"/api/projects/{project_id}/settings"
    body = client.post(url, json={"notShared": ["scratch/", "*.dat"], "notSharedDefaults": False}).json()
    assert body["notShared"] == ["scratch/", "*.dat"]
    assert body["notSharedDefaults"] is False
    written = (project_dir / "nexttex.toml").read_text(encoding="utf-8")
    assert 'not_shared = ["scratch/", "*.dat"]' in written
    assert "not_shared_defaults = false" in written
    for escape in (["../outside"], ["/etc/"], ["C:/Windows"], ["a/../../b"], "scratch/", [3]):
        refused = client.post(url, json={"notShared": escape})
        assert refused.status_code in (400, 422), escape
    assert client.post(f"/api/projects/{project_id}/open").json()["notShared"] == ["scratch/", "*.dat"]
