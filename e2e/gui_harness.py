#!/usr/bin/env python3
"""Offline analogue of the three CLI wires. Never interprets input as code."""

import json
import os
from pathlib import Path
import sys
import uuid

if "--version" in sys.argv:
    print("Offline agent 1.5.0")
    raise SystemExit

MODELS = ["paper-small", "paper-large"]
model = MODELS[0]
effort = "medium"
turn = 0
pending = None
provider = "codex" if "CODEX_HOME" in os.environ else "claude" if "CLAUDE_CONFIG_DIR" in os.environ else "agy"
session_id = str(uuid.uuid4())


def transcript():
    home = Path.home()
    if provider == "codex":
        return home / f".codex/sessions/2026/01/01/rollout-test-{session_id}.jsonl"
    if provider == "claude":
        return home / f".claude/projects/fixture/{session_id}.jsonl"
    root = home / ".gemini/antigravity-cli"
    return root / f"brain/{session_id}/.system_generated/logs/transcript.jsonl"


def resume(key):
    global session_id, turn
    session_id = str(uuid.UUID(key))
    # A missing native bind or wrong id must fail, even if GUI replay works.
    turn = sum(1 for line in transcript().read_text().splitlines() if json.loads(line)["input"])


def record(text, *, user=True):
    if provider == "codex":
        payload = {"type": "user_message" if user else "agent_message", "message": text}
        entry = {"type": "event_msg", "payload": payload}
    elif provider == "claude":
        entry = {"type": "user" if user else "assistant", "message": {"content": text}}
    else:
        db = Path.home() / f".gemini/antigravity-cli/conversations/{session_id}.db"
        db.parent.mkdir(exist_ok=True, parents=True)
        db.touch()
        entry = {"type": "USER_INPUT", "content": f"<USER_REQUEST>{text}</USER_REQUEST>"} if user else {
            "type": "PLANNER_RESPONSE", "content": text,
        }
    file = transcript()
    file.parent.mkdir(exist_ok=True, parents=True)
    with file.open("a") as out:
        print(json.dumps({**entry, "input": user}), file=out)


def levels(name):
    return ["low", "medium"] if name == MODELS[0] else ["low", "medium", "high"]


def emit(**data):
    print(json.dumps(data), flush=True)


def codex(method, **params):
    emit(method=method, params=params)


def finish(status="completed"):
    codex("turn/completed", turn={"id": str(turn), "status": status})


def reply(text):
    codex("item/agentMessage/delta", itemId="reply", delta="**Codex** ")
    codex("item/agentMessage/delta", itemId="reply", delta=f"reply {turn}: {text}")
    finish()


def commands():
    for i in range(1, 8):
        key, command, output = f"cmd-{i}", f"cat chapter-{i}.tex", f"Chapter {i}"
        if provider == "codex":
            tool = {"type": "commandExecution", "id": key, "command": command}
            codex("item/started", item=tool)
            codex("item/completed", item={**tool, "status": "completed", "aggregatedOutput": output})
        elif provider == "agy":
            emit(method="session/update", params={"sessionId": session_id, "update": {
                "sessionUpdate": "tool_call", "toolCallId": key, "kind": "execute",
                "rawInput": {"CommandLine": command},
            }})
            emit(method="session/update", params={"sessionId": session_id, "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": key,
                "status": "completed", "rawOutput": output,
            }})
        else:
            emit(type="assistant", message={"content": [
                {"type": "tool_use", "id": key, "name": "Bash", "input": {"command": command}},
            ]})
            emit(type="user", message={"content": [
                {"type": "tool_result", "tool_use_id": key, "content": output},
            ]})


def handle_codex(message):
    global turn, pending
    op = message.get("method")
    key = message.get("id")
    if op == "initialize":
        emit(id=key, result={})
    elif op in ("thread/start", "thread/resume"):
        if op == "thread/resume":
            resume(message["params"]["threadId"])
        emit(id=key, result={"thread": {"id": session_id}, "model": message["params"].get("model", MODELS[0])})
    elif op == "model/list":
        emit(id=key, result={"data": [
            {"id": m, "displayName": m, "defaultReasoningEffort": "medium",
             "supportedReasoningEfforts": [{"reasoningEffort": level} for level in levels(m)]}
            for m in MODELS
        ]})
    elif op == "turn/start":
        turn += 1
        inputs = message["params"]["input"]
        text = inputs[0]["text"]
        record(text)
        emit(id=key, result={"turn": {"id": str(turn)}})
        if text == "wait":
            return
        if text == "Chapters":
            commands()
            reply(text)
        elif text == "approval":
            pending = text
            emit(id=71, method="item/commandExecution/requestApproval", params={"command": "latexmk main.tex"})
        elif text == "question":
            pending = text
            emit(id=72, method="item/tool/requestUserInput", params={
                "questions": [{"id": "q", "question": "Which chapter?", "options": [{"label": "Methods"}]}],
            })
        else:
            tool = {"type": "commandExecution", "id": "cmd", "command": "cat main.tex"}
            codex("item/started", item=tool)
            codex("item/completed", item={**tool, "status": "completed", "aggregatedOutput": "A manuscript"})
            codex("turn/diff/updated", diff="--- a/main.tex\n+++ b/main.tex\n@@ -1 +1 @@\n-Old\n+New")
            params = message["params"]
            reply(text + (" [image]" if len(inputs) > 1 else "")
                  + f" {params['model']} {params.get('effort', 'default')}")
    elif op == "turn/interrupt":
        emit(id=key, result={})
        pending = None
        finish("interrupted")
    elif "result" in message and pending:
        answer = message["result"]
        reply(answer["decision"] if pending == "approval" else answer["answers"]["q"]["answers"][0])
        pending = None


def agy_options():
    return [{"id": field, "type": "select", "currentValue": current,
             "options": [{"value": value, "name": value} for value in values]}
            for field, current, values in (
                ("model", model, MODELS), ("thought_level", effort, levels(model)),
            )]


def handle_agy(message):
    global turn, model, effort
    op = message.get("method")
    key = message.get("id")
    if op == "initialize":
        emit(id=key, result={"protocolVersion": 1})
    elif op in ("session/new", "session/resume"):
        if op == "session/resume":
            resume(message["params"]["sessionId"])
        emit(id=key, result={"sessionId": session_id, "configOptions": agy_options()})
    elif op == "session/prompt":
        turn += 1
        text = message["params"]["prompt"][0]["text"]
        record(text)
        if text == "Chapters":
            commands()
        emit(method="session/update", params={"sessionId": session_id, "update": {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": f"Agy reply {turn}: {text} {model} {effort}"},
        }})
        emit(id=key, result={"stopReason": "end_turn"})
    elif op == "session/set_config_option":
        params = message["params"]
        if params["configId"] == "model":
            model = params["value"]
            if effort not in levels(model):
                effort = "medium"
        else:
            assert params["configId"] == "thought_level"
            effort = params["value"]
        emit(id=key, result={"configOptions": agy_options()})


def handle_claude(message):
    global turn, model, effort
    if message["type"] == "control_request":
        request = message["request"]
        if request["subtype"] == "set_model":
            model = request["model"]
        elif request["subtype"] == "apply_flag_settings":
            effort = request["settings"]["effortLevel"] or "medium"
        emit(type="control_response", response={
            "request_id": message["request_id"], "subtype": "success",
            "response": {"models": [
                {"value": m, "displayName": m, "supportedEffortLevels": levels(m)} for m in MODELS
            ]},
        })
    elif message["type"] == "user":
        turn += 1
        text = message["message"]["content"][0]["text"]
        record(text)
        emit(type="system", subtype="init", session_id=session_id)
        if text == "Chapters":
            commands()
        emit(type="stream_event", event={"type": "content_block_delta", "delta": {
            "type": "text_delta", "text": f"Claude reply {turn}: {text} {model} {effort}",
        }})
        emit(type="result", subtype="success", usage={"input_tokens": 99, "output_tokens": 4})


for option in ("resume", "--conversation", "--resume"):
    if option in sys.argv:
        resume(sys.argv[sys.argv.index(option) + 1])

if "app-server" in sys.argv:
    handle = handle_codex
elif "acp" in sys.argv:
    handle = handle_agy
elif "--output-format" in sys.argv:
    if "--model" in sys.argv:
        model = sys.argv[sys.argv.index("--model") + 1]
    if "--effort" in sys.argv:
        effort = sys.argv[sys.argv.index("--effort") + 1]
    handle = handle_claude
else:
    print(f"Offline terminal ready ({turn} previous turns)", flush=True)
    for line in sys.stdin:
        record(line.rstrip())
        record("Received " + line.rstrip(), user=False)
        print("Received " + line.rstrip(), flush=True)
    raise SystemExit

for line in sys.stdin:
    handle(json.loads(line))
