import asyncio
import hashlib
import threading

import pytest

from nexttex import webbuild
from nexttex.project import Project
from server import webpreviews
from server.webpreviews import WebPreviews


@pytest.fixture
def paper(tmp_path, monkeypatch):
    project = Project.open(tmp_path)
    project.config.autocompile = False
    for name in ("main.tex", "other.tex"):
        (tmp_path / name).write_text("First")
    monkeypatch.setattr(webbuild, "store", lambda _: tmp_path / "sites")
    monkeypatch.setattr(webpreviews, "DEBOUNCE", 0.01)
    return project


def coordinator(paper):
    return WebPreviews(paper, lambda: None, lambda path, names: [n for n in names if n == path])


def finish(paper, text):
    version = hashlib.sha256(text.encode()).hexdigest()
    root = webbuild.store(paper.id) / version
    (root / "site").mkdir(parents=True, exist_ok=True)
    (root / "site/index.html").write_text(text)
    (root / "warnings.txt").write_text("")
    (root / "website.zip").write_bytes(b"ZIP")
    return version


async def wait_for_status(queue, predicate):
    async def matching():
        while True:
            status = await queue.get()
            if predicate(status):
                return status
    return await asyncio.wait_for(matching(), 3)


@pytest.mark.asyncio
async def test_concurrent_windows_and_export_only_publish_the_latest(paper, monkeypatch):
    running, release = threading.Event(), threading.Event()
    built = []

    def build(project, main, stop):
        text = main.read_text()
        built.append(text)
        if text == "First":
            running.set()
            assert release.wait(timeout=3)
        return finish(paper, text)

    monkeypatch.setattr(webbuild, "build", build)
    previews = coordinator(paper)
    paper.config.autocompile = True
    with previews.watch("main.tex") as first, previews.watch("main.tex") as second:
        assert await asyncio.to_thread(running.wait, 3)
        outgoing = asyncio.create_task(previews.request("main.tex"))
        (paper.root / "main.tex").write_text("Second")
        previews.changed(["main.tex"])
        (paper.root / "main.tex").write_text("Third")
        previews.changed(["main.tex"])
        release.set()
        result = await asyncio.wait_for(outgoing, 3)
        for queue in (first, second):
            state = await wait_for_status(queue, lambda state: not state["building"])
            assert state["result"] == result and not state["stale"]
        assert built == ["First", "Third"]
        assert hashlib.sha256(b"Third").hexdigest() in result["preview"]
    assert not previews.in_use
    await previews.close()


@pytest.mark.asyncio
async def test_auto_off_manual_failures_and_persisted_good_page(paper, monkeypatch):
    built = []
    def build(project, main, stop):
        text = main.read_text()
        built.append(text)
        if text == "broken":
            raise webbuild.BuildError("Missing input")
        return finish(project, text)
    monkeypatch.setattr(webbuild, "build", build)
    previews = coordinator(paper)
    with previews.watch("main.tex") as queue:
        assert (await queue.get())["result"] is None and not built
        good = await previews.request("main.tex")
        (paper.root / "main.tex").write_text("broken")
        previews.changed(["main.tex"])
        await asyncio.sleep(0.03)
        assert built == ["First"]
        with pytest.raises(webbuild.BuildError, match="Missing input"):
            await previews.request("main.tex")
        failed = await wait_for_status(queue, lambda state: bool(state["error"]))
        assert failed["result"] == good and failed["stale"]
    await previews.close()
    reopened = coordinator(paper)
    with reopened.watch("main.tex") as queue:
        assert (await queue.get())["result"] == good
        paper.config.autocompile = True
        (paper.root / "main.tex").write_text("Repaired")
        reopened.settings_changed()
        state = await wait_for_status(queue, lambda state: not state["stale"])
        assert state["result"] != good and state["error"] == ""
        reopened.changed(["other.tex"])
        await asyncio.sleep(0.03)
        assert built == ["First", "broken", "Repaired"]
    await reopened.close()


def test_result_keeps_completed_page_with_nonfatal_errors_and_rejects_fatal(paper):
    version = finish(paper, "Thesis HTML")
    warnings = webbuild.store(paper.id) / version / "warnings.txt"
    previews = coordinator(paper)

    warnings.write_text("4 warnings; 36 errors; 2 undefined macros", encoding="utf-8")
    result = previews._result(version)
    assert result["build"] == version
    assert result["warnings"] == "4 warnings; 36 errors; 2 undefined macros"

    warnings.write_text("1 fatal error; 2 warnings", encoding="utf-8")
    with pytest.raises(webbuild.BuildError, match="1 fatal error"):
        previews._result(version)


@pytest.mark.asyncio
async def test_closing_a_locked_worker_keeps_the_loop_responsive(paper, monkeypatch):
    previews = coordinator(paper)
    running, release = threading.Event(), threading.Event()

    def wait_for_worker(project_id):
        running.set()
        assert release.wait(3)

    monkeypatch.setattr(webbuild, "close_project", wait_for_worker)
    close = asyncio.create_task(previews.close())
    assert await asyncio.to_thread(running.wait, 2)
    assert previews.closed and not close.done()
    release.set()
    await asyncio.wait_for(close, 2)


def test_empty_failed_conversion_does_not_replace_a_readable_paper(tmp_path):
    page = tmp_path / "index.html"
    page.write_text('<article class="ltx_document">\n</article>')
    with pytest.raises(webbuild.BuildError, match="1 missing file"):
        webbuild._check_conversion(tmp_path, "1 error; 1 missing file")
    webbuild._check_conversion(tmp_path, "1 warning")
    page.write_text('<article class="ltx_document"><p>Still readable</p></article>')
    webbuild._check_conversion(tmp_path, "1 error; 1 missing file")


def test_affected_documents_preserve_unknown_input_fallback_and_deduplicate_paths():
    seen = []

    def owners(path, names):
        seen.append(path)
        return names[:1] if path.endswith(".tex") else []

    names = ["visible.tex", "appendix.tex"]
    assert webpreviews.affected_documents(["new.tex", "new.tex"], names, owners) == names[:1]
    assert seen == ["new.tex"]
    assert webpreviews.affected_documents(["scratch.md"], names, owners) == []
    assert webpreviews.affected_documents([], names, owners) == names
