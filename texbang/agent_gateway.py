"""Project-scoped revocable Agent tokens, live Agent presence, and CRDT-safe edit engine."""

from __future__ import annotations

import secrets
import sqlite3
import threading
import time
from typing import Iterable

from nexttex import auth as crypto_auth
from texbang.db import Database
from texbang.models import AgentTokenRecord, Principal, VALID_AGENT_SCOPES

AGENT_TOKEN_PREFIX = "tb_agt_"
TOUCH_INTERVAL = 60.0
PRESENCE_TTL = 30.0


class AgentGatewayError(ValueError):
    """Domain error for Agent token or edit operations."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _row_to_token(row: sqlite3.Row) -> AgentTokenRecord:
    raw_scopes = [s.strip() for s in str(row["scopes"] or "").split(",") if s.strip()]
    return AgentTokenRecord(
        id=row["id"],
        project_id=row["project_id"],
        created_by=row["created_by"],
        agent_name=row["agent_name"],
        scopes=frozenset(s for s in raw_scopes if s in VALID_AGENT_SCOPES),
        created_at=float(row["created_at"]),
        expires_at=float(row["expires_at"]) if row["expires_at"] is not None else None,
        last_used_at=float(row["last_used_at"]) if row["last_used_at"] is not None else None,
        revoked_at=float(row["revoked_at"]) if row["revoked_at"] is not None else None,
    )


class AgentPresenceTracker:
    """In-memory tracker of active external SSH/MCP Agents per project."""

    def __init__(self, ttl: float = PRESENCE_TTL) -> None:
        self._lock = threading.Lock()
        self._ttl = ttl
        self._by_project: dict[str, dict[str, dict]] = {}

    def touch(
        self,
        project_id: str,
        agent_id: str,
        agent_name: str,
        *,
        path: str = "",
        line: int = 1,
        action: str = "working",
    ) -> list[dict]:
        now = time.time()
        with self._lock:
            room = self._by_project.setdefault(project_id, {})
            room[agent_id] = {
                "agentId": agent_id,
                "agentName": agent_name,
                "path": path,
                "line": max(1, int(line or 1)),
                "action": (action or "working")[:80],
                "updatedAt": now,
            }
            return self._prune_locked(project_id, now)

    def active_for(self, project_id: str) -> list[dict]:
        now = time.time()
        with self._lock:
            return self._prune_locked(project_id, now)

    def clear_project(self, project_id: str) -> None:
        with self._lock:
            self._by_project.pop(project_id, None)

    def _prune_locked(self, project_id: str, now: float) -> list[dict]:
        room = self._by_project.get(project_id)
        if not room:
            return []
        cutoff = now - self._ttl
        live = {aid: info for aid, info in room.items() if float(info["updatedAt"]) >= cutoff}
        if live:
            self._by_project[project_id] = live
        else:
            self._by_project.pop(project_id, None)
        return sorted(live.values(), key=lambda x: x["agentName"].casefold())


class AgentGatewayService:
    """Manages project-scoped Agent tokens and live external Agent presence."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.presence = AgentPresenceTracker()

    def create_token(
        self,
        project_id: str,
        agent_name: str,
        *,
        scopes: Iterable[str] = ("read", "write", "compile", "comment"),
        created_by: str | None = None,
        ttl_days: int | None = 30,
    ) -> tuple[str, AgentTokenRecord]:
        clean_name = " ".join((agent_name or "").strip().split())
        if not clean_name or len(clean_name) > 64:
            raise AgentGatewayError("Enter an agent name between 1 and 64 characters.", status=400)
        scope_set = {str(s).strip() for s in scopes if str(s).strip()}
        if not scope_set or not scope_set.issubset(VALID_AGENT_SCOPES):
            raise AgentGatewayError(
                f"Valid scopes are: {', '.join(sorted(VALID_AGENT_SCOPES))}.",
                status=400,
            )
        now = time.time()
        expires_at = None
        if ttl_days is not None:
            if not isinstance(ttl_days, int) or ttl_days < 1 or ttl_days > 365:
                raise AgentGatewayError("Token lifetime must be between 1 and 365 days.", status=400)
            expires_at = now + ttl_days * 86400

        raw_token = f"{AGENT_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
        token_hash = crypto_auth.token_fingerprint(raw_token)
        token_id = f"atok_{secrets.token_hex(8)}"
        encoded_scopes = ",".join(sorted(scope_set))

        with self.db.transaction() as conn:
            if not conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
                raise AgentGatewayError("Project not found.", status=404)
            creator = created_by if created_by and conn.execute(
                "SELECT 1 FROM users WHERE id = ?", (created_by,)
            ).fetchone() else None
            conn.execute(
                """
                INSERT INTO agent_tokens
                    (id, token_hash, project_id, created_by, agent_name, scopes, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (token_id, token_hash, project_id, creator, clean_name, encoded_scopes, now, expires_at),
            )
            row = conn.execute("SELECT * FROM agent_tokens WHERE id = ?", (token_id,)).fetchone()
        return raw_token, _row_to_token(row)

    def list_tokens(self, project_id: str) -> list[AgentTokenRecord]:
        rows = self.db.query_all(
            "SELECT * FROM agent_tokens WHERE project_id = ? ORDER BY created_at DESC",
            (project_id,),
        )
        return [_row_to_token(r) for r in rows]

    def revoke_token(self, project_id: str, token_id: str) -> AgentTokenRecord:
        now = time.time()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM agent_tokens WHERE id = ? AND project_id = ?",
                (token_id, project_id),
            ).fetchone()
            if row is None:
                raise AgentGatewayError("Agent token not found.", status=404)
            if row["revoked_at"] is None:
                conn.execute("UPDATE agent_tokens SET revoked_at = ? WHERE id = ?", (now, token_id))
                row = conn.execute("SELECT * FROM agent_tokens WHERE id = ?", (token_id,)).fetchone()
        return _row_to_token(row)

    def resolve_token(self, raw_token: str) -> Principal | None:
        if not raw_token or not raw_token.startswith(AGENT_TOKEN_PREFIX):
            return None
        token_hash = crypto_auth.token_fingerprint(raw_token)
        row = self.db.query_one("SELECT * FROM agent_tokens WHERE token_hash = ?", (token_hash,))
        if row is None:
            return None
        now = time.time()
        if row["revoked_at"] is not None:
            return None
        if row["expires_at"] is not None and now >= float(row["expires_at"]):
            return None
        record = _row_to_token(row)
        if record.last_used_at is None or (now - record.last_used_at) >= TOUCH_INTERVAL:
            with self.db.transaction() as conn:
                conn.execute("UPDATE agent_tokens SET last_used_at = ? WHERE id = ?", (now, record.id))
        return Principal(
            kind="agent",
            id=f"agt:{record.id}",
            email="",
            display_name=record.agent_name,
            role="member",
            scopes=record.scopes,
            scoped_project_id=record.project_id,
            agent_token_id=record.id,
        )


def compute_patched_text(
    current: str,
    *,
    old_text: str | None = None,
    new_text: str = "",
    replace_all: bool = False,
    start_line: int | None = None,
    end_line: int | None = None,
) -> tuple[str, int]:
    """Compute a deterministic edit over `current` and return `(updated_text, landing_line)`.

    Supports either exact substring matching (`old_text`) or 1-based inclusive
    line-range replacement (`start_line`, `end_line`).
    """
    if old_text is not None:
        if old_text == "":
            raise AgentGatewayError("old_text must not be empty.", status=400)
        count = current.count(old_text)
        if count == 0:
            raise AgentGatewayError("old_text was not found in the current document.", status=409)
        if count > 1 and not replace_all:
            raise AgentGatewayError(
                f"old_text matched {count} places; pass a more specific snippet or set replace_all=true.",
                status=409,
            )
        idx = current.find(old_text)
        landing_line = current[:idx].count("\n") + 1
        updated = current.replace(old_text, new_text) if replace_all else current.replace(old_text, new_text, 1)
        return updated, landing_line

    if start_line is not None:
        if isinstance(start_line, bool) or not isinstance(start_line, int):
            try:
                if isinstance(start_line, bool):
                    raise ValueError
                start_line = int(start_line)
            except (TypeError, ValueError) as exc:
                raise AgentGatewayError("start_line must be an integer.", status=400) from exc
        if end_line is not None:
            if isinstance(end_line, bool) or not isinstance(end_line, int):
                try:
                    if isinstance(end_line, bool):
                        raise ValueError
                    end_line = int(end_line)
                except (TypeError, ValueError) as exc:
                    raise AgentGatewayError("end_line must be an integer.", status=400) from exc
        lines = current.splitlines(keepends=True)
        if not lines and start_line == 1:
            if end_line is not None and end_line not in (0, 1):
                raise AgentGatewayError(
                    f"end_line {end_line} is out of range for an empty file.",
                    status=400,
                )
            return new_text, 1
        if start_line < 1 or start_line > len(lines) + 1:
            raise AgentGatewayError(
                f"start_line {start_line} is out of range (file has {len(lines)} lines).",
                status=400,
            )
        if start_line == len(lines) + 1:
            if end_line is not None and end_line != start_line:
                raise AgentGatewayError(
                    f"end_line {end_line} is out of range (start_line={start_line}, total={len(lines)}).",
                    status=400,
                )
            prefix = "".join(lines)
            if prefix and new_text and not prefix.endswith("\n"):
                prefix += "\n"
            return prefix + new_text, start_line
        stop = end_line if end_line is not None else start_line
        if stop < start_line or stop > len(lines):
            raise AgentGatewayError(
                f"end_line {stop} is out of range (start_line={start_line}, total={len(lines)}).",
                status=400,
            )
        replacement = new_text
        if replacement and not replacement.endswith("\n") and stop < len(lines):
            replacement += "\n"
        updated = "".join(lines[: start_line - 1]) + replacement + "".join(lines[stop:])
        return updated, start_line

    raise AgentGatewayError("Provide either old_text or start_line for an edit.", status=400)
