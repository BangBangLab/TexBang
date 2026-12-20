"""Codex app-server v2. Objects have JSON-RPC semantics without jsonrpc."""

from __future__ import annotations

import json

from .base import (
    CLIENT, Attachment, Batch, Message, RpcProtocol, entries,
    obj, string, text_content, usage,
)
from .forms import form_answer, form_questions

_APPROVALS = {
    "item/commandExecution/requestApproval": "Command",
    "item/fileChange/requestApproval": "File change",
    "item/permissions/requestApproval": "Permissions",
}
_QUESTIONS = ("item/tool/requestUserInput", "tool/requestUserInput")
_TOOL_NAMES = {
    "commandExecution": "Command", "fileChange": "Edit", "webSearch": "Search",
    "imageView": "Image", "mcpToolCall": "MCP", "dynamicToolCall": "Tool",
    "collabToolCall": "Agent", "contextCompaction": "Compact",
}


class CodexProtocol(RpcProtocol):
    def start(self) -> Batch:
        self._turn = ""
        self._streamed: set[str] = set()
        self._last_error = ""
        return Batch(send=[self.rpc("initialize", clientInfo=CLIENT)])

    def _result(self, operation: str, result: Message) -> Batch:
        if operation == "initialize":
            options: Message = {
                "cwd": str(self.root), "sandbox": "workspace-write", "approvalPolicy": "on-request",
            }
            if self.model:
                options["model"] = self.model
            if self.session_id:
                op = self.rpc("thread/resume", threadId=self.session_id, excludeTurns=True, **options)
            else:
                op = self.rpc("thread/start", **options)
            return Batch(send=[{"method": "initialized"}, op, self.rpc("model/list")])
        if operation in ("thread/start", "thread/resume"):
            self.session_id = string(obj(result.get("thread")).get("id"))
            if not self.session_id:
                return self.fail("Codex returned no thread ID.")
            self.model = string(result.get("model")) or self.model
            self.effort = self.effort or string(result.get("reasoningEffort"))
            if self.models:
                self._match_effort()
            return self.initialized()
        if operation == "model/list":
            for item in entries(result.get("data")):
                key = string(item.get("model") or item.get("id"))
                if not key or item.get("hidden"):
                    continue
                self.models.append({"id": key, "name": string(item.get("displayName")) or key})
                levels = [
                    level for option in entries(item.get("supportedReasoningEfforts"))
                    if (level := string(option.get("reasoningEffort")))
                ]
                self.levels[key] = levels
                default = string(item.get("defaultReasoningEffort"))
                if default in levels:
                    self.defaults[key] = default
            if cursor := string(result.get("nextCursor")):
                return Batch(send=[self.rpc("model/list", cursor=cursor)])
            if self.ready:
                self._match_effort()
                return Batch(events=[self.model_event()])
        if operation == "turn/start":
            return self._started(obj(result.get("turn")))
        return Batch()

    def _rejected(self, operation: str, reason: str) -> Batch:
        # Listing models is optional. An interrupt may race a completed turn,
        # so only the matching turn/completed may finish an active turn.
        if operation in ("model/list", "turn/interrupt"):
            return Batch()
        return super()._rejected(operation, reason)

    def _prompt(self, text: str, images: list[Attachment]) -> Message:
        self._turn = ""
        self._last_error = ""
        self._streamed.clear()
        blocks = [{"type": "text", "text": text}]
        blocks.extend({"type": "localImage", "path": image.path} for image in images)
        options = {
            "approvalPolicy": "untrusted" if self.mode == "ask" else "on-request",
            "approvalsReviewer": "user",
        }
        if self.model:
            options["model"] = self.model
        if self.effort:
            options["effort"] = self.effort
        return self.rpc("turn/start", threadId=self.session_id, input=blocks, **options)

    def _started(self, turn: Message) -> Batch:
        if self.busy and not self._turn:
            self._turn = string(turn.get("id"))
            if self.interrupted:
                return self._cancel()
        return Batch()

    def _cancel(self) -> Batch:
        if not self._turn:
            # The Stop button can be pressed before turn/start has a reply.
            return Batch()
        return Batch(send=[self.rpc("turn/interrupt", threadId=self.session_id, turnId=self._turn)])

    def _ours(self, params: Message) -> bool:
        return (
            params.get("threadId", self.session_id) == self.session_id
            and (not self._turn or params.get("turnId", self._turn) == self._turn)
        )

    def _request(self, message: Message, method: str, params: Message) -> Batch:
        if not self._ours(params):
            return super()._request(message, method, params)
        if method in _APPROVALS:
            item = self._tools.get(string(params.get("itemId")), {})
            context = params.get("networkApprovalContext") or params.get("permissions")
            detail = "\n".join(part for part in (
                string(params.get("reason")),
                string(params.get("command") or params.get("grantRoot")) or item.get("detail"),
                json.dumps(context, ensure_ascii=False) if context else "",
            ) if part)
            return self.permission(message, _APPROVALS[method], detail)
        if method in _QUESTIONS:
            questions = [{
                "id": q["id"], "question": q["question"],
                "options": [o["label"] for o in entries(q.get("options")) if string(o.get("label"))],
            } for q in entries(params.get("questions")) if string(q.get("id")) and string(q.get("question"))]
        elif method == "mcpServer/elicitation/request":
            questions = form_questions(params) if params.get("mode") == "form" else []
        else:
            return super()._request(message, method, params)
        if not questions:
            return Batch(send=[self._answer(message, False, {})])
        return self.ask(message, {"type": "question", "questions": questions})

    def _answer(self, request: Message, allow: bool, answers: dict[str, str]) -> Message:
        method = request["method"]
        params = request["params"]
        result: Message
        if method in _QUESTIONS:
            result = {"answers": {
                q["id"]: {"answers": [answers[q["id"]]]}
                for q in entries(params.get("questions"))
                if allow and string(q.get("id")) in answers
            }}
        elif method == "mcpServer/elicitation/request":
            result = form_answer(params, allow, answers)
        elif method == "item/permissions/requestApproval":
            result = {"permissions": obj(params.get("permissions")) if allow else {}, "scope": "turn"}
        else:
            result = {"decision": "accept" if allow else "decline"}
        return {"id": request["id"], "result": result}

    def _update(self, method: str, params: Message) -> Batch:
        if not self._ours(params):
            return Batch()
        if method == "serverRequest/resolved":
            return self.dismiss(params.get("requestId"))
        if method == "turn/started":
            return self._started(obj(params.get("turn")))
        if method == "turn/completed" and self.busy:
            turn = obj(params.get("turn"))
            if self._turn and turn.get("id", self._turn) != self._turn:
                return Batch()
            status = string(turn.get("status"))
            reason = string(obj(turn.get("error")).get("message")) or self._last_error
            if status not in ("completed", "interrupted"):
                return self.fail(reason or "Codex could not finish the turn.")
            return self.finish(status)
        if method == "error" and not params.get("willRetry"):
            self._last_error = string(obj(params.get("error")).get("message"))
        if method == "thread/tokenUsage/updated":
            return Batch(events=[usage(obj(obj(params.get("tokenUsage")).get("total")))])
        if method == "turn/diff/updated" and isinstance(params.get("diff"), str):
            return Batch(events=[{"type": "diff", "diff": params["diff"][:131072]}])
        if method == "item/agentMessage/delta" and (delta := string(params.get("delta"))):
            self._streamed.add(string(params.get("itemId")))
            return Batch(events=[{"type": "text", "text": delta}])
        if method in ("item/started", "item/completed"):
            return self._item(obj(params.get("item")), method == "item/completed")
        if method == "turn/plan/updated":
            steps = entries(params.get("plan"))
            detail = "\n".join(f"[{s.get('status')}] {s.get('step')}" for s in steps)
            return Batch(events=[self.tool("plan", "completed", name="Plan", detail=detail)])
        return Batch()

    def _item(self, item: Message, completed: bool) -> Batch:
        kind = string(item.get("type"))
        key = string(item.get("id"))
        if kind in ("agentMessage", "plan"):
            text = string(item.get("text"))
            if completed and key not in self._streamed and text:
                return Batch(events=[{"type": "text", "text": text}])
            return Batch()
        if kind not in _TOOL_NAMES:
            return Batch()
        status = "running"
        if completed:
            failed = item.get("status") in ("failed", "declined") or item.get("success") is False
            status = "failed" if failed else "completed"
        changes = entries(item.get("changes")) or entries(item.get("commandActions"))
        paths = [self.relative_path(change.get("path")) for change in changes]
        path = next((p for p in paths if p), string(item.get("path")))
        detail = string(item.get("command") or item.get("query")) or ", ".join(filter(None, paths))
        output = string(item.get("aggregatedOutput")) or text_content(obj(item.get("result")).get("content"))
        event = self.tool(
            key, status, name=string(item.get("tool")) or _TOOL_NAMES[kind],
            detail=detail or path, path=path, output=output or string(obj(item.get("error")).get("message")),
        )
        # A single patch can touch several files. Keep the first link and
        # let the GUI count paths without splitting filenames on commas.
        if kind == "fileChange" and len(paths) > 1:
            # Respect the same bound as tool details. An empty list asks
            # the client to count edits if the paths are incomplete.
            event["paths"] = list(dict.fromkeys(paths)) if all(paths) and len(detail) <= 4096 else []
        return Batch(events=[event])
