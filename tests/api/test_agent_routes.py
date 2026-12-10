"""The agent's routes, driven by the scripted stand-in.

Waiting is on the agent rather than on the event stream: a turn can finish
before a subscriber arrives, and a test that races the thing it measures is
worse than no test.  What the turn *did* is read back from the transcript,
which is what the panel itself replays after a reload.
"""

import pytest

from conftest import use_script, wait_idle


def transcript(client, project_id):
    return client.post(f"/api/projects/{project_id}/open").json()["transcript"]


# -- the model picker -------------------------------------------------------
def test_changing_the_model_does_not_500(client, opened):
    """Setting the *same* model twice returned 200, which is how a broken
    switch survived being used."""
    response = client.post(
        f"/api/projects/{opened['id']}/agent/model", json={"model": "claude-sonnet-5"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["model"] == "claude-sonnet-5"


def test_the_chosen_model_is_remembered(client, opened):
    client.post(f"/api/projects/{opened['id']}/agent/model",
                json={"model": "claude-opus-5-5"})
    usage = client.get(f"/api/projects/{opened['id']}/agent/usage").json()
    assert usage["model"] == "claude-opus-5-5"


def test_an_unknown_model_is_refused(client, opened):
    response = client.post(
        f"/api/projects/{opened['id']}/agent/model", json={"model": "gpt-9"}
    )
    assert response.status_code == 400


def test_the_default_model_can_be_chosen_back(client, opened):
    client.post(f"/api/projects/{opened['id']}/agent/model",
                json={"model": "claude-opus-5-5"})
    response = client.post(f"/api/projects/{opened['id']}/agent/model",
                           json={"model": ""})
    assert response.status_code == 200
    assert client.get(
        f"/api/projects/{opened['id']}/agent/usage").json()["model"] == ""


# -- a turn -----------------------------------------------------------------
def test_asking_records_the_question_and_the_answer(client, opened):
    client.post(f"/api/projects/{opened['id']}/agent/ask",
                json={"prompt": "What does a label do?"})
    wait_idle(opened["id"])
    items = transcript(client, opened["id"])
    kinds = [item["kind"] for item in items]
    assert kinds[0] == "user" and "claude" in kinds
    assert "label" in "".join(i.get("text", "") for i in items if i["kind"] == "claude")


def test_streamed_text_is_stored_as_one_paragraph(client, opened):
    """The turn arrives in fragments; the transcript keeps prose, not deltas."""
    client.post(f"/api/projects/{opened['id']}/agent/ask", json={"prompt": "hello"})
    wait_idle(opened["id"])
    said = [i for i in transcript(client, opened["id"]) if i["kind"] == "claude"]
    assert len(said) == 1


def test_a_second_question_while_one_is_running_is_refused(client, opened):
    use_script(opened["id"], "slow")
    client.post(f"/api/projects/{opened['id']}/agent/ask", json={"prompt": "one"})
    second = client.post(f"/api/projects/{opened['id']}/agent/ask",
                         json={"prompt": "two"})
    assert second.status_code == 409
    client.post(f"/api/projects/{opened['id']}/agent/interrupt")


def test_a_turn_can_be_interrupted(client, opened):
    use_script(opened["id"], "slow")
    client.post(f"/api/projects/{opened['id']}/agent/ask", json={"prompt": "one"})
    assert client.post(
        f"/api/projects/{opened['id']}/agent/interrupt").status_code == 200
    wait_idle(opened["id"], 2.0)
    assert client.post(f"/api/projects/{opened['id']}/agent/ask",
                       json={"prompt": "after"}).status_code == 200


# -- an edit ----------------------------------------------------------------
def test_an_agent_edit_is_written_versioned_and_recorded(client, opened, project_dir):
    use_script(opened["id"], "edit")
    client.post(f"/api/projects/{opened['id']}/agent/ask", json={"prompt": "add one"})
    wait_idle(opened["id"])

    on_disk = (project_dir / "main.tex").read_text(encoding="utf-8")
    assert "A sentence the scripted agent inserted." in on_disk

    versions = client.get(f"/api/projects/{opened['id']}/history",
                          params={"path": "main.tex"}).json()["versions"]
    assert any(v["by"] == "claude" for v in versions), versions

    edits = [i for i in transcript(client, opened["id"]) if i["kind"] == "edit"]
    assert len(edits) == 1 and edits[0]["path"] == "main.tex"
    assert edits[0]["after"] == on_disk


def test_undoing_an_agent_edit_puts_the_old_text_back(client, opened, project_dir):
    use_script(opened["id"], "edit")
    client.post(f"/api/projects/{opened['id']}/agent/ask", json={"prompt": "add one"})
    wait_idle(opened["id"])
    edit = [i for i in transcript(client, opened["id"]) if i["kind"] == "edit"][0]

    response = client.post(
        f"/api/projects/{opened['id']}/agent/undo",
        json={"path": "main.tex", "before": edit["before"], "after": edit["after"],
              "edit_id": edit["id"], "state": "reverted"},
    )
    assert response.json() == {"ok": True}
    assert (project_dir / "main.tex").read_text(encoding="utf-8") == edit["before"]
    again = [i for i in transcript(client, opened["id"]) if i["kind"] == "edit"][0]
    assert again["state"] == "reverted"


def test_an_undo_that_would_clobber_newer_work_refuses(client, opened):
    response = client.post(
        f"/api/projects/{opened['id']}/agent/undo",
        json={"path": "main.tex", "before": "old", "after": "not what is on disk"},
    )
    assert response.status_code == 200
    assert response.json() == {"ok": False, "reason": "changed since"}


def test_a_redo_is_not_recorded_as_an_undo(client, opened, project_dir):
    """Undo and redo call one route with the arguments swapped, and the
    history read 'undid one of Claude's edits' for both."""
    original = (project_dir / "main.tex").read_text(encoding="utf-8")
    client.put(f"/api/projects/{opened['id']}/file",
               json={"path": "main.tex", "text": "edited", "compile": False})
    client.post(f"/api/projects/{opened['id']}/agent/undo",
                json={"path": "main.tex", "before": original, "after": "edited",
                      "state": "reverted"})
    client.post(f"/api/projects/{opened['id']}/agent/undo",
                json={"path": "main.tex", "before": "edited", "after": original,
                      "state": "live"})
    whys = [v["why"] for v in client.get(
        f"/api/projects/{opened['id']}/history",
        params={"path": "main.tex"}).json()["versions"]]
    assert any("undid" in why for why in whys), whys
    assert any("put" in why or "redid" in why for why in whys), whys


# -- permission -------------------------------------------------------------
def test_a_permission_request_waits_for_an_answer(client, opened):
    use_script(opened["id"], "permission")
    client.post(f"/api/projects/{opened['id']}/agent/ask", json={"prompt": "run it"})
    import time
    time.sleep(0.6)                       # the script reaches the card quickly
    asked = [i for i in transcript(client, opened["id"]) if i["kind"] == "permission"]
    assert len(asked) == 1
    assert client.post(f"/api/projects/{opened['id']}/agent/permission",
                       json={"id": asked[0]["id"], "decision": "allow"}
                       ).json() == {"resolved": True}
    wait_idle(opened["id"])
    answered = [i for i in transcript(client, opened["id"])
                if i["kind"] == "permission"][0]
    assert answered["decision"] == "allow"


def test_an_unknown_decision_is_refused(client, opened):
    response = client.post(f"/api/projects/{opened['id']}/agent/permission",
                           json={"id": "nope", "decision": "maybe"})
    assert response.status_code == 400


def test_answering_a_card_that_is_gone_says_so(client, opened):
    response = client.post(f"/api/projects/{opened['id']}/agent/permission",
                           json={"id": "perm-does-not-exist", "decision": "allow"})
    assert response.json() == {"resolved": False}


# -- usage ------------------------------------------------------------------
def test_usage_accumulates_over_turns(client, opened):
    before = client.get(f"/api/projects/{opened['id']}/agent/usage").json()["usage"]
    client.post(f"/api/projects/{opened['id']}/agent/ask", json={"prompt": "one"})
    wait_idle(opened["id"])
    after = client.get(f"/api/projects/{opened['id']}/agent/usage").json()["usage"]
    assert after["turns"] == before["turns"] + 1


def test_the_model_list_is_offered_with_usage(client, opened):
    body = client.get(f"/api/projects/{opened['id']}/agent/usage").json()
    assert [entry["id"] for entry in body["models"]][0] == ""
    assert all({"id", "name", "note"} <= set(entry) for entry in body["models"])


# -- switching providers ----------------------------------------------------
@pytest.fixture
def back_to_claude(client):
    """Whichever provider a test chooses, the next one starts on Claude.

    The choice is written to the config file, so without this a test that
    switches to OpenAI silently changes what every test after it is
    testing.
    """
    yield
    client.post("/api/agent/provider", json={"provider": "claude"})


def test_a_claude_model_is_not_carried_over_to_codex(client, opened, back_to_claude):
    """A model chosen for one harness means nothing to another."""
    client.post("/api/agent/provider", json={"provider": "claude"})
    client.post(f"/api/projects/{opened['id']}/agent/model",
                json={"model": "claude-opus-5-5"})
    res = client.post(
        "/api/agent/provider", json={"provider": "codex", "key": "sk-test", "authMode": "api_key"}
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert not (body.get("model") or "").startswith("claude-")


def test_a_codex_model_is_not_carried_back_to_claude(client, back_to_claude):
    """Switching from CodeX back to Claude clears any CodeX model id."""
    from server.main import SETTINGS

    res = client.post(
        "/api/agent/provider",
        json={"provider": "codex", "key": "sk-test", "authMode": "api_key", "model": "gpt-5.4"},
    )
    assert res.status_code == 200, res.text
    assert SETTINGS.model == "gpt-5.4"
    res2 = client.post("/api/agent/provider", json={"provider": "claude"})
    assert res2.status_code == 200, res2.text
    assert not SETTINGS.model.startswith("gpt-")


def test_the_model_menu_follows_the_provider(client, opened, back_to_claude):
    res = client.post(
        "/api/agent/provider", json={"provider": "dsh", "key": "sk-test", "authMode": "api_key"}
    )
    assert res.status_code == 200, res.text
    body = client.get(f"/api/projects/{opened['id']}/agent/usage").json()
    ids = [entry["id"] for entry in body["models"]]
    assert ids[0] == ""
    assert not any(i.startswith("claude-") for i in ids)
    assert "deepseek-v4-flash" in ids


def test_a_non_claude_model_is_refused_while_claude_account_is_chosen(client, opened, back_to_claude):
    client.post("/api/agent/provider", json={"provider": "claude", "authMode": "account"})
    response = client.post(
        f"/api/projects/{opened['id']}/agent/model",
        json={"model": "gpt-5.4"},
    )
    assert response.status_code == 400


def test_an_unlisted_codex_model_is_allowed(client, opened, back_to_claude):
    """CodeX ships new models and custom relay ids frequently, so unlisted ids go through."""
    res = client.post(
        "/api/agent/provider", json={"provider": "codex", "key": "sk-test", "authMode": "api_key"}
    )
    assert res.status_code == 200, res.text
    response = client.post(
        f"/api/projects/{opened['id']}/agent/model",
        json={"model": "gpt-5-something"},
    )
    assert response.status_code == 200, response.text


def test_removed_openai_provider_is_rejected(client, back_to_claude):
    """Bang Harness (openai) has been retired in favour of the four CLI harnesses."""
    res = client.post("/api/agent/provider", json={"provider": "openai", "key": "sk-test"})
    assert res.status_code == 400


def test_a_turn_that_vanishes_mid_answer_still_ends(client, opened):
    """The incident, driven through the routes.

    A turn that stops with no result and nothing raised used to leave the
    server idle and the browser thinking for ever: the composer disabled,
    the follow-up queued behind a state that would never change, and Stop a
    no-op because there was no turn left to interrupt.
    """
    project_id = opened["id"]
    response = client.post(
        f"/api/projects/{project_id}/agent/ask",
        json={"prompt": "#script:vanish\nwhat is this error?"},
    )
    assert response.status_code == 200, response.text
    wait_idle(project_id)

    # A second question is accepted, which is the observable proof that the
    # first one really ended: `ask` raises 409 while a turn is running, so
    # a wedged turn would fail here.
    again = client.post(
        f"/api/projects/{project_id}/agent/ask",
        json={"prompt": "#script:reply\nand now?"},
    )
    assert again.status_code == 200, again.text
    wait_idle(project_id)
    assert not client.get(f"/api/projects/{project_id}/agent/usage").json()["busy"]


# -- past conversations ------------------------------------------------------
def test_a_filed_conversation_can_be_listed_and_read_back(client, opened):
    # "New conversation" filed the old one under a timestamp, the server
    # returned the name, the browser threw it away, and no route listed
    # them: a past conversation was reachable only by finding the file.
    pid = opened["id"]
    client.post(f"/api/projects/{pid}/agent/ask",
                json={"prompt": "what did the first draft say"})
    wait_idle(pid)
    reset = client.post(f"/api/projects/{pid}/agent/reset")
    assert reset.status_code == 200, reset.text
    name = reset.json()["archived"]
    assert name

    listed = client.get(f"/api/projects/{pid}/agent/archives")
    assert listed.status_code == 200, listed.text
    archives = listed.json()["archives"]
    assert [entry["name"] for entry in archives] == [name]
    # A title, because fifty timestamps is not a list anybody can pick from.
    assert archives[0]["title"] == "what did the first draft say"
    assert archives[0]["stamp"]

    read = client.get(f"/api/projects/{pid}/agent/archives/{name}")
    assert read.status_code == 200, read.text
    kinds = [item["kind"] for item in read.json()["items"]]
    assert "user" in kinds and "claude" in kinds


def test_only_an_archive_can_be_read_through_the_archive_route(client, opened):
    pid = opened["id"]
    # A name that is not the shape an archive has, whether or not a file
    # by that name exists, and a well-formed name with nothing behind it.
    for name in ("transcript.jsonl", "..%2F..%2Fmain.tex", "transcript-20260101-000000.jsonl"):
        answer = client.get(f"/api/projects/{pid}/agent/archives/{name}")
        assert answer.status_code == 404, (name, answer.text)


def test_a_past_conversation_is_continued_with_its_session(client, opened):
    """Continue files the live conversation away and makes the chosen one
    live again, with the session id it remembers by and its name."""
    from server import main as server_main

    pid = opened["id"]
    client.post(f"/api/projects/{pid}/agent/ask", json={"prompt": "Tighten the abstract"})
    wait_idle(pid)
    agent = server_main.SESSIONS[pid].agent
    kept_id = agent.session_id
    first = client.post(f"/api/projects/{pid}/agent/reset").json()["archived"]
    client.post(f"/api/projects/{pid}/agent/ask", json={"prompt": "Now the methods"})
    wait_idle(pid)

    listed = client.get(f"/api/projects/{pid}/agent/archives").json()["archives"]
    assert listed[0]["conversation"] == "Tighten the abstract" and listed[0]["resumable"]

    answer = client.post(f"/api/projects/{pid}/agent/archives/{first}/continue")
    assert answer.status_code == 200, answer.text
    assert answer.json()["remembered"] is True
    assert agent.session_id == kept_id
    items = client.post(f"/api/projects/{pid}/open").json()["transcript"]
    assert [i["text"] for i in items if i["kind"] == "user"] == ["Tighten the abstract"]
    assert items[-1] == {**items[-1], "kind": "notice",
                         "text": "Continued. Claude remembers this conversation."}
    # The conversation it replaced is now the one filed away.
    now = client.get(f"/api/projects/{pid}/agent/archives").json()["archives"]
    assert [entry["conversation"] for entry in now] == ["Now the methods"]
    session = client.get(f"/api/projects/{pid}/agent/session").json()
    assert session["autoName"] == "Tighten the abstract"
    assert session["sessionName"].endswith(": Tighten the abstract")


def test_a_past_conversation_is_renamed_and_deleted(client, opened):
    pid = opened["id"]
    client.post(f"/api/projects/{pid}/agent/ask", json={"prompt": "first"})
    wait_idle(pid)
    name = client.post(f"/api/projects/{pid}/agent/reset").json()["archived"]
    renamed = client.post(f"/api/projects/{pid}/agent/archives/{name}/rename",
                          json={"title": "Chapter 3 figures"})
    assert renamed.status_code == 200 and renamed.json()["conversation"] == "Chapter 3 figures"
    assert client.get(f"/api/projects/{pid}/agent/archives").json()["archives"][0]["named"]
    assert client.delete(f"/api/projects/{pid}/agent/archives/{name}").status_code == 200
    assert client.get(f"/api/projects/{pid}/agent/archives").json()["archives"] == []


@pytest.mark.parametrize("name", ["transcript.jsonl", "..%2F..%2Fmain.tex", "..%2Ftranscript.jsonl",
                                  "transcript-20260101-000000.jsonl"])
def test_only_an_archive_can_be_renamed_deleted_or_continued(client, opened, name):
    """Path escape: each route takes an archive's name, and a name outside
    the shape `archive()` writes is refused before anything is opened. An
    encoded slash never reaches the route at all, which is a refusal too."""
    from server import main as server_main

    pid = opened["id"]
    client.post(f"/api/projects/{pid}/agent/ask", json={"prompt": "keep me"})
    wait_idle(pid)
    session = server_main.SESSIONS[pid]
    live = session.transcript.path.read_text()
    main = session.project.root / "main.tex"
    before = main.read_text() if main.exists() else None
    refused = (404, 405)
    assert client.post(f"/api/projects/{pid}/agent/archives/{name}/rename",
                       json={"title": "x"}).status_code in refused
    assert client.delete(f"/api/projects/{pid}/agent/archives/{name}").status_code in refused
    assert client.post(f"/api/projects/{pid}/agent/archives/{name}/continue").status_code in refused
    assert session.transcript.path.read_text() == live
    assert (main.read_text() if main.exists() else None) == before
