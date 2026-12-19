"""Claude Code streaming JSON and the SDK host control channel."""

from __future__ import annotations

from .base import (
    Attachment, Batch, GuiProtocol, Message, commands, entries, file_diff,
    obj, string, text_content, usage,
)
from .forms import selections


class ClaudeProtocol(GuiProtocol):
    def start(self) -> Batch:
        self._control: dict[str, str] = {}
        self._streamed = False
        self._has_text = False
        return Batch(send=[self._request("initialize")])

    def _request(self, subtype: str, **params: object) -> Message:
        key = str(self.next_id())
        self._control[key] = subtype
        return {
            "type": "control_request", "request_id": key,
            "request": {"subtype": subtype, **params},
        }

    def _response(self, response: Message) -> Batch:
        operation = self._control.pop(string(response.get("request_id")), None)
        if operation is None or operation == "interrupt":
            return Batch()
        if response.get("subtype") == "error":
            return self.fail(string(response.get("error")) or "Claude Code request failed.")
        if operation == "apply_flag_settings" and self._switching and self._switching[0] == "model":
            self.effort = ""
            return Batch(send=[self._request("set_model", model=self._switching[1])])
        if operation in ("set_model", "apply_flag_settings"):
            return self._selected()
        data = obj(response.get("response"))
        for item in entries(data.get("models")):
            if not (key := string(item.get("value"))):
                continue
            self.models.append({"id": key, "name": string(item.get("displayName")) or key})
            levels = item.get("supportedEffortLevels")
            if item.get("supportsEffort") is not False and isinstance(levels, list):
                supported = [level for level in levels if string(level)]
                if supported:
                    # An empty selection restores the model's own default.
                    self.levels[key] = ["", *supported]
                    if self.model and self.model == item.get("resolvedModel"):
                        self.levels[self.model] = self.levels[key]
        if not self.model and self.models:
            self.model = self.models[0]["id"]
        batch = self.initialized()
        if data.get("commands"):
            batch.events.append(commands(data["commands"]))
        return batch

    def _change(self, key: str, value: str) -> Batch:
        if key == "model":
            if not self.effort or self.effort in self.levels.get(value, []):
                return Batch(send=[self._request("set_model", model=value)])
            # Claude retains a flag across models. Clear an incompatible one
            # first, then wait for set_model before releasing a queued prompt.
            value = ""
        return Batch(send=[self._request("apply_flag_settings", settings={"effortLevel": value or None})])

    def _prompt(self, text: str, images: list[Attachment]) -> Message:
        self._has_text = False
        self._streamed = False
        blocks: list[Message] = [{"type": "text", "text": text}]
        blocks.extend({
            "type": "image",
            "source": {"type": "base64", "media_type": image.mime_type, "data": image.encoded()},
        } for image in images)
        return {
            "type": "user", "message": {"role": "user", "content": blocks},
            "parent_tool_use_id": None,
        }

    def _cancel(self) -> Batch:
        return Batch(send=[self._request("interrupt")])

    def _permission(self, message: Message) -> Batch:
        request = obj(message.get("request"))
        if request.get("subtype") != "can_use_tool":
            return Batch(send=[{
                "type": "control_response",
                "response": {
                    "request_id": message.get("request_id"), "subtype": "error",
                    "error": "Unsupported control request.",
                },
            }])
        args = obj(request.get("input"))
        if request.get("tool_name") == "AskUserQuestion":
            questions = [{
                "id": str(i), "question": q["question"],
                **({"multiSelect": True} if q.get("multiSelect") else {}),
                "options": [o["label"] for o in entries(q.get("options")) if string(o.get("label"))],
            } for i, q in enumerate(entries(args.get("questions"))) if string(q.get("question"))]
            if questions:
                return self.ask(message, {"type": "question", "questions": questions})
            return Batch(send=[self._answer(message, False, {})])
        detail = string(args.get("command") or args.get("file_path") or request.get("description"))
        title = string(request.get("title") or request.get("display_name") or request.get("tool_name"))
        return self.permission(message, title or "Claude Code", detail)

    def _answer(self, request: Message, allow: bool, answers: dict[str, str]) -> Message:
        original = obj(request["request"].get("input"))
        if request["request"].get("tool_name") == "AskUserQuestion":
            # Claude keys replies by question text. The browser only knows
            # the short indices from the event, never an arbitrary tool input.
            selected = {
                q["question"]: (
                    ", ".join(selections(answers[str(i)])) if q.get("multiSelect") else answers[str(i)]
                )
                for i, q in enumerate(entries(original.get("questions")))
                if string(q.get("question")) and str(i) in answers
            }
            original = {**original, "answers": selected}
        result = (
            {"behavior": "allow", "updatedInput": original}
            if allow else {"behavior": "deny", "message": "Declined by the user."}
        )
        return {"type": "control_response", "response": {
            "subtype": "success", "request_id": request["request_id"], "response": result,
        }}

    def receive(self, message: Message) -> Batch:
        kind = message.get("type")
        if kind == "control_response":
            return self._response(obj(message.get("response")))
        if kind == "control_request":
            return self._permission(message)
        if kind == "control_cancel_request":
            return self.dismiss(message.get("request_id"))
        if message.get("parent_tool_use_id"):
            # Subagent text must not be interleaved with the main reply.
            return Batch()
        if kind == "system" and message.get("subtype") == "init":
            session_id = string(message.get("session_id"))
            if session_id and session_id != self.session_id:
                self.session_id = session_id
                return Batch(events=[{"type": "session", "sessionId": session_id}])
        if kind == "stream_event":
            event = obj(message.get("event"))
            if event.get("type") == "content_block_start":
                self._streamed = False
            if event.get("type") == "content_block_delta":
                delta = obj(event.get("delta"))
                if delta.get("type") == "text_delta" and (text := string(delta.get("text"))):
                    self._has_text = self._streamed = True
                    return Batch(events=[{"type": "text", "text": text}])
        if kind in ("assistant", "user"):
            return self._content(message)
        if kind == "result":
            return self._result(message)
        return Batch()

    def _content(self, message: Message) -> Batch:
        batch = Batch()
        for block in entries(obj(message.get("message")).get("content")):
            kind = block.get("type")
            if kind == "text" and message.get("type") == "assistant":
                # The CLI repeats every streamed block as a complete message.
                if not self._streamed and (text := string(block.get("text"))):
                    self._has_text = True
                    batch.events.append({"type": "text", "text": text})
                self._streamed = False
            elif kind == "tool_use":
                args = obj(block.get("input"))
                path = string(args.get("file_path") or args.get("path"))
                detail = string(args.get("command") or args.get("pattern") or args.get("description"))
                batch.events.append(self.tool(
                    string(block.get("id")), "running", name=string(block.get("name")),
                    detail=detail or self.relative_path(path), path=path,
                ))
            elif kind == "tool_result":
                key = string(block.get("tool_use_id"))
                status = "failed" if block.get("is_error") else "completed"
                batch.events.append(self.tool(key, status, output=text_content(block.get("content"))))
                if status == "completed":
                    if diff := self._diff(key, obj(message.get("tool_use_result"))):
                        batch.events.append(diff)
        return batch

    def _diff(self, key: str, result: Message) -> Message | None:
        path = self.relative_path(result.get("filePath"))
        if not path:
            return None
        if hunks := entries(result.get("structuredPatch")):
            lines = [f"--- a/{path}", f"+++ b/{path}"]
            for hunk in hunks:
                lines.append(
                    f"@@ -{hunk.get('oldStart')},{hunk.get('oldLines')} "
                    f"+{hunk.get('newStart')},{hunk.get('newLines')} @@"
                )
                if isinstance(hunk.get("lines"), list):
                    lines.extend(string(line) for line in hunk["lines"])
            return {"type": "diff", "id": key, "path": path, "diff": "\n".join(lines)[:131072]}
        if result.get("type") in ("create", "update") and isinstance(result.get("content"), str):
            return file_diff(key, path, string(result.get("originalFile")), result["content"])
        return None

    def _result(self, message: Message) -> Batch:
        text = string(message.get("result"))
        if message.get("is_error") or string(message.get("subtype")).startswith("error"):
            errors = message.get("errors")
            if isinstance(errors, list):
                text = "\n".join(string(item) for item in errors) or text
            batch = self.fail(text or "Claude Code could not finish the turn.")
        else:
            batch = self.finish()
            if text and not self._has_text and not self.interrupted:
                batch.events.insert(0, {"type": "text", "text": text})
        if data := obj(message.get("usage")):
            batch.events.insert(0, usage(data))
        return batch
