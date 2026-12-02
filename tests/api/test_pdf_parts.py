from __future__ import annotations

import asyncio
import io
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link

from nexttex import pdf_parts
from nexttex.compile import CompileResult, CompileScheduler, Outcome
from nexttex.latexlog import ParsedLog


def made_pdf(path, n, width):
    writer = PdfWriter()
    for page in range(n):
        writer.add_blank_page(width=width + page, height=300)
    writer.add_named_destination("inside", 1)
    writer.add_annotation(0, Link(rect=(15, 15, 32, 32), target_page_index=1))
    writer.add_annotation(0, Link(rect=(50, 15, 67, 32), target_page_index=n - 1))
    writer.add_uri(0, "https://example.org/paper", (85, 15, 102, 32))
    writer.write(path)


@pytest.fixture
def engine(monkeypatch):
    calls = []
    mode = {"outcome": Outcome.OK, "code": 0, "scope": "full", "pass": "full", "write": True, "delay": 0}

    async def fake(self, focus, force_full, clean=False, typing=False):
        p = self.paths
        p.build_dir.mkdir(parents=True, exist_ok=True)
        before = self.pdf_exports.before(p)
        calls.append(p.main.name)
        if mode["delay"]:
            await asyncio.sleep(mode["delay"])
        if mode["write"]:
            made_pdf(p.pdf, 8, 300 + len(calls))
            (p.build_dir / (p.jobname + ".fls")).write_text(f"PWD {p.workdir}\nINPUT {p.main}\n")
        return CompileResult(mode["outcome"], ParsedLog(), p.pdf if p.pdf.exists() else None, 0,
                             mode["scope"], mode["pass"], exit_code=mode["code"], input_stamps=before)
    monkeypatch.setattr(CompileScheduler, "_run", fake)
    return calls, mode


@pytest.fixture
def api(client, project, project_dir):
    (project_dir / "main.tex").write_text(r"\documentclass{article}\begin{document}paper\end{document}")
    root = f"/api/projects/{project['id']}/pdf-split"
    class Api:
        def get(self, document="main.tex"):
            return client.get(root + "/settings", params={"document": document})

        def put(self, settings, revision=0, document="main.tex"):
            return client.put(root + "/settings", json={"document": document, "revision": revision, "settings": settings})

        def prepare(self, revision=0, **kwargs):
            return client.post(root, json={"document": "main.tex", "revision": revision, **kwargs})
    return Api()


def test_settings_and_renaming_do_not_recompile(api, client, engine):
    calls, _ = engine
    original = api.get().json()
    assert original["revision"] == 0 and original["latest"] is None and not calls
    rules = {"cuts": [{"id": "middle", "kind": "page", "after": 2},
                      {"id": "off", "kind": "page", "after": 0},
                      {"id": "tail", "kind": "page", "after": 5}],
             "names": {"middle": "补充 方法", "off": "Later"}, "bodyLimit": 7}
    updated = api.put(rules)
    assert updated.status_code == 200 and updated.json()["revision"] == 1 and not calls
    assert api.put(rules, 0).status_code == 409
    response = api.prepare(1)
    assert response.status_code == 200, response.text
    export = response.json()
    assert export["issues"] == [] and export["totalPages"] == 8
    assert [(p["name"], p["from"], p["to"], p["cutId"]) for p in export["parts"]] == [
        ("main.pdf", 1, 2, None), ("补充 方法.pdf", 3, 5, "middle"), ("main.part3.pdf", 6, 8, "tail")]
    assert export["body"]["overBy"] == 1
    assert len(calls) == 1
    complete = client.get(export["fullUrl"])
    assert complete.status_code == 200 and complete.headers["content-disposition"].startswith("inline")
    archive = zipfile.ZipFile(io.BytesIO(client.get(export["zipUrl"]).content))
    assert archive.namelist() == [p["name"] for p in export["parts"]]
    for part in export["parts"]:
        attachment = client.get(part["url"])
        assert archive.read(part["name"]) == attachment.content
        pdf = PdfReader(io.BytesIO(attachment.content))
        assert len(pdf.pages) == part["to"] - part["from"] + 1
        if part["cutId"] == "middle":
            assert "filename*=utf-8''" in attachment.headers["content-disposition"]
        if part["cutId"] is None:
            annotations = [v.get_object() for v in pdf.pages[0]["/Annots"]]
            assert len(annotations) == 2  # internal target in this part + the external link
            assert "inside" in pdf.named_destinations
    rules["names"]["middle"] = "new"
    assert api.put(rules, 1).status_code == 200
    newer = api.prepare(2).json()
    assert newer["snapshotId"] == export["snapshotId"] and newer["exportId"] != export["exportId"]
    assert newer["parts"][1]["name"] == "new.pdf" and len(calls) == 1
    assert zipfile.ZipFile(io.BytesIO(client.get(export["zipUrl"]).content)).namelist()[1] == "补充 方法.pdf"


@pytest.mark.parametrize("change", [{"outcome": Outcome.ERRORS}, {"code": 12}, {"scope": "chapter"},
                                    {"pass": "fast"}, {"write": False}, {"outcome": Outcome.CANCELLED}])
def test_failed_or_partial_build_keeps_the_previous_snapshot(api, client, project_dir, engine, change):
    calls, mode = engine
    first = api.prepare().json()
    source = project_dir / "main.tex"
    source.write_text(source.read_text() + "\n% latest edit\n")
    mode.update(change)
    failed = api.prepare()
    assert failed.status_code == 422, failed.text
    assert failed.json()["detail"]["previousSnapshotId"] == first["snapshotId"]
    fallback = api.prepare(snapshotId=first["snapshotId"]).json()
    assert fallback["stale"] and fallback["snapshotId"] == first["snapshotId"] and len(calls) == 2
    assert client.get(first["parts"][0]["url"]).content == client.get(first["fullUrl"]).content


def test_garbage_collection_keeps_two_and_parallel_builds_coalesce(api, client, project_dir, engine):
    calls, mode = engine
    mode["delay"] = 0.08
    with ThreadPoolExecutor(2) as pool:
        first, same = list(pool.map(lambda _: api.prepare().json(), range(2)))
    assert first["snapshotId"] == same["snapshotId"] and len(calls) == 1
    for tag in ("second", "third"):
        f = project_dir/"main.tex"
        f.write_text(f.read_text() + "\n% " + tag)
        latest = api.prepare().json()
        assert latest["snapshotId"] != first["snapshotId"]
    assert client.get(first["fullUrl"]).status_code == 410
    assert api.prepare(snapshotId=first["snapshotId"]).status_code == 410
    assert client.get(latest["fullUrl"]).status_code == 200


def test_invalid_names_and_empty_parts(api, engine):
    assert api.put({"names": {"first": "../nested"}}).status_code == 422
    assert api.put({"cuts": [{"id":"first","kind":"page","after":2}]}).status_code == 422
    assert api.put({"cuts": [{"id":"a","kind":"page","after":2}, {"id":"b","kind":"page","after":2}]}).status_code == 200
    duplicate = api.prepare(1).json()
    assert duplicate["issues"][0]["kind"] == "range" and duplicate["zipUrl"] is None
    assert api.get("../outside.tex").status_code in (400, 403, 404)
    assert api.prepare(1, choices={"lastBodyPage":2}).status_code == 422


def test_shared_physical_page_counts_as_body_either_way():
    class Analysis:
        def body(self):
            return {"total": 8, "basis": "boundary", "lastBodyPage": 4, "candidates": []}
        def locate(self, marker):
            return {"status":"found","candidates":[{"key":"x","page":4,"shared":True}]}
    rules = pdf_parts.settings({"cuts": [{"id":"app","kind":"marker","marker":r"\appendix"}], "bodyLimit":3})
    assert pdf_parts.bounded(Analysis(), "paper.tex", rules, {})[1][0]["kind"] == "shared"
    for side, end in (("previous",4),("next",3)):
        parts, issues, body = pdf_parts.bounded(Analysis(), "paper.tex", rules, {"sharedPages":{"app":side}})
        assert not issues and [p["name"] for p in parts] == ["paper.pdf","appendix.pdf"]
        assert parts[0]["to"] == end and body["lastBodyPage"] == 4 and body["overBy"] == 1


def test_real_xelatex_split_keeps_pages_text_and_layout(client, project, project_dir):
    """Exercise the actual compile lock, recorder, SyncTeX, Poppler and the download paths."""
    import shutil
    import subprocess
    from pathlib import Path

    tools = ["xelatex", "latexmk", "pdftotext", "pdftoppm", "kpsewhich"]
    if not all(shutil.which(t) for t in tools):
        pytest.skip("Requires a local XeLaTeX and Poppler installation")
    if subprocess.run(["kpsewhich", "ctexart.cls"], capture_output=True).returncode:
        pytest.skip("The CJK TeX fixture needs the ctex package")
    (project_dir/"main.tex").write_text(r"""\documentclass[fontset=fandol]{ctexart}
\usepackage{hyperref}
\begin{document}
\section{First}\label{first}
Physical page one. 中文正文 and $x^2+y^2=z^2$.
\href{https://example.org}{Website}. \hyperref[second]{Inside}. \hyperref[app]{Outside}.
\clearpage
\section{Second}\label{second}
Physical page two. 中文公式 $E=mc^2$.
\clearpage
Physical page three contains a vector rule \rule{2cm}{0.4pt}.
\clearpage
Physical page four is the final body page.
\clearpage
\input{supplement}
\end{document}
""", encoding="utf-8")
    (project_dir/"supplement.tex").write_text(r"""\appendix
\section{Supplement Details}\label{app}
Physical page five, appendix. 附录.
\clearpage
Physical page six.
""", encoding="utf-8")
    base = f"/api/projects/{project['id']}/pdf-split"
    cfg = {"cuts":[{"id":"p","kind":"page","after":2},{"id":"a","kind":"marker","marker":r"\appendix"}],
           "bodyLimit":3}
    assert client.put(base+"/settings",json={"document":"main.tex","revision":0,"settings":cfg}).status_code == 200
    prepared = client.post(base,json={"document":"main.tex","revision":1})
    assert prepared.status_code == 200, prepared.text
    item = prepared.json()
    if len(item["issues"]) == 1 and item["issues"][0]["kind"] == "shared":
        issue = item["issues"][0]
        assert issue["candidates"][0]["page"] == 5
        item = client.post(base,json={"document":"main.tex","revision":1,"snapshotId":item["snapshotId"],
                                      "choices":{"sharedPages":{"a":"next"}}}).json()
    assert not item["issues"], item["issues"]
    assert [p["name"] for p in item["parts"]]==["main.pdf","main.part2.pdf","appendix.pdf"]
    assert [(p["from"],p["to"]) for p in item["parts"]]==[(1,2),(3,4),(5,6)]
    assert item["body"]["lastBodyPage"] == 4 and item["body"]["overBy"] == 1, item["body"]
    results = project_dir.parent/"render-check"
    results.mkdir()
    full = results/"all.pdf"
    full.write_bytes(client.get(item["fullUrl"]).content)
    for part in item["parts"]:
        file = results/part["name"]
        file.write_bytes(client.get(part["url"]).content)
        for idx, physical in enumerate(range(part["from"],part["to"]+1), start=1):
            def text(pdf, page):
                return subprocess.check_output(["pdftotext","-f",str(page),"-l",str(page),str(pdf),"-"])
            assert text(file,idx) == text(full,physical)
            def raster(pdf, page):
                prefix = results/(pdf.stem + "-" + str(page))
                subprocess.run(["pdftoppm","-r","50","-f",str(page),"-l",str(page),"-singlefile",
                                str(pdf),str(prefix)],check=True,capture_output=True)
                return Path(str(prefix) + ".ppm").read_bytes()
            assert raster(file,idx) == raster(full,physical)
    assert "中文" in subprocess.check_output(["pdftotext",str(results/"main.pdf"),"-"]).decode()


def test_first_export_uses_the_successful_preview_without_recompiling(api, client, project, engine):
    calls, _ = engine
    assert client.post(f"/api/projects/{project['id']}/compile", json={"document":"main.tex","full":True}).status_code == 200
    assert not api.get().json()["latest"] and len(calls) == 1
    ready = api.prepare()
    assert ready.status_code == 200, ready.text
    assert ready.json()["totalPages"] == 8 and len(calls) == 1


@pytest.mark.parametrize("chapter", [False, True])
def test_typing_fast_and_chapter_passes_never_inventory_the_project(project_dir, tmp_path, monkeypatch, chapter):
    from nexttex.compile import ProjectPaths
    main = project_dir/"main.tex"
    main.write_text("\\documentclass{article}\n\\begin{document}\n\\include{chapter}\n\\end{document}")
    focus = project_dir/"chapter.tex"
    focus.write_text("a chapter")
    class Observer:
        def before(self, *args):
            pytest.fail("a fast or scoped build inventoried the paper")
    comp = CompileScheduler(ProjectPaths(project_dir, main, tmp_path/"artifacts"), pdf_exports=Observer())
    comp._needs_full = chapter  # even a full engine pass may be scoped to the focused chapter
    comp._full_fast_ms = 100_000
    async def missing(*args, **kwargs):
        raise FileNotFoundError
    monkeypatch.setattr(asyncio, "create_subprocess_exec", missing)
    result = asyncio.run(comp.build(focus=focus if chapter else None, typing=True))
    assert result.outcome is Outcome.NO_ENGINE
    assert (result.scope != "full") is chapter


def test_new_optional_input_rebuilds_and_its_old_snapshot_stays_addressable(client, project, project_dir):
    import shutil
    if not all(shutil.which(tool) for tool in ("latexmk","pdflatex","pdftotext")):
        pytest.skip("requires a local TeX and Poppler installation")
    (project_dir/"main.tex").write_text(r"""\documentclass{article}
\begin{document}
First physical page.
\IfFileExists{extras/optional.tex}{\input{extras/optional.tex}}{}
\end{document}""")
    nested = project_dir/"extras"
    nested.mkdir()
    base = f"/api/projects/{project['id']}/pdf-split"
    payload = {"document":"main.tex","revision":0}
    old = client.post(base, json=payload)
    assert old.status_code == 200, old.text
    old = old.json()
    assert old["totalPages"] == 1
    (nested/"optional.tex").write_text(r"\clearpage New optional second page.")
    assert client.get(base+"/settings", params={"document":"main.tex"}).json()["stale"]
    checked = client.post(base,json=payload)
    assert checked.status_code == 200, checked.text
    assert checked.json()["totalPages"] == 2 and checked.json()["snapshotId"] != old["snapshotId"]
    assert len(PdfReader(io.BytesIO(client.get(old["fullUrl"]).content)).pages) == 1
    fallback = client.post(base, json={**payload, "snapshotId":old["snapshotId"]}).json()
    assert fallback["stale"] and fallback["totalPages"] == 1
    assert client.get(base+"/settings",params={"document":"main.tex"}).json()["latest"]["snapshotId"] == checked.json()["snapshotId"]


def test_different_snapshot_answers_from_two_tabs_merge(api, engine, monkeypatch):
    import threading
    from nexttex import pdf_markers
    barrier = threading.Barrier(2)
    racing = False
    class Analysis:
        def body(self):
            return {"total":8,"lastBodyPage":8,"basis":"entire","candidates":[]}
        def locate(self, marker):
            return {"status":"found","candidates":[{"key":marker,"file":"main.tex","line":2,"page":int(marker[-1]),"shared":True}]}
    def analyze(*args, **kw):
        if racing:
            barrier.wait(timeout=10)
        return Analysis()
    monkeypatch.setattr(pdf_markers, "analyze", analyze)
    rules = {"cuts":[{"id":"A","kind":"marker","marker":"marker3"},{"id":"B","kind":"marker","marker":"marker6"}]}
    assert api.put(rules).status_code == 200
    first = api.prepare(1).json()
    assert len(first["issues"]) == 2
    racing = True
    def apply(item):
        return api.prepare(1,snapshotId=first["snapshotId"],choices={"sharedPages":{item:"next"}})
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(apply, ["A","B"]))
    assert all(response.status_code == 200 for response in responses)
    racing = False
    final = api.get().json()["latest"]
    assert not final["issues"] and [(p["from"],p["to"]) for p in final["parts"]] == [(1,2),(3,5),(6,8)]
    assert api.prepare(1).json()["exportId"] == final["exportId"]


def test_retargeting_a_symlink_rebuilds_the_real_source(client, project, project_dir):
    import shutil
    if not all(shutil.which(tool) for tool in ("latexmk", "pdflatex", "pdftotext")):
        pytest.skip("requires a local TeX and Poppler installation")
    (project_dir/"main.tex").write_text(r"\documentclass{article}\begin{document}First page.\input{selected}\end{document}")
    (project_dir/"a.tex").write_text("One page.")
    (project_dir/"b.tex").write_text(r"\clearpage Second page.")
    link = project_dir/"selected.tex"
    try:
        link.symlink_to("a.tex")
    except OSError:
        pytest.skip("file symlinks are unavailable on this host")
    base = f"/api/projects/{project['id']}/pdf-split"
    payload = {"document": "main.tex", "revision": 0}
    first = client.post(base, json=payload)
    assert first.status_code == 200, first.text
    original = first.json()
    assert original["totalPages"] == 1
    link.unlink()
    link.symlink_to("b.tex")
    assert client.get(base + "/settings", params={"document":"main.tex"}).json()["stale"]
    current = client.post(base, json=payload)
    assert current.status_code == 200, current.text
    assert current.json()["totalPages"] == 2 and current.json()["snapshotId"] != original["snapshotId"]
    assert len(PdfReader(io.BytesIO(client.get(original["fullUrl"]).content)).pages) == 1


def test_a_download_in_flight_survives_expiration(api, client, project, project_dir, engine, monkeypatch):
    import threading
    from urllib.parse import urlsplit
    from fastapi.responses import FileResponse
    from server import main

    assert api.put({"cuts":[{"id":"cut","kind":"page","after":2}]}).status_code == 200
    first = api.prepare(1).json()
    part_url = first["parts"][0]["url"]
    expected = client.get(part_url).content
    store = main.SESSIONS[project["id"]].pdf_splits
    snap = store.directory("main.tex")/"snapshots"/first["snapshotId"]
    derived = store.root/"exports"/first["exportId"]
    original_call = FileResponse.__call__
    started, resume = threading.Event(), threading.Event()
    monkeypatch.setattr(FileResponse, "chunk_size", 64)

    async def delayed(response, scope, receive, send):
        async def transmit(event):
            await send(event)
            if (scope["path"] == urlsplit(part_url).path and event["type"] == "http.response.body"
                    and event.get("more_body") and not started.is_set()):
                started.set()
                assert await asyncio.to_thread(resume.wait, 10)
        await original_call(response, scope, receive, transmit)
    monkeypatch.setattr(FileResponse, "__call__", delayed)
    with ThreadPoolExecutor(1) as pool:
        sent = pool.submit(client.get, part_url)
        try:
            assert started.wait(timeout=10)
            for edit in ("second", "third"):
                source = project_dir/"main.tex"
                source.write_text(source.read_text() + "\n% " + edit)
                assert api.prepare(1).status_code == 200
            assert client.get(part_url).status_code == 410
            assert (snap/"paper.pdf").exists() and (derived/"p1.pdf").exists()
        finally:
            resume.set()
        result = sent.result(timeout=10)
    assert result.status_code == 200 and result.content == expected
    assert not snap.exists() and not derived.exists()


@pytest.mark.parametrize(("expression", "pages", "expected"), [
    ("", None, "off"), ("12", 12, "pass"), ("12", 11, "fail"), ("=0", 0, "pass"),
    (" 1 ~ 2 ", 2, "pass"), (">=3 & <6, =9", 2, "fail"), (">=3 & <6, =9", 4, "pass"),
    (">=3 & <6, =9", 9, "pass"), (">=3 & <6, =9", 6, "fail"),
    ("3,1~2", 1, "pass"), ("> 2", None, "unknown"), ("3~1", 2, "invalid"),
    ("2,broken", 2, "invalid"), ("< =3", 2, "invalid"), ("2&", None, "invalid"),
])
def test_table_page_expectation(expression, pages, expected):
    assert pdf_parts.check_status(expression, pages) == expected


def test_shared_logical_counts_and_visual_order_are_independent_of_checked_outputs():
    class Analysis:
        def body(self):
            return {"total": 15, "basis": "boundary", "lastBodyPage": 12, "candidates": []}

        def locate_preset(self, kind):
            page = 12 if kind == "references" else 14
            return {"status": "found", "candidates": [{"key": kind, "page": page, "shared": page == 12}]}

    rules = pdf_parts.settings({"cuts": [
        {"id": "extra", "kind": "appendix", "enabled": True},
        {"id": "refs", "kind": "references", "enabled": False}],
        "checks": {"first": "=12", "refs": "1~2", "extra": "1,>=2 & <4"}})
    parts, issues, _, rows = pdf_parts.table_plan(Analysis(), "paper.tex", rules, {})
    assert not issues
    assert [(p["name"], p["from"], p["to"]) for p in parts] == [("paper.pdf", 1, 13), ("appendix.pdf", 14, 15)]
    assert [(r["id"], r["pages"], r["status"], r["partId"]) for r in rows] == [
        ("first", 12, "pass", "p1"), ("extra", 2, "pass", "p2"), ("refs", 2, "pass", "p1")]
    rules["cuts"][1]["enabled"] = True
    pending, issues, _, rows = pdf_parts.table_plan(Analysis(), "paper.tex", rules, {})
    assert not pending and issues[0]["blocking"] and issues[0]["kind"] == "shared"
    for side, physical_end in (("next", 11), ("previous", 12)):
        parts, issues, _, rows = pdf_parts.table_plan(Analysis(), "paper.tex", rules, {"sharedPages": {"refs": side}})
        assert not issues and parts[0]["to"] == physical_end
        assert parts[1]["name"] == "references.pdf"
        assert [r["pages"] for r in rows] == [12, 2, 2]


def test_unchecked_ambiguous_marker_blocks_only_dependent_checks():
    class Analysis:
        def body(self):
            return {"total": 8, "basis": "entire", "lastBodyPage": 8, "candidates": []}

        def locate(self, marker):
            return {"status": "choose", "candidates": [
                {"key": "a", "page": 4, "shared": False}, {"key": "b", "page": 5, "shared": True}]}

    rules = pdf_parts.settings({"cuts": [
        {"id": "early", "kind": "page", "after": 2}, {"id": "unknown", "kind": "marker", "marker": "x", "enabled": False},
        {"id": "late", "kind": "page", "after": 6}, {"id": "off", "kind": "page", "after": 0}],
        "checks": {"first": "2", "early": "4", "unknown": "2", "late": "1", "off": ">0"}})
    parts, issues, _, rows = pdf_parts.table_plan(Analysis(), "paper.tex", rules, {})
    assert [(p["from"], p["to"]) for p in parts] == [(1, 2), (3, 6), (7, 8)]
    assert len(issues) == 1 and not issues[0]["blocking"]
    assert [(r["status"], r["partId"]) for r in rows] == [
        ("pass", "p1"), ("unknown", "p2"), ("unknown", "p2"), ("fail", "p3"), ("unknown", None)]
    rules["cuts"][0]["enabled"] = rules["cuts"][2]["enabled"] = False
    parts, _, _, rows = pdf_parts.table_plan(Analysis(), "paper.tex", rules, {})
    assert len(parts) == 1 and rows[2]["partId"] == "p1"


def test_legacy_rules_and_saved_choices_survive_table_edits(api, client, project, engine, monkeypatch):
    from nexttex import pdf_markers
    from server import main, pdf_splits

    class Analysis:
        def body(self):
            return {"total": 8, "basis": "ambiguous", "lastBodyPage": None, "candidates": []}

        def locate(self, marker):
            candidates = [{"key": marker + key, "page": page, "shared": True} for key, page in (("1", 3), ("2", 4))]
            return {"status": "choose", "candidates": candidates}

    monkeypatch.setattr(pdf_markers, "analyze", lambda *args, **kwargs: Analysis())
    legacy = {"cuts": [{"id": "anchor", "kind": "marker", "marker": "label"},
                       {"id": "tail", "kind": "page", "after": 6},
                       {"id": "disabled", "kind": "page", "after": 0}],
              "bodyLimit": 12, "names": {"first": "主稿", "anchor": "extra", "disabled": "Later"}}
    edition = api.prepare().json()
    sid = edition["snapshotId"]
    original = client.get(edition["fullUrl"]).content
    service = main.SESSIONS[project["id"]].pdf_splits
    directory = service.directory("main.tex")
    old_defaults = {"cuts": [], "names": {}, "bodyLimit": 0}
    past_id = pdf_splits.digest(pdf_splits.encoded(["main.tex", sid, 0, old_defaults, {}, 1]))
    base = f"/api/projects/{project['id']}/pdf-splits/{past_id}"
    past = {key: value for key, value in edition.items() if key not in ("rows", "stale")}
    past.update(exportId=past_id, fullUrl=base+"/full.pdf", zipUrl=base+"/all.zip",
                parts=[{**edition["parts"][0], "url": base+"/parts/p1.pdf"}])
    past["body"].pop("mode", None)
    pdf_splits.save(service.root/"exports"/past_id/"manifest.json", past)
    pdf_splits.save(directory/"exports.json", [past_id, edition["exportId"]])
    pdf_splits.save(directory/"latest.json", past_id)
    assert "rows" not in api.get().json()["latest"]
    pdf_splits.save(directory/"settings.json", {"revision": 7, "settings": legacy})
    answers = {"occurrences": {"anchor": "label1"}, "sharedPages": {"anchor": "previous"}, "lastBodyPage": 5}
    saved = directory/"snapshots"/sid/"choices.json"
    pdf_splits.save(saved, {"rules": pdf_splits.digest(pdf_splits.encoded(legacy["cuts"])), "choices": answers})
    route = f"/api/projects/{project['id']}/pdf-split/settings"
    table = client.get(route, params={"document": "main.tex", "schema": 2}).json()["settings"]
    assert table["checks"] == {"first": "<=12"}
    assert table["cuts"][2]["enabled"] is False
    table["cuts"].reverse()
    table["cuts"][1]["enabled"] = False
    table["checks"].update(anchor=">1", tail="3")
    table["names"]["tail"] = "merged only"
    assert api.put(table, 7).json()["revision"] == 8
    first = api.prepare(8, snapshotId=sid).json()
    assert not first["issues"] and [part["to"] for part in first["parts"]] == [3, 8]
    assert first["rows"][0]["pages"] == 3
    assert first["body"]["lastBodyPage"] is None  # stored manual value applies only without boundaries
    assert api.prepare(8, snapshotId=sid, choices={"lastBodyPage": 4}).status_code == 422
    assert client.get(edition["fullUrl"]).content == original
    assert client.get(past["parts"][0]["url"]).content == original
    assert zipfile.ZipFile(io.BytesIO(client.get(past["zipUrl"]).content)).read("main.pdf") == original
    old_form = api.get().json()["settings"]
    assert set(old_form) == {"bodyLimit", "cuts", "names"}
    assert "tail" not in {cut["id"] for cut in old_form["cuts"]}
    old_form["names"]["anchor"] = "Neuer"
    assert api.put(old_form, 8).status_code == 200
    kept = client.get(route, params={"document": "main.tex", "schema": 2}).json()["settings"]
    assert kept["names"]["tail"] == "merged only" and kept["checks"] == table["checks"]
    assert [c["id"] for c in kept["cuts"]] == ["disabled", "tail", "anchor"]
    assert not kept["cuts"][1]["enabled"]
    assert api.prepare(9, snapshotId=sid).json()["parts"][1]["name"] == "Neuer.pdf"
    changed_occurrence = api.prepare(9, snapshotId=sid, choices={"occurrences": {"anchor": "label2"}}).json()
    assert changed_occurrence["issues"][0]["kind"] == "shared" and not changed_occurrence["parts"]
    kept["cuts"][-1]["marker"] = "other"
    assert api.put(kept, 9).status_code == 200
    changed = api.prepare(10, snapshotId=sid).json()
    assert changed["issues"][0]["kind"] == "occurrence" and not changed["parts"]
    kept = {"cuts": [], "names": {}, "checks": {"first": "=5"}}
    assert api.put(kept, 10).status_code == 200
    automatic = api.prepare(11, snapshotId=sid).json()
    assert automatic["body"]["basis"] == "manual" and automatic["rows"][0]["status"] == "pass"
    assert len(engine[0]) == 1


def test_real_table_references_appendix_and_merged_downloads(client, project, project_dir):
    import shutil
    if not all(shutil.which(tool) for tool in ("pdflatex", "latexmk", "pdftotext")):
        pytest.skip("requires a local TeX installation and Poppler")
    first = "\n".join(rf"Main section page {n}, the observations from the experiment.\clearpage" for n in range(1, 12))
    (project_dir/"main.tex").write_text(r"\documentclass{article}\begin{document}" + "\n" + first + r"""
Final body discussion is printed above the reference section.
\section*{References}
First reference on a shared physical page.
\clearpage
Second reference continued on a separate page.
\clearpage
\appendix
\section{Extra measurements}
Appendix sample and supplemental results.
\clearpage
Second appendix page and the final sample.
\end{document}
""")
    base = f"/api/projects/{project['id']}/pdf-split"
    cfg = {"cuts": [{"id": "r", "kind": "references", "enabled": False},
                    {"id": "a", "kind": "appendix", "enabled": True}],
           "checks": {"first": "=12", "r": "=2", "a": "=1"}}
    assert client.put(base+"/settings", json={"document": "main.tex", "revision": 0, "settings": cfg}).status_code == 200
    response = client.post(base, json={"document": "main.tex", "revision": 1})
    assert response.status_code == 200, response.text
    manifest = response.json()
    assert not manifest["issues"], manifest["issues"]
    assert [(r["pages"], r["status"], r["partId"]) for r in manifest["rows"]] == [
        (12, "pass", "p1"), (2, "pass", "p1"), (2, "fail", "p2")]
    assert [(p["from"], p["to"]) for p in manifest["parts"]] == [(1, 13), (14, 15)]
    zip_file = zipfile.ZipFile(io.BytesIO(client.get(manifest["zipUrl"]).content))
    assert zip_file.namelist() == ["main.pdf", "appendix.pdf"]
    for part in manifest["parts"]:
        assert client.get(part["url"]).content == zip_file.read(part["name"])


@pytest.mark.parametrize("after", [8, 99])
def test_known_outside_row_does_not_obscure_valid_ranges(after):
    class Analysis:
        def body(self):
            return {"total": 8, "basis": "boundary", "lastBodyPage": 5, "candidates": []}

    outside = {"id": "outside", "kind": "page", "after": after, "enabled": False}
    rules = pdf_parts.settings({"cuts": [outside, {"id": "inside", "kind": "page", "after": 2}],
                                "checks": {"first": "=2", "outside": "1", "inside": "=6"}})
    parts, issues, _, rows = pdf_parts.table_plan(Analysis(), "main.tex", rules, {})
    assert len(parts) == 2 and not issues[0]["blocking"]
    assert [(r["pages"], r["status"], r["partId"]) for r in rows] == [
        (2, "pass", "p1"), (None, "unknown", None), (6, "pass", "p2")]
    rules = pdf_parts.settings({"cuts": [outside], "checks": {"first": "=5"}})
    parts, _, _, rows = pdf_parts.table_plan(Analysis(), "main.tex", rules, {})
    assert len(parts) == 1 and rows[0]["status"] == "pass"


def test_duplicate_logical_starts_have_order_independent_physical_downloads():
    class Analysis:
        def body(self):
            return {"total": 8, "basis": "entire", "lastBodyPage": 8, "candidates": []}

    rules = pdf_parts.settings({"cuts": [{"id": "active", "kind": "page", "after": 2},
                                         {"id": "merged", "kind": "page", "after": 2, "enabled": False}],
                                "checks": {"merged": "6"}})
    for _ in range(2):
        parts, _, _, rows = pdf_parts.table_plan(Analysis(), "paper.tex", rules, {})
        assert [(p["from"], p["to"]) for p in parts] == [(1, 2), (3, 8)]
        merged = next(r for r in rows if r["id"] == "merged")
        assert merged["partId"] == "p2" and merged["status"] == "unknown"
        rules["cuts"].reverse()
