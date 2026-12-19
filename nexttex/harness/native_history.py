"""Per-conversation native storage and the public text of terminal turns.

Only the listed vendor directories are writable by the child. Inspect them
after the child exits, never scrape terminal output or replay user input.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from typing import Iterator

from nexttex.safepath import ensure_private_dir_nofollow, is_safe_regular_file, open_nofollow
from .gui_protocol.base import Message, entries, obj, string, text_content
from .sandbox_exec import SANDBOX_HOME

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_NATIVE_ID = re.compile(_UUID)
_ROLLOUT = re.compile(rf"rollout-.+?-(?P<id>{_UUID})\.jsonl")
_DIRS = {
    "codex": (".codex/sessions", ".codex/sqlite"),
    "claude": (".claude/projects",),
    "agy": tuple(f".gemini/antigravity-cli/{d}" for d in ("conversations", "brain", "annotations")),
}
_LINE_LIMIT = 4 * 1024 * 1024


def valid_native_id(value: str) -> bool:
    return _NATIVE_ID.fullmatch(value) is not None


def _codex(record: Message) -> tuple[str, str]:
    payload = obj(record.get("payload"))
    if record.get("type") != "event_msg":
        return "", ""
    kind = payload.get("type")
    if kind in ("user_message", "agent_message"):
        return ("user" if kind == "user_message" else "text"), string(payload.get("message"))
    item = obj(payload.get("item"))
    if kind != "item_completed" or item.get("type") not in ("UserMessage", "AgentMessage"):
        return "", ""
    text = "\n".join(
        string(part.get("text")) for part in entries(item.get("content"))
        if part.get("type") in ("text", "Text")
    )
    return ("user" if item["type"] == "UserMessage" else "text"), text


def _message(provider: str, record: Message) -> tuple[str, str]:
    if provider == "codex":
        return _codex(record)
    kind = record.get("type")
    if provider == "claude":
        if kind in ("user", "assistant") and not (record.get("isMeta") or record.get("isSidechain")):
            return ("user" if kind == "user" else "text"), text_content(obj(record.get("message")).get("content"))
    elif provider == "agy":
        content = string(record.get("content"))
        if kind == "USER_INPUT" and content.startswith("<USER_REQUEST>"):
            request, end, _ = content.removeprefix("<USER_REQUEST>").partition("</USER_REQUEST>")
            if end:
                return "user", request.strip("\n")
        if kind == "PLANNER_RESPONSE":
            return "text", content
    return "", ""


def _children(parent: Path, *, directories: bool = False) -> Iterator[Path]:
    if parent.is_symlink() or not parent.is_dir():
        return
    with os.scandir(parent) as children:
        for child in children:
            if (child.is_dir if directories else child.is_file)(follow_symlinks=False):
                yield Path(child.path)


def _codex_subagent(path: Path) -> bool:
    """Codex writes delegated work beside the terminal's own rollout."""
    with os.fdopen(open_nofollow(path, os.O_RDONLY), "rb") as stream:
        try:
            record = obj(json.loads(stream.readline(_LINE_LIMIT)))
        except (ValueError, RecursionError):
            return False
    source = obj(record.get("payload")).get("source")
    return record.get("type") == "session_meta" and "subagent" in obj(source)


@dataclass(frozen=True)
class NativeHistory:
    root: Path
    provider: str

    def bindings(self, env: dict[str, str]) -> dict[Path, str]:
        if self.provider == "codex":
            env["CODEX_SQLITE_HOME"] = f"{SANDBOX_HOME}/.codex/sqlite"
        return {
            ensure_private_dir_nofollow(self.root, Path(path).name): f"{SANDBOX_HOME}/{path}"
            for path in _DIRS[self.provider]
        }

    def _records(self) -> Iterator[tuple[str, Path]]:
        if self.provider == "codex":
            for year in _children(self.root / "sessions", directories=True):
                for month in _children(year, directories=True):
                    for day in _children(month, directories=True):
                        for path in _children(day):
                            if match := _ROLLOUT.fullmatch(path.name):
                                yield match["id"], path
        elif self.provider == "claude":
            for workspace in _children(self.root / "projects", directories=True):
                for path in _children(workspace):
                    if path.suffix == ".jsonl" and valid_native_id(path.stem):
                        yield path.stem, path
        else:
            for path in _children(self.root / "conversations"):
                if path.suffix == ".db" and valid_native_id(path.stem):
                    yield path.stem, path

    def locate(self, native_id: str) -> tuple[str, Path | None]:
        """Never choose another thread just because it was updated more recently."""
        for key, path in self._records():
            if native_id and key != native_id:
                continue
            if not is_safe_regular_file(path, root=self.root):
                continue
            if not native_id and self.provider == "codex" and _codex_subagent(path):
                continue
            if self.provider == "agy":
                path = self.root / "brain" / key / ".system_generated/logs/transcript.jsonl"
                if not is_safe_regular_file(path, root=self.root):
                    return key, None
            return key, path
        return "", None

    def read(self, path: Path, offset: int) -> Iterator[Message]:
        """Skip oversized/base64 records without allocating an unbounded line."""
        if not is_safe_regular_file(path, root=self.root):
            return
        with os.fdopen(open_nofollow(path, os.O_RDONLY), "rb") as stream:
            stream.seek(offset)
            while line := stream.readline(_LINE_LIMIT):
                if not line.endswith(b"\n"):
                    while line and not line.endswith(b"\n"):
                        line = stream.readline(_LINE_LIMIT)
                    continue
                try:
                    kind, text = _message(self.provider, obj(json.loads(line)))
                    text.encode("utf-8")
                except (ValueError, UnicodeError, RecursionError):
                    continue
                if kind and text:
                    yield {"type": kind, "text": text}
