"""One versioned record per annotation, shared by all readers of a project."""
from __future__ import annotations

import json
import secrets
from collections.abc import Callable, Iterable

from .db import Database


class Conflict(ValueError):
    """Another editor has already changed this mark."""


def _upgrade(data: dict, key: str) -> dict:
    """V3 highlights lacked identities and timestamps. Keep those unknown."""
    if "status" in data:
        return data
    agent = data.get("author") == "agent"
    body = data.get("comment")
    return dict(data, purpose="revision", status="modified" if agent else "open",
                creator="", owner="", created=0, resolved={}, suggestion="", round=1,
                messages=[dict(id="m_" + key, body=body, name="", peer="", at=0, agent=agent,
                               role="completion" if agent else "instruction", round=1)] if body else [])


def _record(row) -> dict:
    return dict(_upgrade(json.loads(row["data"]), row["id"]), id=row["id"],
                revision=row["revision"], documentId=row["document_id"])


class Highlights:
    def __init__(self, db: Database, project_id: str):
        self.db = db
        self.project_id = project_id

    def import_once(self, legacy: Callable[[], Iterable[dict]]) -> None:
        """Import the manifest and commit its checkpoint together, even if empty."""
        sql = "SELECT version FROM annotation_imports WHERE project_id=?"
        if self.db.query_one(sql, (self.project_id,)):
            return
        with self.db.transaction() as conn:
            if conn.execute(sql, (self.project_id,)).fetchone():
                return
            for thread in legacy():
                self.change(None, thread)
            conn.execute("INSERT INTO annotation_imports VALUES (?, 1)", (self.project_id,))

    def listing(self, document_id: str = "") -> list[dict]:
        rows = self.db.query_all(
            "SELECT * FROM annotations WHERE project_id=? AND (?='' OR document_id=?) ORDER BY rowid",
            (self.project_id, document_id, document_id))
        return [_record(row) for row in rows]

    def get(self, mark_id: str, revision: int | None = None, document_id: str = "") -> dict:
        row = self.db.query_one("SELECT * FROM annotations WHERE project_id=? AND id=?", (self.project_id, mark_id))
        if not row or (revision is not None and revision != row["revision"]) or (
                document_id and document_id != row["document_id"]):
            raise Conflict("Annotation changed. Reload the current selection.")
        return _record(row)

    def change(self, old: dict | None, new: dict | None) -> dict | None:
        with self.db.transaction() as conn:
            if old:
                self.get(old["id"], old["revision"], old["documentId"])
            if not new:
                if old:
                    conn.execute("DELETE FROM annotations WHERE project_id=? AND id=?", (self.project_id, old["id"]))
                return None
            key = (old or new).get("id") or "h_" + secrets.token_hex(12)
            data = _upgrade({k: v for k, v in new.items() if k not in {"id", "revision", "documentId"}}, key)
            payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            revision = (old or new).get("revision", 0) + 1
            if old:
                conn.execute("UPDATE annotations SET document_id=?, revision=?, data=? WHERE id=? AND project_id=?",
                             (new["documentId"], revision, payload, key, self.project_id))
            else:
                if conn.execute("SELECT 1 FROM annotations WHERE project_id=? AND id=?",
                                (self.project_id, key)).fetchone():
                    raise Conflict("Annotation already exists.")
                conn.execute("INSERT INTO annotations VALUES (?,?,?,?,?)",
                             (self.project_id, key, new["documentId"], revision, payload))
            return dict(data, id=key, revision=revision, documentId=new["documentId"])
