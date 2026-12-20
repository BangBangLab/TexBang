"""Reduced wire transcripts from the CLI protocols. No subprocess or account."""

from __future__ import annotations

from pathlib import Path

import pytest

from nexttex.harness.gui_protocol import Attachment, Batch, GuiProtocol, make_protocol


ROOT = Path("/paper")
IMAGE = Attachment("plot.png", "/paper/.nexttex/attachments/plot.png", "image/png", b"image")


def rpc_ok(protocol: GuiProtocol, sent: dict, **result) -> Batch:
    return protocol.receive({"id": sent["id"], "result": result})


def control_ok(protocol: GuiProtocol, sent: dict, **data) -> Batch:
    return protocol.receive({
        "type": "control_response",
        "response": {"subtype": "success", "request_id": sent["request_id"], "response": data},
    })


def ready(provider: str) -> GuiProtocol:
    protocol = make_protocol(provider, ROOT)
    start, = protocol.start().send
    if provider == "claude":
        assert start["request"]["subtype"] == "initialize"
        boot = control_ok(
            protocol, start, models=[{"value": "x", "displayName": "Model X"}],
            commands=[{"name": "fix-build", "description": "Fix it"}],
        )
        assert boot.events[1]["commands"] == [{"name": "fix-build", "description": "Fix it"}]
    elif provider == "agy":
        assert start["jsonrpc"] == "2.0"
        assert start["params"]["protocolVersion"] == 1
        new, = rpc_ok(protocol, start, protocolVersion=1).send
        assert new["method"] == "session/new"
        assert new["params"] == {"cwd": str(ROOT), "mcpServers": []}
        boot = rpc_ok(protocol, new, sessionId="s", models={
            "availableModels": [{"modelId": "x", "name": "Model X"}], "currentModelId": "x",
        })
    else:
        assert "jsonrpc" not in start
        initialized, new, models = rpc_ok(protocol, start).send
        assert initialized == {"method": "initialized"}
        assert new["method"] == "thread/start"
        assert new["params"]["cwd"] == str(ROOT)
        assert new["params"]["sandbox"] == "workspace-write"
        assert new["params"]["approvalPolicy"] == "on-request"
        assert models["method"] == "model/list"
        assert not rpc_ok(protocol, models, data=[
            {"model": "x", "displayName": "Model X"}, {"model": "hidden", "hidden": True},
        ]).events
        boot = rpc_ok(protocol, new, thread={"id": "s"}, model="x")
    assert protocol.ready and not protocol.busy
    assert boot.events[0]["type"] == "ready"
    assert boot.events[0]["models"] == [{"id": "x", "name": "Model X"}]
    assert protocol.model == "x"
    assert boot.events[0]["mode"] == "auto"
    protocol.models.append({"id": "other", "name": "Alternate"})
    return protocol


@pytest.mark.parametrize("provider", ["codex", "agy", "claude"])
def test_lifecycle_and_native_image_payload(provider):
    protocol = ready(provider)
    turn, = protocol.prompt("Read this", [IMAGE]).send
    with pytest.raises(ValueError):
        protocol.prompt("overlap")
    with pytest.raises(ValueError):
        protocol.configure("model", "x")
    with pytest.raises(ValueError):
        protocol.respond("stale", "allow")
    if provider == "codex":
        assert turn["params"]["input"][1] == {"type": "localImage", "path": IMAGE.path}
        # Stop immediately, before the server assigns a turn id.
        assert not protocol.cancel().send
        cancel, = rpc_ok(protocol, turn, turn={"id": "t"}).send
        assert cancel["method"] == "turn/interrupt"
        assert cancel["params"] == {"threadId": "s", "turnId": "t"}
        assert not protocol.receive({"method": "turn/started", "params": {"turn": {"id": "t"}}}).send
        done = protocol.receive({"method": "turn/completed", "params": {"turn": {"status": "interrupted"}}})
    elif provider == "agy":
        assert turn["params"]["prompt"][1] == {"type": "image", "mimeType": "image/png", "data": "aW1hZ2U="}
        assert protocol.cancel().send == [{
            "jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "s"},
        }]
        done = rpc_ok(protocol, turn, stopReason="cancelled")
    else:
        assert turn["message"]["content"][1]["source"] == {
            "type": "base64", "media_type": "image/png", "data": "aW1hZ2U=",
        }
        assert protocol.cancel().send[0]["request"]["subtype"] == "interrupt"
        done = protocol.receive({"type": "result", "subtype": "error_during_execution"})
    assert done.events[-1] == {"type": "done", "status": "interrupted"}
    assert not protocol.busy
    assert not protocol.cancel().send
    assert protocol.prompt("again").send


@pytest.mark.parametrize("provider", ["codex", "agy", "claude"])
def test_model_change_is_ordered_before_new_prompt(provider):
    protocol = ready(provider)
    batch = protocol.prompt("prompt", model="other")
    change, = batch.send
    if provider == "codex":
        assert change["params"]["model"] == "other"
    elif provider == "agy":
        assert change["method"] == "session/set_model"
        batch = rpc_ok(protocol, change)
        assert batch.send[0]["method"] == "session/prompt"
    else:
        assert change["request"] == {"subtype": "set_model", "model": "other"}
        batch = control_ok(protocol, change)
        assert batch.send[0]["type"] == "user"
    assert batch.events[0]["model"] == protocol.model == "other"


@pytest.mark.parametrize("provider", ["agy", "claude"])
def test_failed_model_switch_never_sends_the_prompt_to_a_different_model(provider):
    protocol = ready(provider)
    change, = protocol.prompt("private prompt", model="other").send
    if provider == "agy":
        failed = protocol.receive({"id": change["id"], "error": {"message": "No model"}})
    else:
        failed = protocol.receive({"type": "control_response", "response": {
            "request_id": change["request_id"], "subtype": "error", "error": "No model",
        }})
    assert not failed.send and protocol.model == "x"
    assert failed.events[0]["switching"] is False
    assert failed.events[-1] == {"type": "done", "status": "failed", "message": "No model"}
    assert not protocol.busy


def test_codex_thread_isolation_streaming_tool_lifecycle_and_aggregate_diff():
    protocol = ready("codex")
    turn, = protocol.prompt("fix").send
    rpc_ok(protocol, turn, turn={"id": "t"})
    item = {
        "id": "1", "type": "commandExecution", "command": "cat main.tex",
        "commandActions": [{"type": "read", "path": str(ROOT / "main.tex")}],
    }
    messages = [
        ("item/started", {"item": item}),
        ("item/completed", {"item": {**item, "status": "completed", "aggregatedOutput": "sample"}}),
        ("item/agentMessage/delta", {"itemId": "a", "delta": "other", "threadId": "foreign"}),
        ("item/agentMessage/delta", {"itemId": "a", "delta": "hello"}),
        ("item/reasoning/textDelta", {"delta": "private"}),
        ("item/completed", {"item": {"id": "a", "type": "agentMessage", "text": "hello"}}),
        ("turn/diff/updated", {"diff": "+a"}),
        ("thread/tokenUsage/updated", {"tokenUsage": {"total": {"inputTokens": 4, "outputTokens": 1}}}),
        ("turn/completed", {"turn": {"id": "earlier", "status": "completed"}}),
        ("turn/completed", {"turn": {"id": "t", "status": "completed"}}),
    ]
    events = [
        event for method, params in messages
        for event in protocol.receive({"method": method, "params": params}).events
    ]
    assert [e["type"] for e in events] == ["tool", "tool", "text", "diff", "usage", "done"]
    assert events[0]["path"] == "main.tex" and events[0]["status"] == "running"
    assert events[1]["status"] == "completed" and events[1]["output"] == "sample"
    assert events[2]["text"] == "hello" and events[3]["diff"] == "+a"
    assert events[4]["inputTokens"] == 4 and events[5]["status"] == "completed"


def test_codex_multi_file_edits_supply_distinct_project_paths_for_the_summary():
    protocol = ready("codex")
    protocol.prompt("edit")

    def edit(*paths):
        item = {"type": "fileChange", "id": "patch", "changes": [{"path": p} for p in paths]}
        return protocol.receive({"method": "item/completed", "params": {"item": item}}).events[0]

    patch = edit("/paper/one, two.tex", "three.tex", "./three.tex")
    assert patch["path"] == "one, two.tex"
    assert patch["paths"] == ["one, two.tex", "three.tex"]
    assert edit("main.tex", "../outside.tex")["paths"] == []
    assert edit("main.tex", "x" * 4096)["paths"] == []
    assert "paths" not in edit("one.tex")


def test_codex_permission_and_question_are_correlated_and_one_shot():
    protocol = ready("codex")
    protocol.configure("mode", "ask")
    protocol.prompt("run")
    ask = protocol.receive({
        "id": 42, "method": "item/commandExecution/requestApproval", "params": {"command": "build"},
    }).events[0]
    assert ask["detail"] == "build"
    assert protocol.respond(ask["id"], "deny").send == [{"id": 42, "result": {"decision": "decline"}}]
    with pytest.raises(ValueError):
        protocol.respond(ask["id"], "allow")
    question = protocol.receive({
        "id": 43, "method": "item/tool/requestUserInput",
        "params": {"questions": [{"id": "style", "question": "Which?", "options": [{"label": "a"}]}]},
    }).events[0]
    assert question["questions"] == [{"id": "style", "question": "Which?", "options": ["a"]}]
    reply = protocol.respond(question["id"], "allow", {"style": "a", "extra": "discard"})
    assert reply.send[0]["result"] == {"answers": {"style": {"answers": ["a"]}}}
    assert reply.events == [{"type": "answered", "id": question["id"]}]


def test_agy_partial_updates_preserve_path_and_produce_a_diff():
    protocol = ready("agy")
    prompt, = protocol.prompt("edit").send
    updates = [
        {"sessionUpdate": "available_commands_update", "availableCommands": [{"name": "goal"}]},
        {"sessionUpdate": "tool_call", "toolCallId": "t", "name": "write_file", "kind": "edit",
         "locations": [{"path": str(ROOT / "main.tex")}], "status": "in_progress"},
        {"sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "completed", "content": [
            {"type": "diff", "path": "main.tex", "oldText": "old", "newText": "new"}]},
        {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "private"}},
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "done"}},
    ]
    events = [event for update in updates for event in protocol.receive({
        "method": "session/update", "params": {"sessionId": "s", "update": update},
    }).events]
    assert [e["type"] for e in events] == ["commands", "tool", "tool", "diff", "text"]
    assert events[2]["path"] == "main.tex" and events[2]["name"] == "write_file"
    assert "-old\n+new" in events[3]["diff"]
    assert rpc_ok(protocol, prompt, stopReason="end_turn").events[-1]["status"] == "completed"


@pytest.mark.parametrize("decision, expected", [("allow", "once"), ("deny", "reject")])
def test_agy_never_grants_a_persistent_permission(decision, expected):
    protocol = ready("agy")
    protocol.configure("mode", "ask")
    protocol.prompt("run")
    request = {"id": "n", "method": "session/request_permission", "params": {
        "toolCall": {"title": "Run", "rawInput": {"CommandLine": "latexmk main.tex"}},
        "options": [{"kind": "allow_always", "optionId": "always"},
                    {"kind": "allow_once", "optionId": "once"},
                    {"kind": "reject_once", "optionId": "reject"}],
    }}
    permission = protocol.receive(request).events[0]
    assert permission["detail"] == "latexmk main.tex"
    answer = protocol.respond(permission["id"], decision).send[0]
    assert answer["id"] == "n" and answer["jsonrpc"] == "2.0"
    assert answer["result"]["outcome"] == {"outcome": "selected", "optionId": expected}
    request["params"]["options"] = request["params"]["options"][:1]
    permission = protocol.receive(request).events[0]
    answer = protocol.respond(permission["id"], "allow").send[0]
    assert answer["result"]["outcome"] == {"outcome": "cancelled"}


def test_agy_rejects_unsupported_fs_requests_and_handles_form_elicitation():
    protocol = ready("agy")
    protocol.prompt("read")
    unknown = protocol.receive({"method": "fs/read_text_file", "id": 5, "params": {"path": "/etc/passwd"}})
    assert unknown.send[0]["error"]["code"] == -32601
    question = protocol.receive({"id": "6", "method": "elicitation/create", "params": {
        "mode": "form", "message": "Select a font", "requestedSchema": {
            "properties": {"font": {"type": "string", "enum": ["Serif", "Sans"]}},
        },
    }}).events[0]
    assert question["questions"][0]["options"] == ["Serif", "Sans"]
    answer = protocol.respond(question["id"], "allow", {"font": "Sans"})
    assert answer.send[0]["result"] == {"action": "accept", "content": {"font": "Sans"}}


def test_claude_text_stream_has_no_duplicate_final_or_nested_messages():
    protocol = ready("claude")
    protocol.prompt("hi")
    transcript = [
        {"type": "system", "subtype": "init", "session_id": "session"},
        {"type": "stream_event", "event": {"type": "content_block_delta",
         "delta": {"type": "text_delta", "text": "Hi"}}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Hi"}]}},
        {"type": "assistant", "parent_tool_use_id": "other",
         "message": {"content": [{"type": "text", "text": "Nested"}]}},
        {"type": "result", "subtype": "success", "result": "Hi",
         "usage": {"input_tokens": 10, "output_tokens": 2, "cache_read_input_tokens": 4}},
    ]
    events = [e for msg in transcript for e in protocol.receive(msg).events]
    assert events == [
        {"type": "session", "sessionId": "session"}, {"type": "text", "text": "Hi"},
        {"type": "usage", "inputTokens": 14, "outputTokens": 2},
        {"type": "done", "status": "completed"},
    ]


def test_claude_write_and_question_replies_cannot_replace_original_tool_input():
    protocol = ready("claude")
    protocol.configure("mode", "ask")
    protocol.prompt("write")
    args = {"file_path": str(ROOT / "main.tex"), "content": "hello"}
    approval = protocol.receive({"type": "control_request", "request_id": "r1", "request": {
        "subtype": "can_use_tool", "tool_name": "Write", "input": args,
    }}).events[0]
    response = protocol.respond(approval["id"], "allow", {"file_path": "/wrong"})
    assert response.send[0]["response"]["response"] == {"behavior": "allow", "updatedInput": args}
    result = protocol.receive({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t", "content": "Created"},
    ]}, "tool_use_result": {"type": "create", "filePath": "main.tex", "content": "hello"}})
    assert result.events[1]["diff"].endswith("+hello")
    questions = [{"question": "Which font?", "options": [{"label": "Serif"}]}]
    ask = protocol.receive({"type": "control_request", "request_id": "r2", "request": {
        "subtype": "can_use_tool", "tool_name": "AskUserQuestion", "input": {"questions": questions},
    }}).events[0]
    answer = protocol.respond(ask["id"], "allow", {"0": "Serif"})
    updated = answer.send[0]["response"]["response"]["updatedInput"]
    assert updated == {"questions": questions, "answers": {"Which font?": "Serif"}}


@pytest.mark.parametrize("path", ["../secret.tex", ".nexttex/log", ".git/config", "/etc/hosts"])
def test_no_editor_links_outside_the_project(path):
    assert not ready("claude").relative_path(path)


def test_no_fallback_to_arbitrary_external_programs():
    with pytest.raises(ValueError):
        make_protocol("shell", ROOT)


@pytest.mark.parametrize("multi, answer, expected", [
    (False, "Serif", {"q1": "1"}),
    (False, "Custom", {"q1_other": "Custom"}),
    (True, '["Serif","Sans"]', {"q1": ["1", "2"]}),
])
def test_agy_native_question_labels_and_optional_other(multi, answer, expected):
    protocol = ready("agy")
    protocol.prompt("choose")
    options = [{"const": "1", "title": "Serif"}, {"const": "2", "title": "Sans"}]
    choice = (
        {"type": "array", "items": {"anyOf": options}} if multi
        else {"type": "string", "oneOf": options}
    )
    event, = protocol.receive({"id": "6", "method": "elicitation/create", "params": {
        "mode": "form", "requestedSchema": {"properties": {
            "q1": {**choice, "title": "Which font?"}, "q1_other": {"type": "string", "title": "Other"},
        }},
    }}).events
    question, = event["questions"]
    assert question["options"] == ["Serif", "Sans"]
    assert bool(question.get("multiSelect")) == multi
    reply, = protocol.respond(event["id"], "allow", {"q1": answer}).send
    assert reply["result"]["content"] == expected


@pytest.mark.parametrize("provider", ["codex", "claude", "agy"])
def test_auto_approves_only_the_current_tool_and_settings_are_turn_scoped(provider):
    protocol = ready(provider)
    for setting, invalid in (("mode", "bypass"), ("effort", "max"), ("model", "unknown")):
        with pytest.raises(ValueError):
            protocol.configure(setting, invalid)
    with pytest.raises(ValueError):
        protocol.prompt("do not send", model="unknown")
    assert not protocol.busy
    protocol.prompt("edit")
    with pytest.raises(ValueError):
        protocol.configure("mode", "ask")
    if provider == "codex":
        request = {"id": 8, "method": "item/commandExecution/requestApproval", "params": {}}
        batch = protocol.receive(request)
        assert batch.send == [{"id": 8, "result": {"decision": "accept"}}]
        question = {"id": 9, "method": "item/tool/requestUserInput", "params": {
            "questions": [{"id": "topic", "question": "Which topic?"}],
        }}
    elif provider == "agy":
        request = {"id": 8, "method": "session/request_permission", "params": {"options": [
            {"kind": "allow_always", "optionId": "always"}, {"kind": "allow_once", "optionId": "once"},
        ]}}
        batch = protocol.receive(request)
        assert batch.send[0]["result"]["outcome"] == {"outcome": "selected", "optionId": "once"}
        request["params"]["options"].pop()
        assert protocol.receive(request).send[0]["result"]["outcome"] == {"outcome": "cancelled"}
        question = {"id": 9, "method": "elicitation/create", "params": {
            "mode": "form", "requestedSchema": {"properties": {"topic": {"type": "string"}}},
        }}
    else:
        request = {"type": "control_request", "request_id": "8", "request": {
            "subtype": "can_use_tool", "tool_name": "Write", "input": {"file_path": "paper.tex"},
        }}
        batch = protocol.receive(request)
        assert batch.send[0]["response"]["response"] == {
            "behavior": "allow", "updatedInput": {"file_path": "paper.tex"},
        }
        question = {"type": "control_request", "request_id": "9", "request": {
            "subtype": "can_use_tool", "tool_name": "AskUserQuestion",
            "input": {"questions": [{"question": "Which topic?"}]},
        }}
    assert batch.events == []
    assert protocol.receive(question).events[0]["type"] == "question"
    protocol.finish()
    assert protocol.configure("mode", "ask").events[0]["mode"] == "ask"
    assert protocol.configure("mode", "auto").events[0]["mode"] == "auto"


def test_codex_turn_uses_the_selected_effort_and_only_compatible_levels_carry_over():
    protocol = make_protocol("codex", ROOT)
    _, new, models = rpc_ok(protocol, protocol.start().send[0]).send
    rpc_ok(protocol, new, thread={"id": "s"}, model="x")
    catalogue = rpc_ok(protocol, models, data=[
        {"id": key, "defaultReasoningEffort": levels[0],
         "supportedReasoningEfforts": [{"reasoningEffort": level} for level in levels]}
        for key, levels in (("x", ["medium", "high"]), ("y", ["low", "high"]), ("z", ["low"]))
    ])
    assert catalogue.events[0]["effort"] == "medium"
    assert protocol.configure("effort", "high").events[0]["model"] == "x"
    assert protocol.configure("model", "y").events[0]["effort"] == "high"
    protocol.configure("mode", "ask")
    params = protocol.prompt("work").send[0]["params"]
    assert params["effort"] == "high" and params["model"] == "y"
    assert params["approvalPolicy"] == "untrusted" and params["approvalsReviewer"] == "user"
    protocol.finish()
    assert protocol.configure("model", "z").events[0]["effort"] == "low"
    with pytest.raises(ValueError):
        protocol.configure("effort", "high")
    protocol.configure("mode", "auto")
    assert protocol.prompt("again").send[0]["params"]["approvalPolicy"] == "on-request"


def test_claude_waits_for_effort_ack_and_clears_an_incompatible_flag_before_switching():
    protocol = make_protocol("claude", ROOT)
    init = control_ok(protocol, protocol.start().send[0], models=[
        {"value": "x", "supportedEffortLevels": ["low", "high"]},
        {"value": "y", "supportsEffort": False},
    ])
    assert init.events[0]["efforts"] == ["", "low", "high"]
    change, = protocol.configure("effort", "high").send
    assert change["request"] == {"subtype": "apply_flag_settings", "settings": {"effortLevel": "high"}}
    assert protocol.switching and protocol.effort == ""
    with pytest.raises(ValueError):
        protocol.prompt("too soon")
    assert control_ok(protocol, change).events[0]["effort"] == "high"
    clear, = protocol.prompt("go", model="y").send
    assert clear["request"]["settings"] == {"effortLevel": None}
    select, = control_ok(protocol, clear).send
    assert select["request"] == {"subtype": "set_model", "model": "y"}
    sent = control_ok(protocol, select)
    assert sent.events[0]["efforts"] == [] and sent.events[0]["effort"] == ""
    assert sent.send[0]["type"] == "user"


def test_agy_uses_acp_model_families_and_refreshes_levels_after_native_changes():
    def options(model, effort):
        levels = ["low", "high"] if model == "a" else ["low", "medium", "high"]
        return [
            {"id": "model", "type": "select", "currentValue": model, "options": [
                {"value": "a", "name": "Alpha"}, {"value": "b", "name": "Beta"},
            ]},
            {"id": "thought_level", "type": "select", "currentValue": effort,
             "options": [{"value": level} for level in levels]},
        ]

    resumed = make_protocol("agy", ROOT, resume_id="saved", model="b")
    resumed.effort = "medium"
    resume, = rpc_ok(resumed, resumed.start().send[0]).send
    assert resume["method"] == "session/resume" and resume["params"]["sessionId"] == "saved"
    model, = rpc_ok(resumed, resume, configOptions=options("a", "low")).send
    assert not resumed.ready and model["params"]["value"] == "b"
    effort, = rpc_ok(resumed, model, configOptions=options("b", "low")).send
    assert not resumed.ready and effort["params"]["value"] == "medium"
    ready, = rpc_ok(resumed, effort, configOptions=options("b", "medium")).events
    assert ready["type"] == "ready" and ready["effort"] == "medium" and not resumed.switching

    protocol = make_protocol("agy", ROOT)
    new, = rpc_ok(protocol, protocol.start().send[0]).send
    boot = rpc_ok(protocol, new, sessionId="s", configOptions=options("a", "low"),
                  models={"currentModelId": "a-low", "availableModels": [{"modelId": "a-low"}]})
    assert [item["name"] for item in boot.events[0]["models"]] == ["Alpha", "Beta"]
    assert protocol.model == "a" and protocol.effort == "low"
    model, = protocol.configure("model", "b").send
    assert model["method"] == "session/set_config_option" and model["params"]["configId"] == "model"
    assert rpc_ok(protocol, model, configOptions=options("b", "low")).events[0]["efforts"] == [
        "low", "medium", "high",
    ]
    effort, = protocol.configure("effort", "medium").send
    assert effort["params"] == {"sessionId": "s", "configId": "thought_level", "value": "medium"}
    failed = protocol.receive({"id": effort["id"], "error": {"message": "Not supported"}})
    assert failed.events[0]["effort"] == "low" and not protocol.switching
    assert failed.events[-1]["type"] == "error"
    update = {"sessionUpdate": "config_option_update", "configOptions": options("a", "high")}
    assert protocol.receive({"method": "session/update", "params": {"update": update}}).events[0]["effort"] == "high"


def test_a_configured_endpoint_model_remains_selectable_after_using_the_catalogue():
    protocol = make_protocol("codex", ROOT, model="lab-model")
    _, new, models = rpc_ok(protocol, protocol.start().send[0]).send
    rpc_ok(protocol, new, thread={"id": "s"}, model="lab-model")
    rpc_ok(protocol, models, data=[{"id": "other"}])
    changed = protocol.configure("model", "other").events[0]
    assert [item["id"] for item in changed["models"]] == ["lab-model", "other"]
    assert protocol.configure("model", "lab-model").events[0]["model"] == "lab-model"
