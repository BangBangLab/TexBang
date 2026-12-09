"""Security and operational audit log service backed by SQLite `audit_logs`."""

from __future__ import annotations

from dataclasses import dataclass
import json
import time
from typing import Any

from texbang.db import Database
from texbang.models import Principal


@dataclass(frozen=True)
class AuditEntry:
    id: int
    at: float
    actor_id: str
    actor_type: str
    action: str
    target_type: str
    target_id: str
    ip_address: str
    detail: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "at": self.at,
            "actorId": self.actor_id,
            "actorType": self.actor_type,
            "action": self.action,
            "targetType": self.target_type,
            "targetId": self.target_id,
            "ipAddress": self.ip_address,
            "detail": self.detail,
        }


def _row_to_entry(row) -> AuditEntry:
    try:
        parsed = json.loads(row["detail_json"] or "{}")
        detail = parsed if isinstance(parsed, dict) else {}
    except ValueError:
        detail = {}
    return AuditEntry(
        id=int(row["id"]),
        at=float(row["at"]),
        actor_id=str(row["actor_id"]),
        actor_type=str(row["actor_type"]),
        action=str(row["action"]),
        target_type=str(row["target_type"]),
        target_id=str(row["target_id"]),
        ip_address=str(row["ip_address"]),
        detail=detail,
    )


class AuditService:
    """Append-only structured audit trail for authentication, sharing, SSH, Agent tokens, and admin ops."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def record(
        self,
        *,
        actor_id: str,
        actor_type: str,
        action: str,
        target_type: str = "",
        target_id: str = "",
        ip_address: str = "",
        detail: dict[str, Any] | None = None,
    ) -> int:
        now = time.time()
        try:
            encoded = json.dumps(detail or {}, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            encoded = "{}"
        if len(encoded) > 4096:
            encoded = json.dumps({"truncated": True}, ensure_ascii=False)
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO audit_logs
                    (at, actor_id, actor_type, action, target_type, target_id, ip_address, detail_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    str(actor_id or "system")[:120],
                    str(actor_type or "system")[:40],
                    str(action or "unknown")[:120],
                    str(target_type or "")[:60],
                    str(target_id or "")[:120],
                    str(ip_address or "")[:80],
                    encoded,
                ),
            )
            return int(cur.lastrowid or 0)

    def record_principal(
        self,
        principal: Principal | None,
        *,
        action: str,
        target_type: str = "",
        target_id: str = "",
        ip_address: str = "",
        detail: dict[str, Any] | None = None,
    ) -> int:
        if principal is None:
            actor_id = "anonymous"
            actor_type = "anonymous"
        else:
            actor_id = principal.email or principal.id
            actor_type = principal.kind
        return self.record(
            actor_id=actor_id,
            actor_type=actor_type,
            action=action,
            target_type=target_type,
            target_id=target_id,
            ip_address=ip_address,
            detail=detail,
        )

    def _where(self, *, action: str = "", actor_id: str = "") -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        clean_action = (action or "").strip()
        if clean_action:
            if clean_action.endswith("."):
                clauses.append("action LIKE ?")
                params.append(f"{clean_action}%")
            else:
                clauses.append("action = ?")
                params.append(clean_action)
        clean_actor = (actor_id or "").strip()
        if clean_actor:
            clauses.append("actor_id = ?")
            params.append(clean_actor)
        if not clauses:
            return "", params
        return "WHERE " + " AND ".join(clauses), params

    def query(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        action: str = "",
        actor_id: str = "",
    ) -> list[AuditEntry]:
        cap = max(1, min(int(limit), 500))
        skip = max(0, int(offset))
        where_sql, params = self._where(action=action, actor_id=actor_id)
        rows = self.db.query_all(
            f"SELECT * FROM audit_logs {where_sql} ORDER BY at DESC, id DESC LIMIT ? OFFSET ?",
            (*params, cap, skip),
        )
        return [_row_to_entry(r) for r in rows]

    def count(self, *, action: str = "", actor_id: str = "") -> int:
        where_sql, params = self._where(action=action, actor_id=actor_id)
        row = self.db.query_one(
            f"SELECT COUNT(*) AS n FROM audit_logs {where_sql}",
            tuple(params),
        )
        return int(row["n"]) if row else 0
