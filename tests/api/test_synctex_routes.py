"""The two SyncTeX routes.

What is under test is which file and which line the route asks synctex
about, not synctex itself: `source_to_pdf` and `pdf_to_source` are
replaced with recorders, since a real .synctex.gz needs a real engine.
"""

import pytest

import server.main as server_main
from nexttex import synctex


def _recorder(monkeypatch, answers):
    """Replace `source_to_pdf` with one that records every call and answers
    from `answers`, keyed by the source path's name."""
    calls = []

    def fake(pdf, source, line, project_root, column=0, base=None):
        calls.append((source, line))
        return answers.get(source.name, [])

    monkeypatch.setattr(synctex, "source_to_pdf", fake)
    return calls


def test_forward_search_asks_about_the_file_named(client, opened, monkeypatch):
    calls = _recorder(monkeypatch, {"main.tex": [synctex.PdfPosition(1, 10.0, 20.0)]})
    answer = client.get(
        f"/api/projects/{opened['id']}/synctex/forward",
        params={"path": "main.tex", "line": 12},
    )
    assert answer.status_code == 200
    assert answer.json()["positions"] == [
        {"page": 1, "x": 10.0, "y": 20.0, "width": 0.0, "height": 0.0}
    ]
    assert [(s.name, l) for s, l in calls] == [("main.tex", 12)]


def test_forward_search_falls_back_to_the_shadow_a_scoped_build_compiled(
    client, opened, project_dir, monkeypatch
):
    """A scoped build compiled the stand-in main file, and its map names
    that file and never main.tex, so the route's question about main.tex
    answered nothing for the whole of a chapter-scoped session.  It asks
    about the shadow next, with the line moved down past the directive the
    shadow inserted."""
    session = server_main.SESSIONS[opened["id"]]
    paths = session.paths
    main_text = paths.main.read_text(encoding="utf-8")
    first_newline = main_text.index("\n") + 1
    paths.shadow.parent.mkdir(parents=True, exist_ok=True)
    paths.shadow.write_text(
        main_text[:first_newline] + "\\includeonly{chapters/one}\n" + main_text[first_newline:],
        encoding="utf-8",
    )
    calls = _recorder(
        monkeypatch, {paths.shadow.name: [synctex.PdfPosition(2, 1.0, 2.0)]}
    )
    answer = client.get(
        f"/api/projects/{opened['id']}/synctex/forward",
        params={"path": "main.tex", "line": 12},
    )
    assert answer.status_code == 200
    assert answer.json()["positions"][0]["page"] == 2
    assert [(s.name, l) for s, l in calls] == [("main.tex", 12), (paths.shadow.name, 13)]


def test_a_stale_shadow_is_never_asked_when_the_main_file_answers(
    client, opened, monkeypatch
):
    """The shadow stays on disk after a later full build whose map does not
    know it.  Asked first and fallen back to, rather than decided by the
    shadow's presence."""
    session = server_main.SESSIONS[opened["id"]]
    paths = session.paths
    paths.shadow.parent.mkdir(parents=True, exist_ok=True)
    paths.shadow.write_text("stale", encoding="utf-8")
    calls = _recorder(monkeypatch, {"main.tex": [synctex.PdfPosition(1, 0.0, 0.0)]})
    client.get(
        f"/api/projects/{opened['id']}/synctex/forward",
        params={"path": "main.tex", "line": 3},
    )
    assert [s.name for s, _ in calls] == ["main.tex"]


def test_forward_search_refuses_a_path_outside_the_project(client, opened, monkeypatch):
    calls = _recorder(monkeypatch, {})
    for escape in ["../../etc/passwd", "/etc/passwd"]:
        answer = client.get(
            f"/api/projects/{opened['id']}/synctex/forward",
            params={"path": escape, "line": 1},
        )
        assert answer.status_code == 403, escape
    assert calls == []


def test_inverse_search_reports_the_main_file_for_the_shadow(
    client, opened, monkeypatch
):
    session = server_main.SESSIONS[opened["id"]]
    paths = session.paths
    main_text = paths.main.read_text(encoding="utf-8")
    first_newline = main_text.index("\n") + 1
    paths.shadow.parent.mkdir(parents=True, exist_ok=True)
    paths.shadow.write_text(
        main_text[:first_newline] + "\\includeonly{chapters/one}\n" + main_text[first_newline:],
        encoding="utf-8",
    )
    monkeypatch.setattr(
        synctex, "_run",
        lambda args, cwd: (
            "SyncTeX result begin\n"
            f"Output:main.pdf\nInput:{paths.shadow}\nLine:13\nColumn:-1\n"
            "SyncTeX result end\n"
        ),
    )
    answer = client.get(
        f"/api/projects/{opened['id']}/synctex/inverse",
        params={"page": 1, "x": 100.0, "y": 100.0},
    )
    assert answer.status_code == 200
    body = answer.json()
    assert body["found"] is True
    assert body["file"] == "main.tex"
    # Line 13 of the shadow is line 12 of the file the writer has open.
    assert body["line"] == 12


def _mid_build(paths):
    """The build directory as it is while the engine runs: the last PDF and
    its map moved aside, and the engine's own map not written yet."""
    paths.build_dir.mkdir(parents=True, exist_ok=True)
    paths.synctex.unlink(missing_ok=True)
    paths.kept_pdf.write_bytes(b"%PDF-1.5\n%%EOF\n")
    paths.kept_synctex.write_bytes(b"map")


def test_forward_search_while_a_build_runs_asks_the_kept_pages(client, opened, monkeypatch):
    """A settling build starts the moment the fast pass before it lands,
    and the fast pass's forward search used to find no map at all."""
    paths = server_main.SESSIONS[opened["id"]].paths
    _mid_build(paths)
    asked = []

    def fake(pdf, source, line, project_root, column=0, base=None):
        asked.append(pdf)
        return [synctex.PdfPosition(3, 1.0, 2.0)]

    monkeypatch.setattr(synctex, "source_to_pdf", fake)
    answer = client.get(
        f"/api/projects/{opened['id']}/synctex/forward",
        params={"path": "main.tex", "line": 12},
    )
    assert answer.json()["positions"][0]["page"] == 3
    assert asked == [paths.kept_pdf]


@pytest.mark.parametrize("check_version", [False, True])
def test_inverse_search_while_a_build_runs_asks_the_kept_pages(client, opened, monkeypatch, check_version):
    paths = server_main.SESSIONS[opened["id"]].paths
    _mid_build(paths)
    asked = []

    def fake(pdf, page, x, y, project_root, **_):
        asked.append(pdf)
        return None

    monkeypatch.setattr(synctex, "pdf_to_source", fake)
    base = f"/api/projects/{opened['id']}"
    params = {"page": 1, "x": 100.0, "y": 100.0}
    if check_version:
        params["pdf_etag"] = client.get(f"{base}/pdf").headers["etag"]
    assert client.get(f"{base}/synctex/inverse", params=params).status_code == 200
    assert asked == [paths.kept_pdf]


@pytest.fixture
def displayed_pdf(client, opened):
    paths = server_main.SESSIONS[opened["id"]].paths
    paths.build_dir.mkdir(parents=True, exist_ok=True)
    paths.pdf.write_bytes(b"%PDF-1.5\n%%EOF\n")
    paths.synctex.write_bytes(b"map")
    base = f"/api/projects/{opened['id']}"
    preview = client.get(f"{base}/pdf")
    assert preview.status_code == 200
    return paths, f"{base}/synctex/inverse", {
        "page": 1, "x": 100.0, "y": 100.0, "pdf_etag": preview.headers["etag"],
    }


def test_versioned_inverse_uses_the_displayed_pdf_and_rejects_a_new_one(client, displayed_pdf, monkeypatch):
    paths, endpoint, params = displayed_pdf
    asked = []

    def fake(pdf, *args, **kwargs):
        asked.append(pdf)
        return synctex.SourcePosition(paths.main, 12)

    monkeypatch.setattr(synctex, "pdf_to_source", fake)
    answer = client.get(endpoint, params=params)
    assert answer.status_code == 200
    assert answer.json() == {"found": True, "file": "main.tex", "line": 12, "column": None}

    paths.pdf.write_bytes(b"%PDF-1.5\nnew pages\n%%EOF\n")
    assert client.get(endpoint, params=params).status_code == 409
    assert asked == [paths.pdf]


@pytest.mark.parametrize("changed", ["pdf", "synctex"])
def test_versioned_inverse_rejects_a_replacement_during_the_search(client, displayed_pdf, monkeypatch, changed):
    paths, endpoint, params = displayed_pdf

    def fake(pdf, *args, **kwargs):
        replacement = getattr(paths, changed)
        replacement.write_bytes(b"new version\n%%EOF\n")
        return synctex.SourcePosition(paths.main, 12)

    monkeypatch.setattr(synctex, "pdf_to_source", fake)
    assert client.get(endpoint, params=params).status_code == 409


def test_after_a_build_the_builds_own_map_is_asked(client, opened, monkeypatch):
    paths = server_main.SESSIONS[opened["id"]].paths
    _mid_build(paths)
    paths.synctex.write_bytes(b"new map")
    asked = []
    monkeypatch.setattr(
        synctex, "source_to_pdf",
        lambda pdf, *args, **kwargs: asked.append(pdf) or [],
    )
    client.get(
        f"/api/projects/{opened['id']}/synctex/forward",
        params={"path": "main.tex", "line": 12},
    )
    assert asked[0] == paths.pdf
