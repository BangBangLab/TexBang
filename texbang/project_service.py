"""Multi-user project ownership, lab sharing ACL, and per-user project preferences."""

from __future__ import annotations

import secrets
import sqlite3
import time
from pathlib import Path

from nexttex import sshpaths
from nexttex.project import ProjectConfig
from texbang.db import Database
from texbang.models import (
    Principal,
    ProjectMember,
    ProjectRecord,
    ProjectRole,
    ProjectSourceKind,
    TexBangError,
    VALID_PROJECT_ROLES,
)


class ProjectError(TexBangError):
    """Domain error with an HTTP status code."""


def _row_to_project(row: sqlite3.Row) -> ProjectRecord:
    return ProjectRecord(
        id=row["id"],
        name=row["name"],
        root_path=row["root_path"],
        owner_id=row["owner_id"],
        source_kind=row["source_kind"],
        state=row["state"],
        state_at=float(row["state_at"]),
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
    )


def _row_to_member(row: sqlite3.Row) -> ProjectMember:
    return ProjectMember(
        project_id=row["project_id"],
        user_id=row["user_id"],
        role=row["role"],
        email=row["email"],
        display_name=row["display_name"],
        added_by=row["added_by"],
        created_at=float(row["created_at"]),
    )


class ProjectService:
    """Authoritative SQLite store for project ownership, memberships and ACL lookups."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def _migrate_project_id_locked(
        self,
        conn: sqlite3.Connection,
        old_id: str,
        new_id: str,
        *,
        new_root: str,
        new_name: str | None = None,
    ) -> sqlite3.Row | None:
        """Atomically re-key a project and all dependent rows without triggering ON DELETE CASCADE."""
        old_row = conn.execute("SELECT * FROM projects WHERE id = ?", (old_id,)).fetchone()
        if old_row is None:
            return None
        now = time.time()
        clean_name = (new_name or old_row["name"])[:80]
        if old_id == new_id:
            conn.execute(
                "UPDATE projects SET name = ?, root_path = ?, updated_at = ? WHERE id = ?",
                (clean_name, new_root, now, old_id),
            )
            return conn.execute("SELECT * FROM projects WHERE id = ?", (old_id,)).fetchone()

        if conn.execute("SELECT 1 FROM projects WHERE id = ?", (new_id,)).fetchone():
            raise ProjectError("A project is already registered at the destination path.", status=409)

        # Free UNIQUE(root_path) on the old row before inserting the replacement primary key.
        sentinel = f"__migrating__:{old_id}:{secrets.token_hex(6)}"
        conn.execute("UPDATE projects SET root_path = ? WHERE id = ?", (sentinel, old_id))
        conn.execute(
            """
            INSERT INTO projects
                (id, name, root_path, owner_id, source_kind, state, state_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_id,
                clean_name,
                new_root,
                old_row["owner_id"],
                old_row["source_kind"],
                old_row["state"],
                old_row["state_at"],
                old_row["created_at"],
                now,
            ),
        )
        for table in (
            "project_members",
            "ssh_keys",
            "ssh_project_bindings",
            "agent_tokens",
            "agent_conversations",
        ):
            conn.execute(f"UPDATE {table} SET project_id = ? WHERE project_id = ?", (new_id, old_id))
        conn.execute(
            "UPDATE user_preferences SET scope = ? WHERE scope = ?",
            (f"project:{new_id}", f"project:{old_id}"),
        )
        conn.execute("DELETE FROM projects WHERE id = ?", (old_id,))
        return conn.execute("SELECT * FROM projects WHERE id = ?", (new_id,)).fetchone()

    def check_path_access_conflict(
        self,
        target_root: str | Path,
        *,
        owner_id: str | None,
        exclude_project_id: str | None = None,
        managed_root: str | Path | None = None,
    ) -> None:
        """Raise 409 if `target_root` overlaps another user's project or encloses managed_root."""
        resolved = Path(target_root).resolve()
        if managed_root is not None:
            managed = Path(managed_root).resolve()
            if resolved == managed or managed.is_relative_to(resolved):
                raise ProjectError(
                    "Cannot register the managed projects directory or its parent as a project.",
                    status=409,
                )
        rows = self.db.query_all("SELECT id, root_path, owner_id FROM projects")
        members_by_project: dict[str, set[str]] = {}
        for mrow in self.db.query_all("SELECT project_id, user_id FROM project_members"):
            members_by_project.setdefault(str(mrow["project_id"]), set()).add(str(mrow["user_id"]))
        for row in rows:
            pid = str(row["id"])
            if exclude_project_id and pid == exclude_project_id:
                continue
            raw_root = str(row["root_path"] or "")
            if not raw_root or raw_root.startswith("__migrating__:"):
                continue
            try:
                existing = Path(raw_root).resolve()
            except (OSError, ValueError):
                continue
            existing_owner = row["owner_id"]
            members = members_by_project.get(pid, set())
            belongs_to_other = owner_id is not None and (
                (existing_owner is not None and existing_owner != owner_id)
                or (existing_owner is None and bool(members - {owner_id}))
            )
            if not belongs_to_other:
                continue
            if resolved == existing:
                raise ProjectError("This project already belongs to another owner.", status=409)
            if resolved.is_relative_to(existing) or existing.is_relative_to(resolved):
                raise ProjectError(
                    "This directory overlaps a project belonging to another owner.",
                    status=409,
                )

    def check_relocate_conflict(self, old_id: str, new_id: str, new_root: str | Path) -> None:
        """Raise 409 if another DB project already occupies `new_id` or `new_root`."""
        resolved = str(Path(new_root).resolve())
        if old_id == new_id:
            return
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 FROM projects WHERE id = ?", (new_id,)).fetchone():
                raise ProjectError("A project is already registered at the destination path.", status=409)
            if conn.execute(
                "SELECT 1 FROM projects WHERE root_path = ? AND id != ?",
                (resolved, old_id),
            ).fetchone():
                raise ProjectError("A project is already registered at the destination path.", status=409)

    def relocate_project(
        self,
        old_id: str,
        new_id: str,
        new_root: str | Path,
        *,
        name: str | None = None,
    ) -> ProjectRecord | None:
        """Relocate a project to `new_root`/`new_id` while preserving memberships, tokens, bindings, and chats."""
        resolved = str(Path(new_root).resolve())
        with self.db.transaction() as conn:
            row = self._migrate_project_id_locked(
                conn, old_id, new_id, new_root=resolved, new_name=name
            )
        return _row_to_project(row) if row is not None else None

    def ensure_registered(
        self,
        project_id: str,
        root: str | Path,
        *,
        name: str = "",
    ) -> ProjectRecord:
        """Return the DB row for `project_id`, registering a disk-only project if absent."""
        existing = self.get_project(project_id)
        if existing is not None:
            return existing
        root_path = Path(root)
        display_name = name
        if not display_name:
            cfg = ProjectConfig.load(root_path) if root_path.is_dir() else ProjectConfig(name=root_path.name)
            display_name = cfg.name or root_path.name
        kind: ProjectSourceKind = "ssh" if sshpaths.origin(root_path) else "local"
        return self.register_project(project_id, display_name, root_path, source_kind=kind)

    def register_project(
        self,
        project_id: str,
        name: str,
        root_path: str | Path,
        *,
        owner_id: str | None = None,
        source_kind: ProjectSourceKind = "managed",
        state: str = "active",
    ) -> ProjectRecord:
        now = time.time()
        resolved = str(Path(root_path).resolve())
        clean_name = (name or Path(resolved).name)[:80]
        with self.db.transaction() as conn:
            real_owner = None
            if owner_id and conn.execute("SELECT 1 FROM users WHERE id = ?", (owner_id,)).fetchone():
                real_owner = owner_id
            existing = conn.execute(
                "SELECT id, owner_id FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
            if existing is None:
                # If an older row already points at this root_path under a different id, migrate it safely.
                by_path = conn.execute(
                    "SELECT id, owner_id FROM projects WHERE root_path = ? AND id != ?",
                    (resolved, project_id),
                ).fetchone()
                if by_path is not None:
                    by_path_owner = by_path["owner_id"]
                    by_path_id = str(by_path["id"])
                    if real_owner is not None and (
                        (by_path_owner is not None and by_path_owner != real_owner)
                        or (
                            by_path_owner is None
                            and conn.execute(
                                "SELECT 1 FROM project_members WHERE project_id = ? AND user_id != ? LIMIT 1",
                                (by_path_id, real_owner),
                            ).fetchone()
                            is not None
                        )
                    ):
                        raise ProjectError("This project already belongs to another owner.", status=409)
                    self._migrate_project_id_locked(
                        conn,
                        by_path_id,
                        project_id,
                        new_root=resolved,
                        new_name=clean_name,
                    )
                    conn.execute(
                        """
                        UPDATE projects
                        SET source_kind = ?, state = ?, updated_at = ?, owner_id = COALESCE(owner_id, ?)
                        WHERE id = ?
                        """,
                        (source_kind, state, now, real_owner, project_id),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO projects (id, name, root_path, owner_id, source_kind, state, state_at, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (project_id, clean_name, resolved, real_owner, source_kind, state, now, now, now),
                    )
            else:
                existing_owner = existing["owner_id"]
                if real_owner is not None and (
                    (existing_owner is not None and existing_owner != real_owner)
                    or (
                        existing_owner is None
                        and conn.execute(
                            "SELECT 1 FROM project_members WHERE project_id = ? AND user_id != ? LIMIT 1",
                            (project_id, real_owner),
                        ).fetchone()
                        is not None
                    )
                ):
                    raise ProjectError("This project already belongs to another owner.", status=409)
                conn.execute(
                    """
                    UPDATE projects
                    SET name = ?, root_path = ?, source_kind = ?, state = ?, updated_at = ?,
                        owner_id = COALESCE(owner_id, ?)
                    WHERE id = ?
                    """,
                    (clean_name, resolved, source_kind, state, now, real_owner, project_id),
                )
            if real_owner is not None:
                conn.execute(
                    """
                    INSERT INTO project_members (project_id, user_id, role, added_by, created_at)
                    VALUES (?, ?, 'owner', ?, ?)
                    ON CONFLICT(project_id, user_id) DO NOTHING
                    """,
                    (project_id, real_owner, real_owner, now),
                )
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return _row_to_project(row)

    def sync_from_legacy_registry(self, entries: list[dict]) -> None:
        """Mirror legacy registry projects into SQLite without overwriting existing owners."""
        now = time.time()
        with self.db.transaction() as conn:
            for entry in entries:
                pid = str(entry.get("id") or "")
                raw_path = str(entry.get("path") or "")
                if not pid or not raw_path:
                    continue
                exists = conn.execute("SELECT id FROM projects WHERE id = ?", (pid,)).fetchone()
                if exists is not None:
                    continue
                kind = "ssh" if (entry.get("source") or {}).get("kind") == "ssh" else "local"
                name = str(entry.get("name") or Path(raw_path).name)[:80]
                state = str(entry.get("state") or "active")
                if state not in ("active", "archived", "trashed"):
                    state = "active"
                state_at = float(entry.get("stateAt") or now)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO projects
                        (id, name, root_path, owner_id, source_kind, state, state_at, created_at, updated_at)
                    VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?)
                    """,
                    (pid, name, raw_path, kind, state, state_at, now, now),
                )

    def get_project(self, project_id: str) -> ProjectRecord | None:
        row = self.db.query_one("SELECT * FROM projects WHERE id = ?", (project_id,))
        return _row_to_project(row) if row else None

    def update_project_meta(
        self,
        project_id: str,
        *,
        name: str | None = None,
        state: str | None = None,
        root_path: str | Path | None = None,
    ) -> None:
        now = time.time()
        with self.db.transaction() as conn:
            if name is not None:
                conn.execute(
                    "UPDATE projects SET name = ?, updated_at = ? WHERE id = ?",
                    (name[:80], now, project_id),
                )
            if state is not None and state in ("active", "archived", "trashed"):
                conn.execute(
                    "UPDATE projects SET state = ?, state_at = ?, updated_at = ? WHERE id = ?",
                    (state, now, now, project_id),
                )
            if root_path is not None:
                conn.execute(
                    "UPDATE projects SET root_path = ?, updated_at = ? WHERE id = ?",
                    (str(Path(root_path).resolve()), now, project_id),
                )

    def delete_project(self, project_id: str) -> None:
        key_paths: list[Path] = []
        with self.db.transaction() as conn:
            for row in conn.execute(
                "SELECT private_key_path FROM ssh_keys WHERE project_id = ?",
                (project_id,),
            ).fetchall():
                raw = str(row["private_key_path"] or "").strip()
                if raw:
                    key_paths.append(Path(raw))
            conn.execute(
                "DELETE FROM user_preferences WHERE scope = ?",
                (f"project:{project_id}",),
            )
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        for key_path in key_paths:
            key_path.unlink(missing_ok=True)
            Path(f"{key_path}.pub").unlink(missing_ok=True)

    # --- ACL & memberships ------------------------------------------------

    def role_for(self, project_id: str, user_id: str) -> ProjectRole | None:
        row = self.db.query_one(
            "SELECT role FROM project_members WHERE project_id = ? AND user_id = ?",
            (project_id, user_id),
        )
        return row["role"] if row else None

    def list_members(self, project_id: str) -> list[ProjectMember]:
        rows = self.db.query_all(
            """
            SELECT pm.project_id, pm.user_id, pm.role, pm.added_by, pm.created_at,
                   u.email, u.display_name
            FROM project_members pm
            JOIN users u ON u.id = pm.user_id
            WHERE pm.project_id = ? AND u.status = 'active'
            ORDER BY
                CASE pm.role WHEN 'owner' THEN 0 WHEN 'editor' THEN 1 ELSE 2 END,
                u.display_name ASC,
                u.email ASC
            """,
            (project_id,),
        )
        return [_row_to_member(r) for r in rows]

    def add_or_update_member(
        self,
        project_id: str,
        *,
        user_id: str | None = None,
        email: str | None = None,
        role: ProjectRole = "editor",
        added_by: str | None = None,
    ) -> ProjectMember:
        if role not in VALID_PROJECT_ROLES:
            raise ProjectError("Role must be 'owner', 'editor', or 'viewer'.", status=400)
        now = time.time()
        with self.db.transaction() as conn:
            if not conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
                raise ProjectError("Project not found.", status=404)
            target = None
            if user_id:
                target = conn.execute(
                    "SELECT id, email, display_name, status FROM users WHERE id = ?",
                    (user_id.strip(),),
                ).fetchone()
            elif email:
                target = conn.execute(
                    "SELECT id, email, display_name, status FROM users WHERE email = ?",
                    (email.strip().lower(),),
                ).fetchone()
            if target is None or target["status"] != "active":
                raise ProjectError("No active lab member matched that user or email.", status=404)

            target_id = target["id"]
            existing = conn.execute(
                "SELECT role FROM project_members WHERE project_id = ? AND user_id = ?",
                (project_id, target_id),
            ).fetchone()

            if existing is not None and existing["role"] == "owner" and role != "owner":
                owners = conn.execute(
                    """
                    SELECT COUNT(*) AS n
                    FROM project_members pm
                    JOIN users u ON u.id = pm.user_id
                    WHERE pm.project_id = ? AND pm.role = 'owner' AND u.status = 'active'
                    """,
                    (project_id,),
                ).fetchone()["n"]
                if int(owners) <= 1:
                    raise ProjectError("Cannot demote the last owner of a project.", status=409)

            adder = added_by if added_by and conn.execute(
                "SELECT 1 FROM users WHERE id = ?", (added_by,)
            ).fetchone() else None

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO project_members (project_id, user_id, role, added_by, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (project_id, target_id, role, adder, now),
                )
            else:
                conn.execute(
                    "UPDATE project_members SET role = ? WHERE project_id = ? AND user_id = ?",
                    (role, project_id, target_id),
                )
            self._sync_project_owner_locked(conn, project_id, now)
            row = conn.execute(
                """
                SELECT pm.project_id, pm.user_id, pm.role, pm.added_by, pm.created_at,
                       u.email, u.display_name
                FROM project_members pm
                JOIN users u ON u.id = pm.user_id
                WHERE pm.project_id = ? AND pm.user_id = ?
                """,
                (project_id, target_id),
            ).fetchone()
        return _row_to_member(row)

    def _sync_project_owner_locked(
        self, conn: sqlite3.Connection, project_id: str, now: float
    ) -> None:
        """Keep `projects.owner_id` aligned with an active owner in `project_members`."""
        proj = conn.execute("SELECT owner_id FROM projects WHERE id = ?", (project_id,)).fetchone()
        if proj is None:
            return
        current_owner = proj["owner_id"]
        if current_owner:
            still_owner = conn.execute(
                """
                SELECT 1
                FROM project_members pm
                JOIN users u ON u.id = pm.user_id
                WHERE pm.project_id = ? AND pm.user_id = ? AND pm.role = 'owner' AND u.status = 'active'
                """,
                (project_id, current_owner),
            ).fetchone()
            if still_owner is not None:
                return
        replacement = conn.execute(
            """
            SELECT pm.user_id
            FROM project_members pm
            JOIN users u ON u.id = pm.user_id
            WHERE pm.project_id = ? AND pm.role = 'owner' AND u.status = 'active'
            ORDER BY pm.created_at ASC
            LIMIT 1
            """,
            (project_id,),
        ).fetchone()
        new_owner = replacement["user_id"] if replacement is not None else None
        conn.execute(
            "UPDATE projects SET owner_id = ?, updated_at = ? WHERE id = ?",
            (new_owner, now, project_id),
        )

    def remove_member(self, project_id: str, target_user_id: str) -> None:
        now = time.time()
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT role FROM project_members WHERE project_id = ? AND user_id = ?",
                (project_id, target_user_id),
            ).fetchone()
            if existing is None:
                raise ProjectError("Member not found on this project.", status=404)
            if existing["role"] == "owner":
                owners = conn.execute(
                    """
                    SELECT COUNT(*) AS n
                    FROM project_members pm
                    JOIN users u ON u.id = pm.user_id
                    WHERE pm.project_id = ? AND pm.role = 'owner' AND u.status = 'active'
                    """,
                    (project_id,),
                ).fetchone()["n"]
                if int(owners) <= 1:
                    raise ProjectError(
                        "Cannot remove the last owner. Transfer ownership or delete the project instead.",
                        status=409,
                    )
            conn.execute(
                "DELETE FROM project_members WHERE project_id = ? AND user_id = ?",
                (project_id, target_user_id),
            )
            self._sync_project_owner_locked(conn, project_id, now)

    def filter_and_enrich_projects(
        self,
        principal: Principal,
        registry_entries: list[dict],
    ) -> list[dict]:
        """Filter registry project rows by ACL and attach lab sharing metadata."""
        self.sync_from_legacy_registry(registry_entries)

        # Fetch membership counts & owner names in bulk.
        counts: dict[str, int] = {}
        for row in self.db.query_all(
            """
            SELECT pm.project_id, COUNT(*) AS n
            FROM project_members pm
            JOIN users u ON u.id = pm.user_id
            WHERE u.status = 'active'
            GROUP BY pm.project_id
            """
        ):
            counts[row["project_id"]] = int(row["n"])

        owners: dict[str, tuple[str | None, str]] = {}
        for row in self.db.query_all(
            """
            SELECT p.id, p.owner_id, COALESCE(u.display_name, '') AS owner_name
            FROM projects p
            LEFT JOIN users u ON u.id = p.owner_id
            """
        ):
            owners[row["id"]] = (row["owner_id"], row["owner_name"])

        my_roles: dict[str, ProjectRole] = {}
        if principal.is_user:
            for row in self.db.query_all(
                "SELECT project_id, role FROM project_members WHERE user_id = ?",
                (principal.id,),
            ):
                my_roles[row["project_id"]] = row["role"]

        visible: list[dict] = []
        for entry in registry_entries:
            pid = str(entry.get("id") or "")
            if not principal.is_user:
                continue
            found = my_roles.get(pid)
            if found is None:
                continue
            role: ProjectRole = found

            member_count = counts.get(pid, 0)
            owner_id, owner_name = owners.get(pid, (None, ""))
            enriched = dict(entry)
            enriched["myRole"] = role
            enriched["ownerId"] = owner_id or ""
            enriched["ownerName"] = owner_name
            enriched["memberCount"] = member_count
            if member_count > 1:
                enriched["shared"] = True
                enriched["people"] = max(int(enriched.get("people") or 0), member_count)
            visible.append(enriched)
        return visible


def unique_managed_dir(managed_root: Path, title: str) -> Path:
    """Pick a collision-free managed directory name so multiple members can use the same title."""
    base = managed_root / title
    if not base.exists():
        return base
    for _ in range(16):
        candidate = managed_root / f"{title}-{secrets.token_hex(3)}"
        if not candidate.exists():
            return candidate
    return managed_root / f"{title}-{secrets.token_hex(6)}"
