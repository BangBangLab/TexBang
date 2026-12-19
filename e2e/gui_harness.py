#!/usr/bin/env python3
"""Offline analogue of the three CLI wires. Never interprets input as code."""

import json
import sys

if "--version" in sys.argv:
    print("Offline agent 1.5.0")
    raise SystemExit

MODELS = ["paper-small", "paper-large"]
model = MODELS[0]
effort = "medium"
turn = 0
pending = None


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


def handle_codex(message):
    global turn, pending
    op = message.get("method")
    key = message.get("id")
    if op == "initialize":
        emit(id=key, result={})
    elif op == "thread/start":
        emit(id=key, result={"thread": {"id": "private-test-id"}, "model": MODELS[0]})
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
        emit(id=key, result={"turn": {"id": str(turn)}})
        if text == "wait":
            return
        if text == "approval":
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
    elif op == "session/new":
        emit(id=key, result={"sessionId": "private-test-id", "configOptions": agy_options()})
    elif op == "session/prompt":
        turn += 1
        text = message["params"]["prompt"][0]["text"]
        emit(method="session/update", params={"sessionId": "private-test-id", "update": {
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
        emit(type="stream_event", event={"type": "content_block_delta", "delta": {
            "type": "text_delta", "text": f"Claude reply {turn}: {text} {model} {effort}",
        }})
        emit(type="result", subtype="success", usage={"input_tokens": 99, "output_tokens": 4})


if "app-server" in sys.argv:
    handle = handle_codex
elif "acp" in sys.argv:
    handle = handle_agy
elif "--output-format" in sys.argv:
    handle = handle_claude
else:
    print("Offline terminal ready", flush=True)
    for line in sys.stdin:
        print("Received " + line.rstrip(), flush=True)
    raise SystemExit

for line in sys.stdin:
    handle(json.loads(line))
