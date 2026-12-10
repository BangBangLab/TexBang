"""Reading and writing files through the API.

Every route that takes a path is asked to leave the project; none of them
may.  And every write path is asked to do something ordinary but wrong --
write to a directory, rename what is not there -- because those are the
mistakes that turn into a 500 and a stranded temp file.
"""

import shutil

import pytest

from nexttex.config import ensure_tex_on_path

# The TeX tree is not on the default PATH here any more than it is for the
# app, and chktex lives in it. Put it there before deciding to skip, or these
# skip on the one machine they were written for.
ensure_tex_on_path()

# These two ran unguarded and passed on every machine that happened to have a
# TeX tree, which is every machine they had ever run on. The Python CI added
# by this run has no TeX at all, so the first push after it landed is what
# said so: chktex was absent, the lint route honestly reported nothing, and
# both tests read that as a failure. The claim that this suite needs nothing
# but Python was true of every test except these.
chktex = pytest.mark.skipif(
    shutil.which("chktex") is None, reason="chktex is not installed here"
)

ESCAPES = [
    "../outside.tex",
    "chapters/../../outside.tex",
    "/etc/passwd",
    "./../../outside.tex",
]


def test_a_file_can_be_read(client, opened):
    body = client.get(f"/api/projects/{opened['id']}/file", params={"path": "main.tex"})
    assert body.status_code == 200
    assert "\\documentclass" in body.json()["text"]


def test_reading_something_that_is_not_there(client, opened):
    response = client.get(f"/api/projects/{opened['id']}/file", params={"path": "no.tex"})
    assert response.status_code == 404


def test_reading_a_file_that_is_not_text(client, opened, project_dir):
    (project_dir / "figures" / "plot.png").write_bytes(b"\x89PNG\x00\xff\xfe")
    response = client.get(
        f"/api/projects/{opened['id']}/file", params={"path": "figures/plot.png"}
    )
    assert response.status_code == 415


def test_a_file_that_is_not_utf8_says_so(client, opened, project_dir):
    """The tree reads only the head of a file, so an output that turns to
    Latin-1 further down is called text and then refused here. The refusal
    names the reason rather than calling a text file not text."""
    (project_dir / "run.out").write_bytes(b"SCF done\n" * 2000 + "\u00c5\n".encode("latin-1"))
    response = client.get(
        f"/api/projects/{opened['id']}/file", params={"path": "run.out"}
    )
    assert response.status_code == 415
    assert "UTF-8" in response.json()["detail"]


@pytest.mark.parametrize("name, text", [
    ("scripts/fig.py", "from figure import figure, save\n"),
    ("scripts/plotstyle.mplstyle", "font.size: 9\n"),
    ("data/runs.csv", "x,y\n1,2\n"),
    ("geom/benzene.xyz", "12\nbenzene\nC 0.000 1.396 0.000\n"),
    ("calc/water.inp", "! B3LYP def2-SVP Opt\n* xyz 0 1\nO 0 0 0\n*\n"),
])
def test_a_script_and_what_it_reads_are_text(client, opened, project_dir, name, text):
    """The README promised the two files the plot tool seeds could be opened
    and changed.  For a year the route called `.py` binary and answered 415,
    and the editor showed a download card."""
    target = project_dir / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    response = client.get(f"/api/projects/{opened['id']}/file", params={"path": name})
    assert response.status_code == 200
    assert response.json()["text"] == text


@pytest.mark.parametrize("path", ESCAPES)
def test_reading_outside_the_project_is_refused(client, opened, path):
    response = client.get(f"/api/projects/{opened['id']}/file", params={"path": path})
    assert response.status_code in (400, 403), f"{path} was not refused"


@pytest.mark.parametrize("path", ESCAPES)
def test_writing_outside_the_project_is_refused(client, opened, path):
    response = client.put(
        f"/api/projects/{opened['id']}/file",
        json={"path": path, "text": "x", "compile": False},
    )
    assert response.status_code in (400, 403), f"{path} was not refused"


def test_a_symlink_out_of_the_project_is_refused(client, opened, project_dir, tmp_path):
    secret = tmp_path / "secret.tex"
    secret.write_text("private", encoding="utf-8")
    (project_dir / "innocent.tex").symlink_to(secret)
    response = client.get(
        f"/api/projects/{opened['id']}/file", params={"path": "innocent.tex"}
    )
    assert response.status_code in (400, 403)


def test_a_write_lands_and_is_versioned(client, opened, project_dir):
    client.put(
        f"/api/projects/{opened['id']}/file",
        json={"path": "main.tex", "text": "new text", "compile": False},
    )
    assert (project_dir / "main.tex").read_text(encoding="utf-8") == "new text"
    versions = client.get(
        f"/api/projects/{opened['id']}/history", params={"path": "main.tex"}
    ).json()["versions"]
    # The state before NextTex saw it, and the state after.
    assert len(versions) == 2
    assert versions[-1]["op"] == "create"


def test_writing_to_a_directory_says_so_rather_than_500ing(client, opened, project_dir):
    response = client.put(
        f"/api/projects/{opened['id']}/file",
        json={"path": "figures", "text": "x", "compile": False},
    )
    assert response.status_code == 400
    stranded = list(project_dir.glob("**/*.nexttex-tmp"))
    assert stranded == [], f"a temp file was left behind: {stranded}"


def test_renaming_something_that_is_not_there(client, opened):
    response = client.post(
        f"/api/projects/{opened['id']}/file/rename",
        json={"path": "nope.tex", "to": "other.tex"},
    )
    assert response.status_code == 404


def test_renaming_onto_an_existing_name_is_refused(client, opened):
    response = client.post(
        f"/api/projects/{opened['id']}/file/rename",
        json={"path": "main.tex", "to": "references.bib"},
    )
    assert response.status_code == 409


def duplicate(client, project_id: str, path: str):
    return client.post(
        f"/api/projects/{project_id}/file/duplicate", json={"path": path}
    )


def test_a_file_can_be_duplicated_beside_itself(client, opened, project_dir):
    answer = duplicate(client, opened["id"], "main.tex")
    assert answer.status_code == 200, answer.text
    assert answer.json()["path"] == "main (copy).tex"
    assert (project_dir / "main (copy).tex").exists()
    # The original is a copy source and nothing else.
    assert (project_dir / "main.tex").exists()
    assert (project_dir / "main (copy).tex").read_text(encoding="utf-8") == (
        project_dir / "main.tex"
    ).read_text(encoding="utf-8")


def test_duplicating_twice_numbers_the_second_one(client, opened, project_dir):
    assert duplicate(client, opened["id"], "main.tex").json()["path"] == (
        "main (copy).tex"
    )
    assert duplicate(client, opened["id"], "main.tex").json()["path"] == (
        "main (copy 2).tex"
    )
    assert (project_dir / "main (copy 2).tex").exists()


def test_a_duplicate_lands_in_the_same_folder(client, opened, project_dir):
    (project_dir / "chapters").mkdir(exist_ok=True)
    (project_dir / "chapters" / "two.tex").write_text("\\section{Two}", encoding="utf-8")
    answer = duplicate(client, opened["id"], "chapters/two.tex")
    assert answer.json()["path"] == "chapters/two (copy).tex"
    assert (project_dir / "chapters" / "two (copy).tex").exists()


def test_duplicating_a_figure_copies_its_bytes(client, opened, project_dir):
    # Not text.  A version of a PNG that has been through a UTF-8 decode is
    # not that PNG any more, which is the whole reason this is a byte copy.
    raw = b"\x89PNG\r\n\x1a\n\x00\xff\xfe\x00"
    (project_dir / "figures" / "plot.png").write_bytes(raw)
    answer = duplicate(client, opened["id"], "figures/plot.png")
    assert answer.json()["path"] == "figures/plot (copy).png"
    assert (project_dir / "figures" / "plot (copy).png").read_bytes() == raw


def test_duplicating_a_folder_copies_its_files_and_versions_the_text(client, opened, project_dir):
    """A folder used to be refused. The copy carries the writer's files,
    leaves out links and machinery, and each text file in it starts its
    history with where it came from."""
    folder = project_dir / "chapters"
    (folder / "figs").mkdir(parents=True)
    (folder / "one.tex").write_text("\\section{One}", encoding="utf-8")
    (folder / "figs" / "plot.png").write_bytes(b"\x89PNG\r\n")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "x.pyc").write_bytes(b"")
    (folder / ".DS_Store").write_bytes(b"")
    (folder / "hosts").symlink_to("/etc/hostname")
    (folder / "notes.tex.part").write_text("half", encoding="utf-8")

    answer = duplicate(client, opened["id"], "chapters")
    assert answer.status_code == 200, answer.text
    assert answer.json()["path"] == "chapters (copy)"
    copy = project_dir / "chapters (copy)"
    assert (copy / "one.tex").read_text(encoding="utf-8") == "\\section{One}"
    assert (copy / "figs" / "plot.png").read_bytes() == b"\x89PNG\r\n"
    assert not (copy / "__pycache__").exists()
    assert not (copy / ".DS_Store").exists()
    assert not (copy / "hosts").exists() and not (copy / "hosts").is_symlink()
    assert not (copy / "notes.tex.part").exists()

    versions = client.get(
        f"/api/projects/{opened['id']}/history", params={"path": "chapters (copy)/one.tex"}
    ).json()["versions"]
    assert len(versions) == 1
    assert versions[0]["op"] == "create"
    assert versions[0]["why"] == "copied from chapters/one.tex"
    # The figure has no text and gets no version.
    assert client.get(
        f"/api/projects/{opened['id']}/history", params={"path": "chapters (copy)/figs/plot.png"}
    ).json()["versions"] == []


def test_duplicating_a_folder_twice_numbers_the_copies(client, opened, project_dir):
    assert duplicate(client, opened["id"], "figures").json()["path"] == "figures (copy)"
    assert duplicate(client, opened["id"], "figures").json()["path"] == "figures (copy 2)"


def test_duplicating_the_project_itself_is_refused(client, opened):
    for root in ("", "."):
        assert duplicate(client, opened["id"], root).status_code == 400


def test_duplicating_something_that_is_not_there(client, opened):
    assert duplicate(client, opened["id"], "nope.tex").status_code == 404


@pytest.mark.parametrize("path", ESCAPES)
def test_duplicating_outside_the_project_is_refused(client, opened, path):
    response = duplicate(client, opened["id"], path)
    assert response.status_code in (400, 403), f"{path} was not refused"


def test_a_rename_carries_the_history_across(client, opened):
    client.put(f"/api/projects/{opened['id']}/file",
               json={"path": "main.tex", "text": "before the rename", "compile": False})
    client.post(f"/api/projects/{opened['id']}/file/rename",
                json={"path": "main.tex", "to": "thesis.tex"})
    versions = client.get(f"/api/projects/{opened['id']}/history",
                          params={"path": "thesis.tex"}).json()["versions"]
    assert len(versions) >= 1


def test_a_new_file_and_a_new_folder(client, opened, project_dir):
    client.post(f"/api/projects/{opened['id']}/file/new",
                json={"path": "chapters/one.tex"})
    client.post(f"/api/projects/{opened['id']}/file/new",
                json={"path": "figures/raw", "directory": True})
    assert (project_dir / "chapters" / "one.tex").is_file()
    assert (project_dir / "figures" / "raw").is_dir()
    again = client.post(f"/api/projects/{opened['id']}/file/new",
                        json={"path": "chapters/one.tex"})
    assert again.status_code == 409


def test_a_new_file_is_in_the_shared_manifest_before_the_route_answers(client, opened):
    """The browser opens a file it just created straight away, and gives up
    after eight seconds if the manifest does not name it, falling back to a
    read-only pane.  The manifest used to learn of the file from the disk
    watcher, whose poll and debounce and socket round trip exceeded that
    on a loaded machine; now the route puts it there itself."""
    from server import main as server_main

    client.post(f"/api/projects/{opened['id']}/file/new",
                json={"path": "chapters/two.tex"})
    session = server_main.SESSIONS[opened["id"]]
    assert session.collab.file_id_for("chapters/two.tex") is not None

    client.post(f"/api/projects/{opened['id']}/file/new",
                json={"path": "figures", "directory": True})
    assert session.collab.file_id_for("figures") is None


def test_a_file_rewritten_by_unlinking_it_first_stays_out_of_the_trash(
    client, opened, project_dir,
):
    """What the watcher hands the store for a file it saw missing, followed
    by the file coming back before the store's debounce fires: the shape of
    a tool that rewrites by unlinking and recreating.  The store used to
    flag the record at the sighting and, at the flush, move the file it
    found back on disk into the trash without a word."""
    import asyncio
    from server import main as server_main

    session = server_main.SESSIONS[opened["id"]]
    path = project_dir / "main.tex"
    path.unlink()

    async def sighting_then_return():
        session.collab.ingest("main.tex", None, gone=True)
        path.write_text("rewritten\n", encoding="utf-8")
        await asyncio.sleep(0.5)   # past PROJECT_DEBOUNCE, so the flush ran

    client.portal.call(sighting_then_return)
    assert path.read_text(encoding="utf-8") == "rewritten\n"
    assert client.get(f"/api/projects/{opened['id']}/trash").json() in ([], {"entries": []})
    names = [c["name"] for c in client.get(
        f"/api/projects/{opened['id']}/tree").json()["children"]]
    assert "main.tex" in names


def test_the_tree_hides_what_it_should(client, opened, project_dir):
    (project_dir / "build").mkdir(exist_ok=True)
    (project_dir / "build" / "main.pdf").write_bytes(b"%PDF")
    names = [c["name"] for c in client.get(
        f"/api/projects/{opened['id']}/tree").json()["children"]]
    assert "main.tex" in names
    assert "build" not in names
    assert ".nexttex" not in names


def test_a_save_never_brings_a_deleted_file_back(client, opened, project_dir):
    """Renaming or deleting an open file left the tab pointing at the old
    name; this route's mkdir-and-write then recreated it, and the writer
    carried on editing an orphan nothing includes."""
    client.delete(f"/api/projects/{opened['id']}/file", params={"path": "main.tex"})
    assert not (project_dir / "main.tex").exists()

    response = client.put(
        f"/api/projects/{opened['id']}/file",
        json={"path": "main.tex", "text": "still typing", "compile": False},
    )
    assert response.status_code == 404
    assert not (project_dir / "main.tex").exists()


def test_a_deliberate_creation_is_still_allowed(client, opened, project_dir):
    response = client.put(
        f"/api/projects/{opened['id']}/file",
        json={"path": "chapters/new.tex", "text": "a start",
              "compile": False, "create": True},
    )
    assert response.status_code == 200
    assert (project_dir / "chapters" / "new.tex").read_text(
        encoding="utf-8") == "a start"


def test_history_follows_a_file_across_a_rename(client, opened):
    client.put(f"/api/projects/{opened['id']}/file",
               json={"path": "main.tex", "text": "early words", "compile": False})
    client.post(f"/api/projects/{opened['id']}/file/rename",
                json={"path": "main.tex", "to": "thesis.tex"})
    versions = client.get(f"/api/projects/{opened['id']}/history",
                          params={"path": "thesis.tex"}).json()["versions"]
    assert versions
    assert client.get(f"/api/projects/{opened['id']}/history",
                      params={"path": "main.tex"}).json()["versions"] == []


def test_creating_a_file_tells_the_other_tabs_a_name_appeared(client, opened):
    """An ordinary save is not structural -- nothing appeared, so the other
    windows reload that one file rather than walking the whole tree.  A
    *creation* is, and calling it otherwise left the new file missing from
    every open tab's tree until somebody reloaded the page."""
    from server import main as server_main

    session = server_main.SESSIONS[opened["id"]]
    seen = []
    original = session.events.publish

    async def spy(event):
        seen.append(event)
        await original(event)

    session.events.publish = spy
    try:
        client.put(f"/api/projects/{opened['id']}/file",
                   json={"path": "notes.tex", "text": "new\n",
                         "compile": False, "create": True})
    finally:
        session.events.publish = original

    told = [e for e in seen if e["type"] == "files_changed"]
    assert told and told[-1]["structural"] is True


def test_deleting_a_file_tells_the_other_tabs_a_name_went(client, opened, project_dir):
    """A deletion published only `trash_changed`, which the trash panel
    reads and nothing else does: the other windows kept the row, and the
    document re-scan behind `files_changed` never ran, so the strip's `+`
    went on offering a document that was in the trash."""
    from server import main as server_main

    (project_dir / "spare.tex").write_text("spare\n", encoding="utf-8")
    session = server_main.SESSIONS[opened["id"]]
    seen = []
    original = session.events.publish

    async def spy(event):
        seen.append(event)
        await original(event)

    session.events.publish = spy
    try:
        response = client.delete(f"/api/projects/{opened['id']}/file",
                                 params={"path": "spare.tex"})
    finally:
        session.events.publish = original
    assert response.status_code == 200

    # The route's own event, not the watcher's, which can also see the
    # file leave and say so without `structural` in the same instant.
    told = [e for e in seen if e["type"] == "files_changed" and e.get("structural")]
    assert told and told[-1]["structural"] is True
    assert told[-1]["paths"] == ["spare.tex"]
    # And says the path is gone, which is what closes its tab: a rename
    # says `renamed` and the tab moves, and a deletion said nothing, so
    # the tab stayed on the strip bound to a trashed document.
    assert told[-1]["gone"] == ["spare.tex"]


def test_a_file_deleted_on_disk_is_announced_as_gone_once_it_is_called_deleted(
    client, opened, project_dir,
):
    """The watcher's road: `rm` in a terminal.  The store flags the record
    at its flush, once the file has stayed missing through the debounce
    that tells a deletion from an unlink-and-recreate rewrite, and only
    then says `gone`, so a tab does not close for a file that is back a
    moment later."""
    import asyncio
    import time

    from server import main as server_main

    (project_dir / "spare.tex").write_text("spare\n", encoding="utf-8")
    session = server_main.SESSIONS[opened["id"]]
    # Known to the manifest first, as a file that has been seen is; a file
    # that appears and goes inside one tick was never a record to trash.
    session.collab.adopt()
    assert session.collab.file_id_for("spare.tex")
    seen = []
    original = session.events.publish

    async def spy(event):
        seen.append(event)
        await original(event)

    session.events.publish = spy
    try:
        (project_dir / "spare.tex").unlink()
        # What the watcher does when it sees the file go, minus the wait.
        session.collab.ingest("spare.tex", None, gone=True)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            gone = [e for e in seen if e.get("type") == "files_changed" and e.get("gone")]
            if gone:
                break
            time.sleep(0.05)
    finally:
        session.events.publish = original
    assert gone and gone[-1]["gone"] == ["spare.tex"], seen


def test_lint_answers_with_a_list_whether_or_not_chktex_is_installed(client, opened):
    """The route is optional by design: no chktex, no findings, and the
    editor simply shows nothing rather than an error.  What the findings
    themselves look like is not asserted here -- this machine has no chktex,
    and a test that only runs where a tool happens to be installed is worse
    than no test."""
    answer = client.get(f"/api/projects/{opened['id']}/lint",
                        params={"path": "main.tex"})
    assert answer.status_code == 200
    assert isinstance(answer.json()["diagnostics"], list)


def test_lint_will_not_read_outside_the_project(client, opened):
    answer = client.get(f"/api/projects/{opened['id']}/lint",
                        params={"path": "../../etc/passwd"})
    assert answer.status_code in (400, 403)


@chktex
def test_lint_reports_what_chktex_finds(client, opened, project_dir):
    """The rules in `.chktexrc` are load-bearing, and were inert for the
    whole life of the file: it used a `WarnOff` keyword chktex has never
    had, so chktex refused to start, wrote one line to stderr, and the app
    read its empty stdout as "nothing to report".  Linting looked like a
    feature with nothing to say."""
    (project_dir / "rough.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "A sentence with a space before punctuation , like that.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    body = client.get(f"/api/projects/{opened['id']}/lint",
                      params={"path": "rough.tex"}).json()
    messages = [item["message"] for item in body["diagnostics"]]
    assert any("punctuation" in message for message in messages), messages
    # One finding per line, not one blob: the format string carries a real
    # newline, and every diagnostic needs its own line and column.
    assert all(item["line"] and "\n" not in item["message"]
               for item in body["diagnostics"])


@chktex
def test_lint_honours_the_projects_own_suppressions(client, opened, project_dir):
    """Warning 11 -- "you should use \\ldots" -- is style rather than
    correctness, and is switched off on purpose.  It is the cheapest proof
    that the rc file is being read at all."""
    (project_dir / "dots.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "A sentence trailing off ... and a space before punctuation , here.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    body = client.get(f"/api/projects/{opened['id']}/lint",
                      params={"path": "dots.tex"}).json()
    messages = [item["message"] for item in body["diagnostics"]]
    # chktex ran and had something to say about this line...
    assert any("punctuation" in message for message in messages), messages
    # ...and what it chose not to say is the suppression working, rather
    # than chktex having failed to start.
    assert not any("ldots" in message for message in messages), messages


# --- the write that landed and was never announced --------------------------
#
# All three of these routes had one shape: write the file, record the version,
# then call `collab.ingest` bare, and only after that publish `files_changed`.
# A raise in the middle meant a 500 whose body said nothing, no announcement,
# no rebuild, and every other window still showing the old text over a file
# that had already changed on disk.


def _break_ingest(monkeypatch, session_or_client=None):
    """Make folding into the shared document fail, the way a full disk or a
    corrupt document log would."""
    from server.collab.store import CollabStore

    def boom(self, *args, **kwargs):
        raise RuntimeError("the shared document is unavailable")

    monkeypatch.setattr(CollabStore, "ingest", boom)


def test_a_save_still_lands_when_the_shared_document_refuses(
    client, opened, project_dir, monkeypatch
):
    """The write is what the writer asked for and it has already succeeded.
    A collaboration layer that cannot keep up is worth a line in the log, not
    worth throwing their save away."""
    _break_ingest(monkeypatch)
    answer = client.put(
        f"/api/projects/{opened['id']}/file",
        json={"path": "main.tex", "text": "the paragraph they typed",
              "compile": False},
    )
    assert answer.status_code == 200
    assert (project_dir / "main.tex").read_text(encoding="utf-8") == \
        "the paragraph they typed"


def test_an_upload_is_never_silently_partial(
    client, opened, project_dir, monkeypatch
):
    """This one was inside the loop, so a raise on file k left files one to k
    on disk, nothing announced and no rebuild: a partial upload that reported
    nothing at all."""
    _break_ingest(monkeypatch)
    answer = client.post(
        f"/api/projects/{opened['id']}/upload",
        files=[
            ("files", ("one.png", b"\x89PNG one", "image/png")),
            ("files", ("two.png", b"\x89PNG two", "image/png")),
        ],
    )
    assert answer.status_code == 200
    written = answer.json()["written"]
    assert len(written) == 2
    for name in ("one.png", "two.png"):
        assert (project_dir / name).exists()


def test_a_restore_still_lands_when_the_shared_document_refuses(
    client, opened, project_dir, monkeypatch
):
    client.put(
        f"/api/projects/{opened['id']}/file",
        json={"path": "main.tex", "text": "the first draft", "compile": False},
    )
    client.put(
        f"/api/projects/{opened['id']}/file",
        json={"path": "main.tex", "text": "a rewrite that went badly",
              "compile": False},
    )
    versions = client.get(
        f"/api/projects/{opened['id']}/history", params={"path": "main.tex"}
    ).json()["versions"]
    older = next(v for v in versions if v["sha"] != versions[0]["sha"])

    _break_ingest(monkeypatch)
    answer = client.post(
        f"/api/projects/{opened['id']}/history/restore",
        json={"path": "main.tex", "sha": older["sha"]},
    )
    assert answer.status_code == 200


# --- a path that is safe but not canonical ---------------------------------


@pytest.mark.parametrize("path", ["./main.tex", "chapters/../main.tex"])
def test_a_non_canonical_path_still_reaches_the_shared_document(
    client, opened, project_dir, path
):
    """`CollabStore.ingest` matches its manifest on the exact string, so a
    path that is safe but not canonical missed, triggered a full `adopt()`
    walk of the project looking for it, and then returned False: the file was
    written and the shared document never heard.  Three of the eight callers
    normalised first and three did not.
    """
    from server import main as server_main

    seen = []
    session = server_main.SESSIONS[opened["id"]]
    original = session.collab.ingest

    def watch(relative, text, **kwargs):
        seen.append(relative)
        return original(relative, text, **kwargs)

    session.collab.ingest = watch
    try:
        answer = client.put(
            f"/api/projects/{opened['id']}/file",
            json={"path": path, "text": "typed through an odd path",
                  "compile": False},
        )
    finally:
        session.collab.ingest = original

    assert answer.status_code == 200
    # Whatever the caller said, the document is told the canonical name.
    assert seen == ["main.tex"]
    assert (project_dir / "main.tex").read_text(encoding="utf-8") == \
        "typed through an odd path"




# Q-011: the rename route takes two paths and had no escape test for
# either, which CLAUDE.md asks of every route that takes a path.


@pytest.mark.parametrize("escape", ESCAPES)
def test_renaming_from_outside_the_project_is_refused(client, opened, project_dir, escape):
    outside = project_dir.parent / "outside.tex"
    outside.write_text("not the project's\n")
    answer = client.post(f"/api/projects/{opened['id']}/file/rename",
                         json={"path": escape, "to": "inside.tex"})
    assert answer.status_code in (400, 403, 404), answer.text
    assert outside.read_text() == "not the project's\n"
    assert not (project_dir / "inside.tex").exists()


@pytest.mark.parametrize("escape", ESCAPES)
def test_renaming_to_outside_the_project_is_refused(client, opened, project_dir, escape):
    answer = client.post(f"/api/projects/{opened['id']}/file/rename",
                         json={"path": "main.tex", "to": escape})
    assert answer.status_code in (400, 403, 404), answer.text
    assert (project_dir / "main.tex").exists()
    assert not (project_dir.parent / "outside.tex").exists()




def test_an_upload_whose_folder_goes_says_which_files_arrived(client, opened, project_dir, monkeypatch):
    """Q-027: a folder moved to the trash in another tab between two files
    of an upload made the next write raise, the route answered 500, and
    the report of the files already written was lost."""
    import shutil

    from server import runtime as rt

    folder = project_dir / "figures"
    folder.mkdir(exist_ok=True)
    real = rt.ingest
    seen = []

    def ingest_then_trash(session, target, text):
        real(session, target, text)
        seen.append(target.name)
        if len(seen) == 1:
            shutil.rmtree(folder)

    monkeypatch.setattr(rt, "ingest", ingest_then_trash)
    answer = client.post(
        f"/api/projects/{opened['id']}/upload",
        data={"directory": "figures"},
        files=[("files", ("one.png", b"\\x89PNG one", "image/png")),
               ("files", ("two.png", b"\\x89PNG two", "image/png"))],
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["written"] == ["figures/one.png"]
    failed = [r for r in body["results"] if r["outcome"] == "failed"]
    assert [r["name"] for r in failed] == ["two.png"]
    assert "trash" in failed[0]["reason"]
