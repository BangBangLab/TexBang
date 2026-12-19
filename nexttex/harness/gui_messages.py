"""The public workbench message boundary, independent of each CLI's RPC."""

from __future__ import annotations

from collections import deque
import json
import mimetypes
from pathlib import Path
from typing import Any

from nexttex import attachments
from nexttex.safepath import is_safe_regular_file, read_bytes_nofollow
from .gui_protocol import Attachment

Event = dict[str, Any]
MAX_PROMPT = 64_000
REPLAY_BYTES = 2 * 1024 * 1024
MAX_EVENTS = 4096
_TEXT_ENVELOPE = len(json.dumps({"type": "text", "text": ""}))


def field(message: Event, name: str, limit: int = 256) -> str:
    value = message.get(name, "")
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise ValueError(f"Invalid {name}.")
    value.encode("utf-8")  # Refuse unpaired JSON surrogates before changing session state.
    return value


def read_prompt(
    message: Event, root: Path, state: Path,
) -> tuple[Event, str, list[Attachment]]:
    """Read uploaded images without giving a client arbitrary filesystem access."""
    text = field(message, "text", MAX_PROMPT)
    paths = message.get("attachments", [])
    if not isinstance(paths, list) or len(paths) > attachments.MOST:
        raise ValueError("Invalid attachment list.")
    if not text.strip() and not paths:
        raise ValueError("Enter a message or attach a file.")

    images: list[Attachment] = []
    files: list[attachments.Handed] = []
    for relative in paths:
        if not isinstance(relative, str) or len(relative) > 256 or any(c in relative for c in "\0\\\n\r"):
            raise ValueError("Invalid attachment path.")
        name = Path(relative).name
        if relative != f".nexttex/attachments/{name}" or not attachments.kind_of(name):
            raise ValueError("Invalid attachment path.")
        path = attachments.directory(state) / name
        if not is_safe_regular_file(path, root=state):
            raise ValueError("Attachment no longer available.")
        kind = attachments.kind_of(name)
        extra = path.with_name(name + (".png" if kind == "picture" else ".txt"))
        readable = None
        if is_safe_regular_file(extra, root=state):
            readable = f".nexttex/attachments/{extra.name}"
        if kind == "picture":
            image = extra if readable else path
            mime = mimetypes.guess_type(image.name)[0]
            if len(images) >= attachments.MOST_PICTURES or mime not in attachments.KINDS:
                raise ValueError("Attach up to six PNG, JPEG, GIF or WebP images.")
            data = read_bytes_nofollow(image, root=state, max_bytes=attachments.LIMIT + 1)
            if not data or len(data) > attachments.LIMIT:
                raise ValueError("Image unavailable or too large.")
            images.append(Attachment(
                image.name, str(root / ".nexttex" / "attachments" / image.name), mime, data,
            ))
        else:
            files.append(attachments.Handed(relative, kind, readable))
    prompt = "\n\n".join(filter(None, [attachments.sentence(files), text]))
    return {"type": "user", "text": text, "attachments": paths}, prompt, images


class GuiTranscript:
    """A bounded per-window replay with outstanding decisions kept until answered."""

    def __init__(self) -> None:
        self.history: deque[tuple[Event, int]] = deque()
        self.size = 0
        self.pending: dict[str, Event] = {}
        self.commands: list[Event] = []

    def append(self, event: Event) -> None:
        kind = event["type"]
        if kind == "commands":
            self.commands = event["commands"]
        elif kind in ("question", "permission"):
            self.pending[event["id"]] = event
        elif kind == "answered":
            self.pending.pop(event["id"], None)
        elif kind not in ("models", "ready", "session", "started"):
            if kind == "done":
                self.pending.clear()
            size = len(json.dumps(event, ensure_ascii=False).encode())
            if kind == "text" and self.history:
                last, previous = self.history[-1]
                if last["type"] == "text" and previous + size < 16_384:
                    self.history.pop()
                    self.size -= previous
                    event = {"type": "text", "text": last["text"] + event["text"]}
                    size += previous - _TEXT_ENVELOPE
            self.history.append((event, size))
            self.size += size
            while self.size > REPLAY_BYTES or len(self.history) > MAX_EVENTS:
                self.size -= self.history.popleft()[1]

    def replay(self) -> list[Event]:
        return [event for event, _ in self.history] + list(self.pending.values())
