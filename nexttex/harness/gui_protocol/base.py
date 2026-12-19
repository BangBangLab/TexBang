"""One synchronous protocol state machine per sandboxed process.

The owner serializes calls, owns the pipes and checks attachments. Adapters
never access the filesystem or pass browser-supplied RPC messages through.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import base64
from dataclasses import dataclass, field
from pathlib import Path
import secrets
from typing import Any

from nexttex.version import VERSION

Message = dict[str, Any]
CLIENT = {"name": "texbang", "title": "TexBang", "version": VERSION}


@dataclass(frozen=True)
class Attachment:
    name: str
    path: str
    mime_type: str
    data: bytes

    def encoded(self) -> str:
        return base64.b64encode(self.data).decode("ascii")


@dataclass
class Batch:
    """Only send is written to the child. Only events go to the browser."""

    send: list[Message] = field(default_factory=list)
    events: list[Message] = field(default_factory=list)


def obj(value: Any) -> Message:
    return value if isinstance(value, dict) else {}


def entries(value: Any) -> list[Message]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def string(value: Any) -> str:
    return value if isinstance(value, str) else ""


def text_content(value: Any) -> str:
    """Public text only. In particular, don't render raw reasoning or blobs."""
    if isinstance(value, str):
        return value
    return "\n".join(
        string(block.get("text")) for block in entries(value) if block.get("type") == "text"
    )


def usage(data: Message) -> Message:
    def tokens(*keys: str) -> int:
        return sum(data[k] for k in keys if isinstance(data.get(k), int) and data[k] >= 0)

    return {
        "type": "usage",
        "inputTokens": tokens(
            "inputTokens", "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"
        ),
        "outputTokens": tokens("outputTokens", "output_tokens"),
    }


def commands(raw: Any) -> Message:
    return {
        "type": "commands",
        "commands": [
            {"name": name[:128], "description": string(item.get("description"))[:512]}
            for item in entries(raw)[:256]
            if (name := string(item.get("name")).lstrip("/")) and not any(c.isspace() for c in name)
        ],
    }


class GuiProtocol(ABC):
    def __init__(self, project_root: Path, *, model: str, resume_id: str) -> None:
        self.root = project_root
        self.session_id = resume_id
        self.model = model
        self.models: list[dict[str, str]] = []
        self.mode = "auto"
        self.effort = ""
        self.levels: dict[str, list[str]] = {}
        self.defaults: dict[str, str] = {}
        self.ready = False
        self.busy = False
        self.interrupted = False
        self._sequence = 0
        self._pending: dict[str, Message] = {}
        self._tools: dict[str, Message] = {}
        self._switching: tuple[str, str] | None = None
        self._queued: tuple[str, list[Attachment]] | None = None

    def next_id(self) -> int:
        self._sequence += 1
        return self._sequence

    @abstractmethod
    def start(self) -> Batch: ...

    @abstractmethod
    def receive(self, message: Message) -> Batch: ...

    def prompt(
        self, text: str, images: list[Attachment] | None = None, *, model: str = ""
    ) -> Batch:
        if not self.ready or self.busy or self._switching:
            raise ValueError("Wait for the agent to finish before sending another message.")
        changing = bool(model and model != self.model)
        if changing:
            self._check_model(model)
        self.busy = True
        self.interrupted = False
        if changing:
            self._queued = (text, images or [])
            return self._select("model", model)
        return Batch(send=[self._prompt(text, images or [])])

    @abstractmethod
    def _prompt(self, text: str, images: list[Attachment]) -> Message: ...

    @property
    def switching(self) -> bool:
        return self._switching is not None

    def _check_model(self, model: str) -> None:
        if not model or not any(m["id"] == model for m in self.models):
            raise ValueError("Choose an available model.")

    def configure(self, key: str, value: str) -> Batch:
        if not self.ready or self.busy or self.switching or self._pending:
            raise ValueError("Wait for the current operation to finish.")
        if key == "mode" and value in ("auto", "ask"):
            self.mode = value
        elif key == "model" and value:
            if value != self.model:
                self._check_model(value)
                return self._select(key, value)
        elif key == "effort" and value in self.levels.get(self.model, []):
            if value != self.effort:
                return self._select(key, value)
        else:
            raise ValueError("Choose an available agent setting.")
        return Batch(events=[self.model_event()])

    def _select(self, key: str, value: str) -> Batch:
        self._switching = (key, value)
        return self._change(key, value)

    def _change(self, key: str, value: str) -> Batch:
        # Codex accepts both settings on each turn. The other adapters wait
        # for acknowledgement before publishing a choice or spending a prompt.
        return self._selected()

    def _selected(self) -> Batch:
        assert self._switching
        key, value = self._switching
        if key == "model":
            # A personal endpoint's configured model can be absent from the
            # CLI catalogue. Keep it selectable after trying another one.
            self.models = self._model_choices()
            self.model = value
            self._match_effort()
        else:
            self.effort = value
        return self._confirmed()

    def _match_effort(self) -> None:
        if self.effort not in self.levels.get(self.model, []):
            self.effort = self.defaults.get(self.model, "")

    def _confirmed(self) -> Batch:
        self._switching = None
        batch = Batch(events=[self.model_event()])
        if self._queued:
            text, images = self._queued
            self._queued = None
            batch.send.append(self._prompt(text, images))
        return batch

    def _model_choices(self) -> list[dict[str, str]]:
        if self.model and not any(m["id"] == self.model for m in self.models):
            return [{"id": self.model, "name": self.model}, *self.models]
        return self.models

    def model_event(self) -> Message:
        return {
            "type": "models", "model": self.model, "models": self._model_choices(), "mode": self.mode,
            "effort": self.effort, "efforts": self.levels.get(self.model, []),
            "switching": self.switching,
        }

    def initialized(self) -> Batch:
        self.ready = True
        return Batch(events=[{**self.model_event(), "type": "ready", "sessionId": self.session_id}])

    def cancel(self) -> Batch:
        if not self.busy or self.interrupted:
            return Batch()
        self.interrupted = True
        if self._queued:
            return self.finish()
        return self._cancel()

    @abstractmethod
    def _cancel(self) -> Batch: ...

    def fail(self, message: str) -> Batch:
        changing = self.switching
        self._switching = None
        batch = self.finish("failed", message) if self.busy else Batch(
            events=[{"type": "error", "message": message}]
        )
        if changing:
            batch.events.insert(0, self.model_event())
        return batch

    def finish(self, status: str = "completed", message: str = "") -> Batch:
        self.busy = False
        self._queued = None
        self._tools.clear()
        events = [{"type": "answered", "id": key} for key in self._pending]
        self._pending.clear()
        done = {"type": "done", "status": "interrupted" if self.interrupted else status}
        if message and done["status"] == "failed":
            done["message"] = message
        return Batch(events=[*events, done])

    def ask(self, request: Message, event: Message) -> Batch:
        # A fresh id prevents replies from a stale tab matching a recycled
        # native request id after the window has been restarted.
        key = secrets.token_hex(12)
        self._pending[key] = request
        return Batch(events=[{**event, "id": key}])

    def permission(self, request: Message, title: str, detail: str) -> Batch:
        # Only native tool approvals for a live turn are automatic. Questions
        # and forms always go through ask(), even if they use the same wire.
        if self.mode == "auto" and self.busy and not self.interrupted:
            return Batch(send=[self._answer(request, True, {})])
        return self.ask(request, {"type": "permission", "title": title, "detail": detail})

    def dismiss(self, native_id: Any) -> Batch:
        for key, request in self._pending.items():
            if request.get("id", request.get("request_id")) == native_id:
                del self._pending[key]
                return Batch(events=[{"type": "answered", "id": key}])
        return Batch()

    def respond(
        self, request_id: str, decision: str, answers: dict[str, str] | None = None
    ) -> Batch:
        if decision not in ("allow", "deny") or request_id not in self._pending:
            raise ValueError("Invalid or expired agent request.")
        request = self._pending[request_id]
        response = self._answer(request, decision == "allow", answers or {})
        del self._pending[request_id]
        return Batch(send=[response], events=[{"type": "answered", "id": request_id}])

    @abstractmethod
    def _answer(self, request: Message, allow: bool, answers: dict[str, str]) -> Message: ...

    def relative_path(self, raw: Any) -> str:
        """Provide only lexical, project-relative source links to the editor."""
        path = Path(string(raw))
        if path.is_absolute():
            try:
                path = path.relative_to(self.root)
            except ValueError:
                return ""
        if not path.parts or ".." in path.parts or path.parts[0] in (".git", ".nexttex"):
            return ""
        return path.as_posix()

    def tool(
        self, key: str, status: str, *, name: str = "", detail: str = "",
        path: str = "", output: str = "",
    ) -> Message:
        # Tool result deltas commonly carry only the id and new status.
        previous = self._tools.get(key, {})
        event = {
            "type": "tool", "id": key, "status": status,
            "name": (name or previous.get("name") or "Tool")[:160],
            "detail": (detail or previous.get("detail") or "")[:4096],
        }
        if relative := self.relative_path(path) or previous.get("path"):
            event["path"] = relative
        if output:
            event["output"] = output[:16384]
        if status == "running":
            self._tools[key] = event
        else:
            self._tools.pop(key, None)
        return event


class RpcProtocol(GuiProtocol):
    """Codex and ACP share request correlation. Only ACP includes jsonrpc."""

    envelope: Message = {}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._requests: dict[int, str] = {}

    def rpc(self, method: str, **params: Any) -> Message:
        key = self.next_id()
        self._requests[key] = method
        return {**self.envelope, "id": key, "method": method, "params": params}

    def receive(self, message: Message) -> Batch:
        method = string(message.get("method"))
        key = message.get("id")
        if not method:
            if not isinstance(key, int) or key not in self._requests:
                return Batch()
            operation = self._requests.pop(key)
            if message.get("error"):
                reason = string(obj(message["error"]).get("message")) or "Agent request failed."
                return self._rejected(operation, reason)
            return self._result(operation, obj(message.get("result")))
        params = obj(message.get("params"))
        if key is not None:
            return self._request(message, method, params)
        return self._update(method, params)

    def _rejected(self, operation: str, reason: str) -> Batch:
        return self.fail(reason)

    @abstractmethod
    def _result(self, operation: str, result: Message) -> Batch: ...

    def _request(self, message: Message, method: str, params: Message) -> Batch:
        return Batch(send=[{
            **self.envelope, "id": message["id"],
            "error": {"code": -32601, "message": "Method not supported"},
        }])

    @abstractmethod
    def _update(self, method: str, params: Message) -> Batch: ...


def file_diff(key: str, path: str, before: str, after: str) -> Message:
    """Trim common lines in linear time. Large generated files can be repetitive."""
    old = before.splitlines()
    new = after.splitlines()
    start = 0
    while start < min(len(old), len(new)) and old[start] == new[start]:
        start += 1
    end = 0
    while end < min(len(old), len(new)) - start and old[-1 - end] == new[-1 - end]:
        end += 1
    old = old[start:len(old) - end]
    new = new[start:len(new) - end]
    hunk = f"@@ -{start + bool(old)},{len(old)} +{start + bool(new)},{len(new)} @@"
    diff = "\n".join([
        f"--- a/{path}", f"+++ b/{path}", hunk,
        *("-" + line for line in old), *("+" + line for line in new),
    ])
    return {"type": "diff", "id": key, "path": path, "diff": diff[:131072]}
