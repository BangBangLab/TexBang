"""Google Antigravity's ACP v1 server, over a private stdio connection."""

from __future__ import annotations

from .base import (
    CLIENT, Attachment, Batch, Message, RpcProtocol, commands, entries, file_diff,
    obj, string, usage,
)
from .forms import form_answer, form_questions


class AgyProtocol(RpcProtocol):
    envelope = {"jsonrpc": "2.0"}

    def start(self) -> Batch:
        self._config_ids: dict[str, str] = {}
        self._restore = {"model": self.model, "effort": self.effort} if self.session_id else {}
        return Batch(send=[self.rpc(
            "initialize", protocolVersion=1, clientInfo=CLIENT,
            clientCapabilities={"elicitation": {"form": {}}},
        )])

    def _result(self, operation: str, result: Message) -> Batch:
        if operation == "initialize":
            params = {"cwd": str(self.root), "mcpServers": []}
            if self.session_id:
                return Batch(send=[self.rpc("session/resume", sessionId=self.session_id, **params)])
            return Batch(send=[self.rpc("session/new", **params)])
        if operation in ("session/new", "session/resume"):
            self.session_id = string(result.get("sessionId")) or self.session_id
            if not self.session_id:
                return self.fail("Antigravity returned no session ID.")
            if self._options(result):
                return self._restore_settings()
            # Older ACP releases advertise only the original model list.
            models = obj(result.get("models"))
            self.models = [
                {"id": key, "name": string(m.get("name")) or key}
                for m in entries(models.get("availableModels"))
                if (key := string(m.get("modelId")))
            ]
            self.model = string(models.get("currentModelId")) or self.model
            return self.initialized()
        if operation == "session/set_config_option":
            if not self._options(result) or not self._switching:
                return self.fail("Antigravity did not confirm the selected setting.")
            key, value = self._switching
            if value != (self.model if key == "model" else self.effort):
                return self.fail("Antigravity could not apply the selected setting.")
            if not self.ready:
                self._switching = None
                return self._restore_settings()
            return self._confirmed()
        if operation == "session/set_model":
            return self._selected()
        if operation == "session/prompt":
            reason = result.get("stopReason")
            if reason == "cancelled":
                batch = self.finish("interrupted")
            elif reason in ("end_turn", "stop_sequence"):
                batch = self.finish()
            else:
                batch = self.fail(f"Antigravity stopped ({reason or 'unknown reason'}).")
            if data := obj(result.get("usage")):
                batch.events.insert(0, usage(data))
            return batch
        return Batch()

    def _restore_settings(self) -> Batch:
        # ACP resume can return the default thought level. The available
        # levels depend on the confirmed model, so restore them in order.
        model = self._restore.pop("model", "")
        if model and model != self.model and any(item["id"] == model for item in self.models):
            return self._select("model", model)
        effort = self._restore.pop("effort", "")
        if effort and effort != self.effort and effort in self.levels.get(self.model, []):
            return self._select("effort", effort)
        return self.initialized()

    def _options(self, data: Message) -> bool:
        # ACP returns the full set after every change. In particular, a new
        # model can have a different list of levels and a different default.
        options = {
            string(item.get("category") or item.get("id")): item
            for item in entries(data.get("configOptions"))
            if item.get("type") == "select" and string(item.get("id"))
        }
        model = options.get("model", {})
        if not (current := string(model.get("currentValue"))):
            return False
        self._config_ids = {"model": model["id"]}
        self.model = current
        self.models = [
            {"id": key, "name": string(item.get("name")) or key}
            for item in entries(model.get("options")) if (key := string(item.get("value")))
        ]
        thought = options.get("thought_level", {})
        self.effort = string(thought.get("currentValue"))
        self.levels = {}
        if thought:
            self._config_ids["effort"] = thought["id"]
            self.levels[current] = [
                value for option in entries(thought.get("options"))
                if (value := string(option.get("value")))
            ]
        return True

    def _change(self, key: str, value: str) -> Batch:
        if key in self._config_ids:
            return Batch(send=[self.rpc(
                "session/set_config_option", sessionId=self.session_id,
                configId=self._config_ids[key], value=value,
            )])
        return Batch(send=[self.rpc("session/set_model", sessionId=self.session_id, modelId=value)])

    def _prompt(self, text: str, images: list[Attachment]) -> Message:
        blocks: list[Message] = [{"type": "text", "text": text}]
        blocks.extend(
            {"type": "image", "mimeType": image.mime_type, "data": image.encoded()}
            for image in images
        )
        return self.rpc("session/prompt", sessionId=self.session_id, prompt=blocks)

    def _cancel(self) -> Batch:
        return Batch(send=[{
            **self.envelope, "method": "session/cancel", "params": {"sessionId": self.session_id},
        }])

    def _request(self, message: Message, method: str, params: Message) -> Batch:
        if params.get("sessionId", self.session_id) != self.session_id:
            return super()._request(message, method, params)
        if method == "session/request_permission":
            tool = obj(params.get("toolCall"))
            args = obj(tool.get("rawInput"))
            title = string(tool.get("title")) or string(tool.get("kind")) or "Antigravity"
            detail = string(args.get("CommandLine")) or string(args.get("Path")) or title
            return self.permission(message, title, detail)
        if method == "elicitation/create" and params.get("mode") == "form":
            if questions := form_questions(params):
                return self.ask(message, {"type": "question", "questions": questions})
            return Batch(send=[self._answer(message, False, {})])
        return super()._request(message, method, params)

    def _answer(self, request: Message, allow: bool, answers: dict[str, str]) -> Message:
        params = request["params"]
        if request["method"] == "elicitation/create":
            result = form_answer(params, allow, answers)
        else:
            # Never turn a single button click into a permanent permission.
            kind = "allow_once" if allow else "reject_once"
            option = next((
                o.get("optionId") for o in entries(params.get("options")) if o.get("kind") == kind
            ), None)
            outcome = {"outcome": "cancelled"}
            if option:
                outcome = {"outcome": "selected", "optionId": option}
            result = {"outcome": outcome}
        return {**self.envelope, "id": request["id"], "result": result}

    def _update(self, method: str, params: Message) -> Batch:
        if method != "session/update" or params.get("sessionId", self.session_id) != self.session_id:
            return Batch()
        update = obj(params.get("update"))
        kind = update.get("sessionUpdate")
        if kind == "config_option_update" and not self.switching and self._options(update):
            return Batch(events=[self.model_event()])
        if kind == "agent_message_chunk":
            block = obj(update.get("content"))
            if block.get("type") == "text" and (text := string(block.get("text"))):
                return Batch(events=[{"type": "text", "text": text}])
        if kind == "available_commands_update":
            return Batch(events=[commands(update.get("availableCommands"))])
        if kind == "usage_update":
            meta = obj(obj(update.get("_meta")).get("antigravity"))
            if data := obj(meta.get("turnUsage")):
                return Batch(events=[usage(data)])
        if kind in ("tool_call", "tool_call_update"):
            return self._tool_update(update)
        if kind == "plan":
            steps = entries(update.get("entries"))
            detail = "\n".join(f"[{s.get('status')}] {s.get('content')}" for s in steps)
            return Batch(events=[self.tool("plan", "completed", name="Plan", detail=detail)])
        return Batch()

    def _tool_update(self, update: Message) -> Batch:
        key = string(update.get("toolCallId"))
        args = obj(update.get("rawInput"))
        locations = entries(update.get("locations"))
        path = string(locations[0].get("path") if locations else args.get("Path"))
        status = update.get("status")
        if status not in ("completed", "failed"):
            status = "running"
        blocks = entries(update.get("content"))
        output = string(update.get("rawOutput")) or "\n".join(
            string(obj(b.get("content")).get("text")) for b in blocks if b.get("type") == "content"
        )
        event = self.tool(
            key, status, name=string(update.get("name")) or string(update.get("kind")),
            detail=string(args.get("CommandLine")) or string(update.get("title")),
            path=path, output=output,
        )
        batch = Batch(events=[event])
        for block in blocks:
            target = self.relative_path(block.get("path") or path)
            if block.get("type") == "diff" and target:
                batch.events.append(file_diff(
                    key, target, string(block.get("oldText")), string(block.get("newText"))
                ))
        return batch
