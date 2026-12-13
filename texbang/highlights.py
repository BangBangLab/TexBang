"""Project review records. One optimistic transaction per visible gesture."""
from __future__ import annotations

import json
import secrets

from .db import Database


class Conflict(ValueError):
    """Another editor has already changed this mark."""


class Highlights:
    def __init__(self, db: Database, project_id: str):
        self.db = db
        self.project_id = project_id

    def listing(self, document_id: str = "") -> list[dict]:
        rows = self.db.query_all(
            "SELECT * FROM highlights WHERE project_id=? AND (?='' OR document_id=?) ORDER BY rowid",
            (self.project_id, document_id, document_id))
        return [dict(json.loads(row["data"]), id=row["id"], revision=row["revision"],
                     documentId=row["document_id"]) for row in rows]

    def get(self, mark_id: str, revision: int, document_id: str = "") -> dict:
        row = self.db.query_one("SELECT * FROM highlights WHERE project_id=? AND id=?", (self.project_id, mark_id))
        if not row or revision != row["revision"] or (document_id and document_id != row["document_id"]):
            raise Conflict("Highlight changed. Reload the current selection.")
        return dict(json.loads(row["data"]), id=mark_id, revision=revision, documentId=row["document_id"])

    def change(self, old: dict | None, new: dict | None, *, replace=False) -> dict | None:
        with self.db.transaction() as conn:
            if old:
                self.get(old["id"], old["revision"], old["documentId"])
            if old and (not new or replace):
                conn.execute("DELETE FROM highlights WHERE project_id=? AND id=?", (self.project_id, old["id"]))
            if not new:
                return None
            data = {key: new[key] for key in ("author", "anchors", "comment")}
            if new.get("placement"):
                data["placement"] = new["placement"]
            payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            revision = (old or new).get("revision", 0) + 1
            if old and not replace:
                key = old["id"]
                conn.execute("UPDATE highlights SET revision=?, data=? WHERE id=? AND project_id=?",
                             (revision, payload, key, self.project_id))
            else:
                key = new.get("id") if not replace else None
                key = key or "h_" + secrets.token_hex(12)
                conn.execute("INSERT INTO highlights(id,project_id,document_id,revision,data) VALUES (?,?,?,?,?)",
                             (key, self.project_id, new["documentId"], revision, payload))
            return dict(data, id=key, revision=revision, documentId=new["documentId"])

    def accept_all(self, document_id: str, visible: dict[str, int]) -> None:
        with self.db.transaction():
            for key, rev in visible.items():
                mark = self.get(key, rev, document_id)
                if mark["author"] != "agent":
                    raise Conflict("Only Agent highlights can be accepted.")
                self.change(mark, None)
