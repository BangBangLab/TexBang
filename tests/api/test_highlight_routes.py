"""Review transactions, live source anchors, and both MCP transports."""
import asyncio
import json
import sys
import tempfile
from pathlib import Path

import pytest

from nexttex.harness.sandbox_exec import PreparedHarnessExec
from nexttex.highlights.layout import Hit, Layout
from nexttex.highlights.source import Source, Span
from server import main, harness_mcp


@pytest.fixture
def review(client, opened, project_dir):
    pid = opened["id"]
    url = f"/api/projects/{pid}/highlights"
    text = (project_dir / "main.tex").read_text()
    src = Source(text)
    start = text.index("document")
    short = Span(start, start + len("document"))
    long = Span(src.bounds(3)[0], src.bounds(18)[1])

    def seed():
        session = main.session_for(pid)
        layout = Layout({"main.tex": src})
        layout.hits = [Hit("main.tex", span, [i]) for i, span in enumerate((short, long))]
        session.highlight_layouts["test"] = (session.collab.file_id_for("main.tex"), layout)

    client.portal.call(seed)
    token = client.post(f"/api/projects/{pid}/agent-tokens", json={
        "agentName": "Revision test", "scopes": ["read", "write"]}).json()["token"]

    def gesture(op, mark=None, status=200, **kw):
        data = {"document": "main.tex", "layout": "test", "op": op, **kw}
        if mark:
            data.update(id=mark["id"], revision=mark["revision"])
        reply = client.post(url, json=data)
        assert reply.status_code == status, reply.text
        return reply.json()

    def list_marks():
        return client.get(url, params={"document": "main.tex", "layout": "test"}).json()["highlights"]

    def call(tool="list_highlights", *, fails=False, **args):
        reply = client.post(f"/api/mcp/{pid}", headers={"Authorization": f"Bearer {token}"}, json={
            "jsonrpc": "2.0", "id": 7, "method": "tools/call",
            "params": {"name": "texbang_" + tool, "arguments": args},
        })
        result = reply.json()["result"]
        assert result["isError"] == fails, result
        assert [item["type"] for item in result["content"]] == ["text"]
        if not fails:
            return json.loads(result["content"][0]["text"])

    return gesture, list_marks, call


def test_first_drag_resize_remove_and_each_undo(review):
    act, marks, call = review
    create = act("create", hits=[0])
    assert create["mark"] == marks()[0]
    [first] = call()["highlights"]
    assert first["comment"] is None and first["author"] == "user"
    [position] = first["ranges"]
    assert position["selectedText"] == "document" and position["startColumn"] == 5
    assert "hits" not in position
    resize = act("resize", first, hits=[1])
    assert resize["mark"] == marks()[0]
    [long] = call()["highlights"][0]["ranges"]
    assert long["head"][0].startswith("3 | ") and long["tail"][-1].startswith("18 | ")
    assert len(long["head"]) == len(long["tail"]) == 5
    act("comment", marks()[0], comment="写得更精确")
    clear = act("clear", marks()[0])
    assert marks()[0]["comment"] is None
    delete = act("delete", marks()[0])
    assert not marks()
    for step in (delete, clear, resize, create):
        act("undo", undo=step["undo"])
        if step == clear:
            assert marks()[0]["comment"] == "写得更精确"
        if step == resize:
            assert marks()[0]["ranges"][0]["hits"] == [0]
    assert not marks()
    act("undo", undo=create["undo"], status=409)


def test_source_selection_is_literal_and_uses_the_same_review_transaction(review):
    act, marks, call = review
    first = dict(line=1, column=5, text="document")
    # No layout key or successful build is needed. A partial word must
    # not borrow the geometry of the full word.
    create = act("source", file="main.tex", selections=[dict(first, column=6, text="ocu")], layout="")
    [short] = marks()
    assert short["ranges"][0]["hits"] == []
    assert short["ranges"][0]["optionalPreview"] is True
    [public] = call()["highlights"]
    assert public["ranges"][0]["selectedText"] == "ocu"
    assert "optionalPreview" not in public["ranges"][0]
    act("undo", undo=create["undo"])
    act("source", file="main.tex", selections=[first], layout="")
    [whole] = marks()
    assert whole["ranges"][0]["hits"] == [0]
    act("comment", whole, comment="请保留原文")
    [updated] = call()["highlights"]
    assert updated["comment"] == "请保留原文"
    act("delete", updated)
    act("create", hits=[0])
    assert call()["highlights"][0]["ranges"] == updated["ranges"]


def test_source_gesture_verifies_every_range_and_preserves_unicode_and_whitespace(review):
    act, marks, call = review
    line = "% 📝前  注释 $x$  "
    call("edit_file", path="main.tex", old_text="% A document to start",
         new_text=line+"\n% A document to start", compile=False)
    parts = [dict(line=1, column=5, text="  注释 $x$  \n"), dict(line=2, column=5, text="doc")]
    for selections, status in [([], 400), ([parts[0], parts[0]], 400),
                               ([parts[0], dict(parts[1], text="other")], 409),
                               ([dict(parts[0], column=0)], 422)]:
        act("source", file="main.tex", selections=selections, status=status)
        assert not marks()
    gesture = act("source", file="main.tex", selections=parts)
    [mark] = call()["highlights"]
    assert [r["selectedText"] for r in mark["ranges"]] == [s["text"] for s in parts]
    assert mark["ranges"][0]["startColumn"] == 5
    call("edit_file", path="main.tex", old_text="% 📝", new_text="% prefix\n% 📝", compile=False)
    [moved] = call()["highlights"]
    assert [r["startLine"] for r in moved["ranges"]] == [2, 3]
    assert [r["selectedText"] for r in moved["ranges"]] == [s["text"] for s in parts]
    act("undo", undo=gesture["undo"])
    assert not marks()


def test_agent_completion_checks_revisions_and_rebuilds_the_box(review, project_dir):
    act, marks, call = review
    act("create", hits=[0])
    [old] = marks()
    act("comment", old, comment="改成中文")
    [mark] = marks()
    replacement = dict(file="main.tex", startLine=1, endLine=1, startColumn=5, endColumn=7, text="稿件")
    args = dict(highlightId=mark["id"], expectedRevision=mark["revision"], replacements=[replacement])
    call("complete_highlight", fails=True, **args)
    call("edit_file", path="main.tex", old_text="A document to start", new_text="A 稿件 to start", compile=False)
    call("complete_highlight", fails=True, **dict(args, expectedRevision=old["revision"]))
    assert call()["highlights"][0]["ranges"][0]["selectedText"] == "稿件"
    done = call("complete_highlight", **args, comment="Done")
    assert done["id"] == old["id"]
    [agent] = marks()
    assert agent["author"] == "agent" and agent["comment"] == "Done"
    call("complete_highlight", fails=True, **args)
    act("delete", agent, status=409)
    act("return", agent)
    [again] = marks()
    assert again["author"] == "user" and again["id"] == done["id"] and again["comment"] is None
    act("comment", again, comment="请删除")
    again = marks()[0]
    call("complete_highlight", highlightId=again["id"], expectedRevision=again["revision"],
         replacements=[dict(replacement, deleted=True)], comment="Deleted")
    [deleted] = call()["highlights"]
    assert deleted["ranges"][0]["element"]["type"] == "gap"
    act("create", hits=[1])
    act("acceptAll", visible={deleted["id"]: deleted["revision"]})
    [user] = marks()
    assert user["author"] == "user" and "稿件" in (project_dir / "main.tex").read_text()


def test_no_highlight_route_or_agent_can_escape_the_project(client, opened, review):
    act, marks, call = review
    url = f"/api/projects/{opened['id']}/highlights"
    act("create", hits=[0])
    [mark] = marks()
    for name in ("../outside.tex", "/etc/passwd", ".nexttex/private.tex"):
        assert client.get(url, params={"document": name}).status_code in (400, 403, 404)
        assert client.post(url, json={"document": name, "op": "create"}).status_code in (400, 403, 404)
        assert client.post(url, json={"document": "main.tex", "op": "source", "file": name,
                                      "selections": [dict(line=1, column=1, text="x")]}).status_code in (400, 403, 404)
        assert client.post(url + "/layout", json={"document": name}).status_code in (400, 403, 404)
        call(document=name, fails=True)
        call("complete_highlight", highlightId=mark["id"], expectedRevision=mark["revision"],
             replacements=[dict(file=name, startLine=1, endLine=1)], fails=True)
    assert marks() == [mark]


@pytest.mark.skipif(not hasattr(asyncio, "start_unix_server"), reason="Unix Harness")
def test_local_client_gets_only_the_two_project_highlight_tools(client, opened, review):
    act, _, _ = review
    act("create", hits=[0])

    async def request():
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            prepared = PreparedHarnessExec(["codex"], {}, folder, False, home)
            await harness_mcp.attach(prepared, opened["id"], "codex")
            try:
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, "-I", str(home / "review.py"), stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE)
                messages = [
                    {"method": "tools/list"},
                    {"method": "tools/call", "params": {"name": "texbang_list_highlights"}},
                    {"method": "tools/call", "params": {"name": "texbang_write_file"}},
                ]
                wire = "".join(json.dumps(dict(m, jsonrpc="2.0", id=i)) + "\n" for i, m in enumerate(messages))
                out, _ = await asyncio.wait_for(proc.communicate(wire.encode()), 10)
                return [json.loads(line) for line in out.splitlines()]
            finally:
                prepared.cleanup()

    listing, read, refused = client.portal.call(request)
    assert {t["name"] for t in listing["result"]["tools"]} == {"texbang_list_highlights", "texbang_complete_highlight"}
    completion = next(t for t in listing["result"]["tools"] if t["name"] == "texbang_complete_highlight")
    assert "complete revised unit" in completion["description"] and "inline math" in completion["description"]
    assert json.loads(read["result"]["content"][0]["text"])["highlights"][0]["comment"] is None
    assert refused["error"]["code"] == -32601


def test_stale_html_uses_the_version_the_reader_saw_before_the_first_drag(
        client, opened, project_dir, review, tmp_path, monkeypatch):
    from nexttex import webbuild, webmap
    from nexttex.highlights.source import digest

    act, _, call = review
    pid = opened["id"]
    url = f"/api/projects/{pid}/highlights"
    build = "a" * 64
    directory = tmp_path / "html"
    (directory / build).mkdir(parents=True)
    monkeypatch.setattr(webbuild, "store", lambda _pid: directory)
    text = (project_dir / "main.tex").read_text()
    line = next(n for n, row in enumerate(text.splitlines(), 1) if "documentclass" in row)
    webmap.private_map(directory / build, "main.tex").write_text(json.dumps({
        "build": build, "document": "main.tex",
        "sources": {"4": {"path": "main.tex", "sha256": digest(text)}},
    }))
    assert client.get(url, params={"document": "main.tex", "version": build}).status_code == 200
    call("edit_file", path="main.tex", old_text="A document to start", new_text="New\n% A document to start",
         compile=False)
    mapped = client.post(url + "/layout", json={
        "document": "main.tex", "htmlBuild": build, "blocks": [
            dict(tag="4", line=line, endLine=line, kind="text", text="article"),
        ],
    })
    assert mapped.status_code == 200, mapped.text
    act("create", hits=[0], layout=mapped.json()["key"])
    [span] = call()["highlights"][0]["ranges"]
    assert span["startLine"] == line + 1 and span["selectedText"] == "article"


def test_distinct_roots_and_scopes_cannot_mutate_one_anothers_marks(client, opened, review):
    act, marks, call = review
    pid = opened["id"]
    act("create", hits=[0])
    [user] = marks()
    call("write_file", path="other.tex", text="Other main document", compile=False)
    assert not call(document="other.tex")["highlights"]
    act("source", file="other.tex", selections=[dict(line=1, column=1, text="Other")], status=400)
    act("delete", user, document="other.tex", status=409)
    call("complete_highlight", highlightId=user["id"], expectedRevision=user["revision"],
         replacements=[dict(file="other.tex", startLine=1, endLine=1)], fails=True)
    token = client.post(f"/api/projects/{pid}/agent-tokens", json={
        "agentName": "Read only", "scopes": ["read"]}).json()["token"]
    reply = client.post(f"/api/mcp/{pid}", headers={"Authorization": f"Bearer {token}"}, json={
        "id": 1, "jsonrpc": "2.0", "method": "tools/call",
        "params": {"name": "texbang_complete_highlight", "arguments": {}},
    })
    assert reply.json()["error"]["code"] == -32001
    assert marks() == [user]


def test_original_rectangle_is_private_to_one_layout_and_resize_replaces_the_entire_drag(review):
    act, marks, call = review
    box = dict(page=1, size="", left=.1, top=.2, width=.35, height=.1)
    create = act("create", hits=[0, 1], placement=box)
    [original] = marks()
    assert original["placement"] == box and len(original["ranges"]) == 2
    [public] = call()["highlights"]
    assert "placement" not in public and all("hits" not in r for r in public["ranges"])
    act("resize", original, hits=[0], fragments=[0, 2], status=409)
    act("resize", original, hits=[0], placement=dict(box, width=-.1), status=422)
    resize = act("resize", original, hits=[0], fragments=[0, 1], placement=dict(box, width=.2))
    [smaller] = marks()
    assert smaller["placement"]["width"] == .2 and len(smaller["ranges"]) == 1
    act("undo", undo=resize["undo"])
    assert marks()[0]["placement"] == box
    assert marks()[0]["ranges"] == original["ranges"]
    act("undo", undo=create["undo"])
    assert not marks()


def test_legacy_drag_recovers_only_the_verified_code_gap_and_keeps_resize_and_undo(
        review, client, opened, project_dir):
    from server import highlights
    from server.collab.highlights import anchor
    from server.highlight_layouts import HIT_VERSION

    act, _, call = review
    text = r"脚注可通过 \clist{\footnote{}} 自动编号生成，也可手动添加。"
    begin = r"\begin{document}"
    call("edit_file", path="main.tex", old_text=begin, new_text=begin+"\n"+text+"\n", compile=False)
    pid = opened["id"]
    url = f"/api/projects/{pid}/highlights"
    digest = "a" * 64
    box = dict(page=1, size="", left=.1, top=.2, width=.4, height=.05)

    def seed_old_drag():
        session = main.session_for(pid)
        doc = session.collab.file_id_for("main.tex")
        source = Source((project_dir / "main.tex").read_text())
        start = source.text.index(text)
        first = Span(start, start+5)
        second = Span(start+text.index("自动"), start+text.index("，")+1)
        code = Span(first.b+1, second.a-1)
        layout = Layout({"main.tex": source})
        layout.hits = [Hit("main.tex", s, [i]) for i, s in enumerate((first, code, second))]
        session.highlight_layouts[HIT_VERSION+digest] = (doc, layout)
        return highlights.records(session).change(None, {
            "documentId": doc, "author": "user", "comment": "保留批注",
            "anchors": [anchor(session.collab, "main.tex", s) for s in (first, second)],
            "placement": {"layout": digest, "box": box},
        })

    mark = client.portal.call(seed_old_drag)
    [public] = call()["highlights"]
    assert [r["selectedText"] for r in public["ranges"]] == [text.split("，")[0]+"，"]
    assert public["revision"] == mark["revision"] and public["comment"] == mark["comment"]
    [visible] = client.get(url, params={"document": "main.tex", "layout": HIT_VERSION+digest}).json()["highlights"]
    assert visible["placement"] == box and visible["ranges"][0]["hits"] == [0, 1, 2]
    [thread] = client.get(f"/api/projects/{pid}/comments").json()["threads"]
    assert visible["quote"] == thread["quote"] == text.split("，")[0]+"，"
    act("resize", visible, hits=[1], layout=digest, status=409)
    resize = act("resize", visible, hits=[1], layout=HIT_VERSION+digest)
    assert [r["selectedText"] for r in call()["highlights"][0]["ranges"]] == [r"\clist{\footnote{}}"]
    act("undo", undo=resize["undo"])
    assert call()["highlights"][0]["ranges"] == public["ranges"]
    # An intentional omission in a new drag, an Agent edit, or mismatched
    # original context must never gain source the writer did not select.
    for other in [dict(mark, placement={"layout": HIT_VERSION+digest, "box": box}),
                  dict(mark, author="agent"), dict(mark, placement={}),
                  dict(mark, anchors=[mark["anchors"][0], dict(mark["anchors"][1], before="")])]:
        assert highlights.saved_anchors(other) == other["anchors"]


def test_concurrent_readers_share_one_layout_and_retry_a_failed_build(monkeypatch):
    from types import SimpleNamespace
    from server import highlight_layouts

    session = SimpleNamespace(highlight_layouts={}, highlight_snapshots={}, highlight_builds={})
    attempts = []

    def build(*args):
        attempts.append(1)
        if len(attempts) == 1:
            raise ValueError("bad map")
        layout = Layout({})
        layout.hits = [Hit("p.tex", Span(0, 1), [1, .1, .2, .3, .4])]
        return layout

    monkeypatch.setattr(highlight_layouts, "_pdf", build)

    async def exercise():
        def load():
            return highlight_layouts.load_layout(session, "id", "p.tex", "etag", "", [])

        with pytest.raises(ValueError, match="bad map"):
            await load()
        assert not session.highlight_builds and not session.highlight_layouts
        first, second = await asyncio.gather(load(), load())
        assert first == second == await load()
        assert first["boxes"] == [[1, .1, .2, .3, .4]]
        assert not session.highlight_builds and len(attempts) == 2

    asyncio.run(exercise())


def test_large_coordinates_reach_the_browser_with_or_without_compression(client, opened, monkeypatch):
    from server import highlight_layouts

    mapped = {"key": "test", "boxes": [[1, .125, .25, .25, .125]] * 1000}

    async def large(*args):
        return mapped

    monkeypatch.setattr(highlight_layouts, "load_layout", large)
    url = f"/api/projects/{opened['id']}/highlights/layout"
    for accept in ("gzip", "identity", "gzip;q=0"):
        response = client.post(url, json={"document": "main.tex", "pdfEtag": "test"},
                               headers={"Accept-Encoding": accept})
        assert response.json() == mapped
        assert response.headers.get("Content-Encoding") == ("gzip" if accept == "gzip" else None)


def test_discussion_and_resolved_annotations_stay_out_of_revise(review, client, opened):
    act, marks, call = review
    url = f"/api/projects/{opened['id']}/comments"
    act("source", file="main.tex", selections=[dict(line=1, column=5, text="document")])
    first = marks()[0]
    assert first["purpose"] == "revision" and first["status"] == "open"
    act("comment", first, comment="Clarify this.")
    switched = act("purpose", marks()[0], purpose="discussion")
    [discussion] = marks()
    assert discussion["purpose"] == "discussion" and not call()["highlights"]
    assert client.get(url).json()["threads"][0]["id"] == first["id"]
    call("complete_highlight", fails=True, highlightId=first["id"], expectedRevision=discussion["revision"],
         replacements=[dict(file="main.tex", startLine=1, endLine=1)])
    act("undo", undo=switched["undo"])
    assert call(author="user")["highlights"][0]["comment"] == "Clarify this."
    act("resolve", marks()[0])
    assert not marks() and not call()["highlights"]
    [archived] = client.get(url).json()["threads"]
    assert archived["resolved"]["mine"]
    act("reopen", archived)
    assert marks()[0]["id"] == first["id"] and marks()[0]["messages"][0]["body"] == "Clarify this."


def test_batch_undo_is_atomic_and_never_overwrites_a_reply(review, client, opened):
    act, marks, call = review
    url = f"/api/projects/{opened['id']}/comments"
    for i in range(2):
        act("create", hits=[i])
        act("comment", marks()[-1], comment="Check it.")
        mark = marks()[-1]
        call("complete_highlight", highlightId=mark["id"], expectedRevision=mark["revision"],
             replacements=[dict(file="main.tex", startLine=1, endLine=1)], comment="Checked.")
    assert not call(author="user")["highlights"]
    a, b = marks()
    assert [m["body"] for m in a["messages"]] == ["Check it.", "Checked."]
    act("acceptAll", visible={a["id"]: a["revision"], b["id"]: 1}, status=409)
    assert marks() == [a, b]
    step = act("acceptAll", visible={m["id"]: m["revision"] for m in marks()})
    assert not marks()
    act("undo", undo=step["undo"])
    assert [m["status"] for m in marks()] == ["modified", "modified"]
    back = act("return", marks()[0])
    assert marks()[0]["round"] == 2 and marks()[0]["comment"] is None
    act("undo", undo=back["undo"])
    step = act("acceptAll", visible={m["id"]: m["revision"] for m in marks()})
    assert client.post(f"{url}/{b['id']}/resolve", json={"resolved": False}).is_success
    assert client.post(f"{url}/{b['id']}/reply", json={"body": "One more thing."}).is_success
    act("undo", undo=step["undo"], status=409)
    [remaining] = marks()
    assert remaining["id"] == b["id"] and remaining["messages"][-1]["body"] == "One more thing."


def test_a_suggestion_is_bound_to_the_original_continuous_selection(review, client, opened):
    act, marks, call = review
    part = dict(line=1, column=5, text="document")
    act("source", file="main.tex", selections=[part, dict(line=1, column=14, text="to")])
    act("suggest", marks()[0], suggestion="other", status=400)
    act("source", file="main.tex", selections=[part])
    act("suggest", marks()[1], suggestion="paper")
    key = marks()[1]["id"]
    call("edit_file", path="main.tex", old_text="A document to start", new_text="A manuscript to start", compile=False)
    assert client.post(f"/api/projects/{opened['id']}/comments/{key}/accept").status_code == 400
    assert not marks()[1]["resolved"]


def test_comment_scope_can_discuss_but_cannot_control_revisions(review, client, opened):
    act, marks, call = review
    pid = opened["id"]
    base = f"/api/projects/{pid}"
    token = client.post(base + "/agent-tokens", json={
        "agentName": "Discussion helper", "scopes": ["comment"]}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    act("create", hits=[0])
    [requested] = marks()
    act("create", hits=[1])
    act("purpose", marks()[1], purpose="discussion")
    [_, discussion] = marks()
    answer = client.post(base + "/comments/" + discussion["id"] + "/reply", headers=headers, json={"body": "Discuss"})
    assert answer.is_success
    thread = next(t for t in call("list_comments")["threads"] if t["id"] == discussion["id"])
    assert thread["messages"][0]["agent"] and thread["messages"][0]["name"] == "Discussion helper"
    assert client.post(base + "/comments/" + requested["id"] + "/resolve", headers=headers,
                       json={"resolved": True}).status_code == 400
    assert client.post(base + "/highlights", headers=headers, json={
        "op": "purpose", "document": "main.tex", "id": requested["id"], "revision": 1,
        "purpose": "discussion"}).status_code == 403
    assert [m["id"] for m in call(author="user")["highlights"]] == [requested["id"]]


def test_old_multi_paragraph_drag_restores_balanced_commands_from_saved_context(review, client, opened, project_dir):
    from server import highlights
    from server.collab.highlights import anchor
    from server.highlight_layouts import HIT_VERSION

    act, _, call = review
    paragraphs = [r"学习 \LaTeX 用法，如 \emph{lshort}，详情。", r"请用 \LaTeX 对照 \LaTeX 的写法。"]
    text = "\n\n".join(paragraphs)
    begin = r"\begin{document}"
    call("edit_file", path="main.tex", old_text=begin, new_text=begin+"\n"+text+"\n", compile=False)
    pid = opened["id"]
    digest = "b"*64
    box = dict(page=1, size="", left=.1, top=.2, width=.4, height=.08)

    def seed():
        session = main.session_for(pid)
        doc = session.collab.file_id_for("main.tex")
        source = Source((project_dir / "main.tex").read_text())
        layout = Layout({"main.tex": source})
        fragments = ["学习", "用法，如", "lshort", "，详情。", "请用", "对照", "的写法。"]
        anchors = []
        for word in fragments:
            start = source.text.index(word)
            span = Span(start, start+len(word))
            layout.hits.append(Hit("main.tex", span, [len(anchors)]))
            anchors.append(anchor(session.collab, "main.tex", span))
        session.highlight_layouts[HIT_VERSION+digest] = (doc, layout)
        return highlights.records(session).change(None, {
            "documentId": doc, "author": "user", "comment": "保留批注", "anchors": anchors,
            "placement": {"layout": "2:"+digest, "box": box},
        })

    old = client.portal.call(seed)
    [public] = call()["highlights"]
    assert [r["selectedText"] for r in public["ranges"]] == paragraphs
    assert public["revision"] == old["revision"] and public["comment"] == old["comment"]
    url = f"/api/projects/{pid}/highlights"
    [visible] = client.get(url, params={"document": "main.tex", "layout": HIT_VERSION+digest}).json()["highlights"]
    assert visible["placement"] == box and [r["hits"] for r in visible["ranges"]] == [[0, 1, 2, 3], [4, 5, 6]]
    act("resize", visible, hits=[0], layout="2:"+digest, status=409)
    resize = act("resize", visible, hits=[0], fragments=[0, 1], layout=HIT_VERSION+digest)
    assert call()["highlights"][0]["ranges"][0]["selectedText"] == "学习"
    act("undo", undo=resize["undo"])
    assert call()["highlights"][0]["ranges"] == public["ranges"]
    # The same evidence from a new gesture or a mismatched context cannot
    # authorize filling the gaps between deliberately disjoint fragments.
    current = dict(old, placement={"layout": HIT_VERSION+digest, "box": box})
    assert highlights.saved_anchors(current) == old["anchors"]
    first, second = old["anchors"][:2]
    for right in (dict(second, before=""), dict(second, sha="changed"), dict(second, fileId="other")):
        assert highlights.saved_anchors(dict(old, anchors=[first, right])) == [first, right]
