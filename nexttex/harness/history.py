"""Private, append-only coding agent transcripts, independent of live windows."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import secrets
import sqlite3
import time
from typing import Iterable, Iterator

from nexttex.safepath import ensure_private_dir_nofollow
from .gui_messages import Event, MAX_EVENTS, REPLAY_BYTES
from .native_history import NativeHistory, valid_native_id

_ID = re.compile(r"c_[0-9a-f]{32}")
STORED_EVENTS = ("user", "text", "tool", "diff", "usage", "done")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY, provider TEXT NOT NULL, title TEXT NOT NULL,
    updated INTEGER NOT NULL, native_id TEXT NOT NULL, mode TEXT NOT NULL,
    model TEXT NOT NULL, effort TEXT NOT NULL, terminal_offset INTEGER
);
CREATE INDEX IF NOT EXISTS recent ON conversations(updated DESC, id DESC);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY, conversation TEXT NOT NULL, body BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS timeline ON events(conversation, seq);
"""


class History:
    """One index per user and project. The sandbox never mounts this directory."""

    def __init__(self, base: Path, user: str, project: str):
        scope = json.dumps([user, project]).encode()
        self.base = base
        self.partition = hashlib.sha256(scope).hexdigest()
        self.root = base / self.partition

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        directory = ensure_private_dir_nofollow(self.base, self.partition)
        path = directory / "history.sqlite"
        if path.is_symlink():
            raise PermissionError("Invalid history database.")
        with closing(sqlite3.connect(path)) as db, db:
            db.row_factory = sqlite3.Row
            db.executescript(_SCHEMA)
            yield db

    def new(self, provider: str) -> Conversation:
        return Conversation(self, "c_" + secrets.token_hex(16), provider)

    def load(self, key: str) -> Conversation | None:
        if not _ID.fullmatch(key):
            return None
        with self.connect() as db:
            row = db.execute("SELECT * FROM conversations WHERE id=?", (key,)).fetchone()
        return Conversation(self, **dict(row)) if row else None

    def recover(self, opened: set[str]) -> None:
        """Index terminal sessions interrupted by a server or machine restart."""
        with self.connect() as db:
            pending = db.execute("SELECT * FROM conversations WHERE terminal_offset IS NOT NULL").fetchall()
        for row in pending:
            if row["id"] not in opened:
                Conversation(self, **dict(row)).finish_terminal()

    def list(self, *, offset: int = 0, limit: int = 40, search: str = "", provider: str = "") -> list[Event]:
        with self.connect() as db:
            rows = db.execute("""
                SELECT id, provider, title, updated FROM conversations
                WHERE title <> '' AND instr(lower(title), lower(?)) AND (? = '' OR provider = ?)
                ORDER BY updated DESC, id DESC LIMIT ? OFFSET ?
            """, (search, provider, provider, limit, offset))
            return [dict(row) for row in rows]

    def page(self, key: str, *, before: int = 0) -> tuple[list[Event], int]:
        """Read a bounded page newest first and return it in display order."""
        events: list[Event] = []
        size = cursor = 0
        with self.connect() as db:
            rows = db.execute("""
                SELECT seq, body FROM events WHERE conversation=? AND seq < ?
                ORDER BY seq DESC LIMIT ?
            """, (key, before or 2**63 - 1, MAX_EVENTS + 1))
            for seq, body in rows:
                if events and (size + len(body) > REPLAY_BYTES or len(events) == MAX_EVENTS):
                    return events[::-1], cursor
                events.append(json.loads(body))
                size += len(body)
                cursor = seq
        return events[::-1], 0


@dataclass
class Conversation:
    history: History
    id: str
    provider: str
    title: str = ""
    updated: int = 0
    native_id: str = ""
    mode: str = "auto"
    model: str = ""
    effort: str = ""
    terminal_offset: int | None = None

    @property
    def native(self) -> NativeHistory:
        return NativeHistory(self.history.root / self.id, self.provider)

    @property
    def resume_id(self) -> str:
        # Some vendors allocate a transient id before the first prompt and
        # only create their resumable transcript when that prompt is sent.
        return self.native_id if self.title else ""

    def accept_native_id(self, value: str) -> None:
        if not valid_native_id(value) or (self.resume_id and value != self.resume_id):
            raise ValueError("The agent returned an unexpected conversation identifier.")
        self.native_id = value

    def prepare(self, gui: bool) -> None:
        ensure_private_dir_nofollow(self.history.base, self.history.partition, self.id)
        if self.terminal_offset is not None:
            self.finish_terminal()
        if self.title:
            native_id, path = self.native.locate(self.native_id)
            if not native_id:
                raise ValueError("Original agent session unavailable. Saved messages are still in history.")
            self.native_id = native_id
        else:
            path = None
            self.native_id = ""
        if not gui:
            self.terminal_offset = path.stat().st_size if path else 0
            self.save([])

    def finish_terminal(self) -> None:
        if self.terminal_offset is None:
            return
        offset = self.terminal_offset
        native_id, path = self.native.locate(self.native_id)
        if native_id:
            self.native_id = native_id
        self.terminal_offset = None
        try:
            self.save(self.native.read(path, offset) if path else [])
        except BaseException:
            self.terminal_offset = offset
            raise

    def save(self, events: Iterable[Event]) -> None:
        if self.native_id and not valid_native_id(self.native_id):
            raise ValueError("Invalid native conversation identifier.")
        with self.history.connect() as db:
            for event in events:
                if event["type"] not in STORED_EVENTS:
                    continue
                if not self.title and event["type"] == "user":
                    files = event.get("attachments") or []
                    self.title = " ".join(event["text"].split())[:120] or (
                        Path(files[0]).name[:120] if files else "…"
                    )
                body = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode()
                db.execute("INSERT INTO events(conversation, body) VALUES (?, ?)", (self.id, body))
                self.updated = time.time_ns() // 1_000_000
            db.execute("""
                INSERT INTO conversations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET title=excluded.title, updated=excluded.updated,
                native_id=excluded.native_id, mode=excluded.mode, model=excluded.model,
                effort=excluded.effort, terminal_offset=excluded.terminal_offset
            """, (self.id, self.provider, self.title, self.updated, self.native_id,
                  self.mode, self.model, self.effort, self.terminal_offset))


@dataclass
class ConversationSlot:
    """The window and either transport share this reference across process changes."""

    current: Conversation
