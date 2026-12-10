"""Multi-user Web Agent management: shared/private conversations, layered LLM config, and opt-in SSH exec."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import secrets
import shutil
import time
from typing import Any

from nexttex.providers import OPENAI_DEFAULT_MODEL, PROVIDERS
from texbang.auth_service import AuthService
from texbang.db import Database
from texbang.models import Principal, ProjectRole
from texbang.ssh_service import SshConfigError, SshService, run_remote_command as ssh_run_remote_command

VALID_VISIBILITIES = ("shared", "private")
DEFAULT_SHARED_FILE = "transcript.jsonl"
MAX_TITLE_LEN = 120


class WebAgentError(Exception):
    """Domain error with an HTTP status code."""

    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class EffectiveLlmConfig:
    source: str  # "personal" | "lab" | "instance"
    provider: str
    base_url: str
    model: str
    api_key: str

    @property
    def ready(self) -> bool:
        if self.provider == "none":
            return True
        if self.provider == "openai":
            return bool(self.api_key or self.base_url)
        return True

    def public_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "provider": self.provider,
            "baseUrl": self.base_url,
            "model": self.model,
            "hasApiKey": bool(self.api_key),
            "keyTail": self.api_key[-4:] if len(self.api_key) >= 4 else "",
            "ready": self.ready,
        }


@dataclass(frozen=True)
class ConversationRecord:
    id: str
    project_id: str
    created_by: str | None
    created_by_name: str
    title: str
    visibility: str
    provider: str
    model: str
    state_file: str
    created_at: float
    updated_at: float

    @property
    def is_default(self) -> bool:
        return self.state_file == DEFAULT_SHARED_FILE

    def to_dict(self, principal: Principal | None = None) -> dict[str, Any]:
        can_manage = False
        if principal is not None:
            if principal.is_admin:
                can_manage = True
            elif principal.is_user and self.created_by == principal.id:
                can_manage = True
        return {
            "id": self.id,
            "projectId": self.project_id,
            "createdBy": self.created_by,
            "createdByName": self.created_by_name,
            "title": self.title or ("Shared conversation" if self.is_default else "Untitled conversation"),
            "visibility": self.visibility,
            "provider": self.provider,
            "model": self.model,
            "isDefault": self.is_default,
            "canManage": can_manage,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
        }


def _row_to_conversation(row) -> ConversationRecord:
    keys = row.keys()
    creator_name = row["creator_name"] if "creator_name" in keys and row["creator_name"] else ""
    return ConversationRecord(
        id=row["id"],
        project_id=row["project_id"],
        created_by=row["created_by"],
        created_by_name=str(creator_name),
        title=row["title"],
        visibility=row["visibility"],
        provider=row["provider"],
        model=row["model"],
        state_file=row["state_file"],
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
    )


def _clean_title(raw: str) -> str:
    text = " ".join((raw or "").strip().split())
    return text[:MAX_TITLE_LEN]


def _validate_base_url(raw: str) -> str:
    base = (raw or "").strip()
    if base and not base.lower().startswith(("http://", "https://")):
        raise WebAgentError("Base URL must start with http:// or https://.", status=400)
    return base


class WebAgentManager:
    """Coordinates multi-user conversations, layered LLM credentials, and opt-in SSH execution."""

    def __init__(self, db: Database, auth: AuthService, ssh: SshService) -> None:
        self.db = db
        self.auth = auth
        self.ssh = ssh

    # --- Layered LLM provider configuration -------------------------------

    def resolve_llm_config(
        self,
        principal: Principal | None,
        instance_settings: Any = None,
    ) -> EffectiveLlmConfig:
        """Resolve effective LLM configuration: personal override -> lab gateway -> instance settings."""
        if principal is not None and principal.is_user:
            personal = self.auth.get_user_llm_config(principal.id)
            p_key = str(personal.get("apiKey") or "").strip()
            p_base = str(personal.get("baseUrl") or "").strip()
            p_model = str(personal.get("model") or "").strip()
            if p_key or p_base:
                return EffectiveLlmConfig(
                    source="personal",
                    provider="openai",
                    base_url=p_base,
                    model=p_model or OPENAI_DEFAULT_MODEL,
                    api_key=p_key,
                )

        lab = self.auth.get_lab_setting("llm_gateway")
        if lab:
            l_provider = str(lab.get("provider") or "").strip()
            l_key = str(lab.get("apiKey") or "").strip()
            l_base = str(lab.get("baseUrl") or "").strip()
            l_model = str(lab.get("model") or "").strip()
            if l_provider in PROVIDERS:
                if l_provider == "openai" and (l_key or l_base):
                    return EffectiveLlmConfig(
                        source="lab",
                        provider="openai",
                        base_url=l_base,
                        model=l_model or OPENAI_DEFAULT_MODEL,
                        api_key=l_key,
                    )
                if l_provider in ("claude", "none"):
                    return EffectiveLlmConfig(
                        source="lab",
                        provider=l_provider,
                        base_url="",
                        model=l_model,
                        api_key="",
                    )
            elif l_key or l_base:
                return EffectiveLlmConfig(
                    source="lab",
                    provider="openai",
                    base_url=l_base,
                    model=l_model or OPENAI_DEFAULT_MODEL,
                    api_key=l_key,
                )

        inst_provider = str(getattr(instance_settings, "provider", "claude") or "claude")
        if inst_provider not in PROVIDERS:
            inst_provider = "claude"
        inst_key = str(getattr(instance_settings, "openai_key", "") or "")
        inst_base = str(getattr(instance_settings, "openai_base_url", "") or "")
        inst_model = str(getattr(instance_settings, "model", "") or "")
        if inst_provider == "openai" and not inst_model:
            inst_model = OPENAI_DEFAULT_MODEL
        return EffectiveLlmConfig(
            source="instance",
            provider=inst_provider,
            base_url=inst_base,
            model=inst_model,
            api_key=inst_key,
        )

    def user_llm_summary(self, principal: Principal, instance_settings: Any = None) -> dict[str, Any]:
        personal = self.auth.get_user_llm_config(principal.id) if principal.is_user else {}
        p_key = str(personal.get("apiKey") or "").strip()
        p_base = str(personal.get("baseUrl") or "").strip()
        p_model = str(personal.get("model") or "").strip()
        has_override = bool(p_key or p_base)
        effective = self.resolve_llm_config(principal, instance_settings)
        return {
            "hasPersonalOverride": has_override,
            "personal": {
                "provider": "openai" if has_override else "",
                "baseUrl": p_base,
                "model": p_model,
                "hasApiKey": bool(p_key),
                "keyTail": p_key[-4:] if len(p_key) >= 4 else "",
            },
            "effective": effective.public_dict(),
        }

    def update_user_llm_config(
        self,
        principal: Principal,
        *,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        clear_api_key: bool = False,
        instance_settings: Any = None,
    ) -> dict[str, Any]:
        if not principal.is_user:
            raise WebAgentError("Personal LLM overrides are only available for lab user accounts.", status=400)
        current = self.auth.get_user_llm_config(principal.id)
        next_base = _validate_base_url(base_url) if base_url is not None else str(current.get("baseUrl") or "")
        next_model = (model or "").strip()[:120] if model is not None else str(current.get("model") or "")
        if clear_api_key:
            next_key = ""
        elif api_key is not None and api_key.strip():
            next_key = api_key.strip()
        else:
            next_key = str(current.get("apiKey") or "")

        if next_base and not next_key and not next_model:
            raise WebAgentError("A custom base URL without an API key requires a model name.", status=400)

        if not next_base and not next_key:
            self.auth.set_user_llm_config(principal.id, {})
        else:
            self.auth.set_user_llm_config(
                principal.id,
                {
                    "provider": "openai",
                    "baseUrl": next_base,
                    "model": next_model or OPENAI_DEFAULT_MODEL,
                    "apiKey": next_key,
                },
            )
        return self.user_llm_summary(principal, instance_settings)

    def clear_user_llm_config(self, principal: Principal, instance_settings: Any = None) -> dict[str, Any]:
        if not principal.is_user:
            raise WebAgentError("Personal LLM overrides are only available for lab user accounts.", status=400)
        self.auth.set_user_llm_config(principal.id, {})
        return self.user_llm_summary(principal, instance_settings)

    # --- Multi-conversation storage & visibility --------------------------

    def ensure_default_shared(self, project_id: str, creator_id: str | None = None) -> ConversationRecord:
        """Ensure the project has a primary shared conversation backed by `transcript.jsonl`."""
        row = self.db.query_one(
            """
            SELECT c.*, u.display_name AS creator_name
            FROM agent_conversations c
            LEFT JOIN users u ON u.id = c.created_by
            WHERE c.project_id = ? AND c.state_file = ?
            """,
            (project_id, DEFAULT_SHARED_FILE),
        )
        if row is not None:
            return _row_to_conversation(row)

        now = time.time()
        conv_id = f"conv_shared_{project_id[:12]}"
        with self.db.transaction() as conn:
            existing = conn.execute(
                """
                SELECT c.*, u.display_name AS creator_name
                FROM agent_conversations c
                LEFT JOIN users u ON u.id = c.created_by
                WHERE c.project_id = ? AND c.state_file = ?
                """,
                (project_id, DEFAULT_SHARED_FILE),
            ).fetchone()
            if existing is not None:
                return _row_to_conversation(existing)
            # Guard against project row not yet synced in SQLite (legacy/in-memory project).
            proj_exists = conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone()
            if proj_exists is None:
                return ConversationRecord(
                    id=conv_id,
                    project_id=project_id,
                    created_by=None,
                    created_by_name="",
                    title="Shared conversation",
                    visibility="shared",
                    provider="",
                    model="",
                    state_file=DEFAULT_SHARED_FILE,
                    created_at=now,
                    updated_at=now,
                )
            # Ensure unique ID even if two projects share a 12-char prefix.
            if conn.execute("SELECT 1 FROM agent_conversations WHERE id = ?", (conv_id,)).fetchone():
                conv_id = f"conv_{secrets.token_hex(8)}"
            safe_creator = None
            if creator_id:
                if conn.execute("SELECT 1 FROM users WHERE id = ?", (creator_id,)).fetchone():
                    safe_creator = creator_id
            conn.execute(
                """
                INSERT INTO agent_conversations
                    (id, project_id, created_by, title, visibility, provider, model, state_file, created_at, updated_at)
                VALUES (?, ?, ?, 'Shared conversation', 'shared', '', '', ?, ?, ?)
                """,
                (conv_id, project_id, safe_creator, DEFAULT_SHARED_FILE, now, now),
            )
            row = conn.execute(
                """
                SELECT c.*, u.display_name AS creator_name
                FROM agent_conversations c
                LEFT JOIN users u ON u.id = c.created_by
                WHERE c.id = ?
                """,
                (conv_id,),
            ).fetchone()
        return _row_to_conversation(row)

    def _can_view(self, conv: ConversationRecord, principal: Principal) -> bool:
        if conv.visibility == "shared":
            return True
        return principal.is_user and conv.created_by == principal.id

    def _can_manage(
        self,
        conv: ConversationRecord,
        principal: Principal,
        project_role: ProjectRole | None = None,
    ) -> bool:
        if conv.visibility == "private":
            return principal.is_user and conv.created_by == principal.id
        if principal.is_admin or project_role == "owner":
            return True
        return principal.is_user and conv.created_by == principal.id

    def list_conversations(self, project_id: str, principal: Principal) -> list[ConversationRecord]:
        default_conv = self.ensure_default_shared(
            project_id,
            creator_id=principal.id if principal.is_user else None,
        )
        rows = self.db.query_all(
            """
            SELECT c.*, u.display_name AS creator_name
            FROM agent_conversations c
            LEFT JOIN users u ON u.id = c.created_by
            WHERE c.project_id = ?
            ORDER BY (CASE WHEN c.state_file = ? THEN 0 ELSE 1 END) ASC, c.updated_at DESC
            """,
            (project_id, DEFAULT_SHARED_FILE),
        )
        if not rows:
            return [default_conv]
        records = [_row_to_conversation(r) for r in rows]
        return [c for c in records if self._can_view(c, principal)]

    def get_conversation(
        self,
        project_id: str,
        conv_id: str,
        principal: Principal,
    ) -> ConversationRecord:
        row = self.db.query_one(
            """
            SELECT c.*, u.display_name AS creator_name
            FROM agent_conversations c
            LEFT JOIN users u ON u.id = c.created_by
            WHERE c.project_id = ? AND c.id = ?
            """,
            (project_id, conv_id),
        )
        if row is None:
            raise WebAgentError("Conversation not found.", status=404)
        conv = _row_to_conversation(row)
        if not self._can_view(conv, principal):
            raise WebAgentError("Conversation not found.", status=404)
        return conv

    def create_conversation(
        self,
        project_id: str,
        principal: Principal,
        project_state_dir: Path,
        *,
        title: str = "",
        visibility: str = "shared",
        provider: str = "",
        model: str = "",
    ) -> ConversationRecord:
        if visibility not in VALID_VISIBILITIES:
            raise WebAgentError("Visibility must be 'shared' or 'private'.", status=400)
        if visibility == "private" and not principal.is_user:
            raise WebAgentError("Private conversations require a user account.", status=403)
        self.ensure_default_shared(project_id, creator_id=principal.id if principal.is_user else None)
        conv_id = f"conv_{secrets.token_hex(8)}"
        state_file = f"conversations/{conv_id}/transcript.jsonl"
        clean = _clean_title(title) or ("Private thread" if visibility == "private" else "New thread")
        now = time.time()
        creator_id = principal.id if principal.is_user else None

        target_dir = (project_state_dir / "conversations" / conv_id).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)

        with self.db.transaction() as conn:
            proj = conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone()
            if proj is None:
                raise WebAgentError("Project is not registered in the lab database.", status=404)
            conn.execute(
                """
                INSERT INTO agent_conversations
                    (id, project_id, created_by, title, visibility, provider, model, state_file, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (conv_id, project_id, creator_id, clean, visibility, provider[:40], model[:120], state_file, now, now),
            )
            row = conn.execute(
                """
                SELECT c.*, u.display_name AS creator_name
                FROM agent_conversations c
                LEFT JOIN users u ON u.id = c.created_by
                WHERE c.id = ?
                """,
                (conv_id,),
            ).fetchone()
        return _row_to_conversation(row)

    def update_conversation(
        self,
        project_id: str,
        conv_id: str,
        principal: Principal,
        *,
        project_role: ProjectRole | None = None,
        title: str | None = None,
        visibility: str | None = None,
    ) -> ConversationRecord:
        conv = self.get_conversation(project_id, conv_id, principal)
        if not self._can_manage(conv, principal, project_role):
            raise WebAgentError("You do not have permission to edit this conversation.", status=403)
        next_title = _clean_title(title) if title is not None else conv.title
        next_vis = conv.visibility
        if visibility is not None:
            if visibility not in VALID_VISIBILITIES:
                raise WebAgentError("Visibility must be 'shared' or 'private'.", status=400)
            if conv.is_default and visibility != "shared":
                raise WebAgentError("The primary shared conversation cannot be made private.", status=400)
            if visibility == "private" and principal.is_user and conv.created_by != principal.id:
                raise WebAgentError("Only the creator can make a conversation private.", status=403)
            next_vis = visibility

        now = time.time()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE agent_conversations SET title = ?, visibility = ?, updated_at = ? WHERE id = ?",
                (next_title or conv.title, next_vis, now, conv.id),
            )
            row = conn.execute(
                """
                SELECT c.*, u.display_name AS creator_name
                FROM agent_conversations c
                LEFT JOIN users u ON u.id = c.created_by
                WHERE c.id = ?
                """,
                (conv.id,),
            ).fetchone()
        return _row_to_conversation(row)

    def delete_conversation(
        self,
        project_id: str,
        conv_id: str,
        principal: Principal,
        project_state_dir: Path,
        *,
        project_role: ProjectRole | None = None,
    ) -> None:
        conv = self.get_conversation(project_id, conv_id, principal)
        if conv.is_default:
            raise WebAgentError("The primary shared conversation cannot be deleted; reset it instead.", status=409)
        if not self._can_manage(conv, principal, project_role):
            raise WebAgentError("You do not have permission to delete this conversation.", status=403)

        with self.db.transaction() as conn:
            conn.execute("DELETE FROM agent_conversations WHERE id = ?", (conv.id,))

        conv_dir = self.transcript_path(project_state_dir, conv).parent
        base_convs = (project_state_dir / "conversations").resolve()
        try:
            if conv_dir.resolve().is_relative_to(base_convs) and conv_dir.exists():
                shutil.rmtree(conv_dir, ignore_errors=True)
        except OSError:
            pass

    def touch_conversation(self, conv_id: str) -> None:
        if not conv_id:
            return
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE agent_conversations SET updated_at = ? WHERE id = ?",
                (time.time(), conv_id),
            )

    def get_active_conversation(self, project_id: str, principal: Principal) -> ConversationRecord:
        default_conv = self.ensure_default_shared(
            project_id,
            creator_id=principal.id if principal.is_user else None,
        )
        saved_id = ""
        if principal.is_user:
            saved = self.auth.get_preference(principal.id, f"project:{project_id}", "active_conv")
            if isinstance(saved, str):
                saved_id = saved
        if saved_id:
            try:
                return self.get_conversation(project_id, saved_id, principal)
            except WebAgentError:
                pass
        return default_conv

    def set_active_conversation(
        self,
        project_id: str,
        conv_id: str,
        principal: Principal,
    ) -> ConversationRecord:
        conv = self.get_conversation(project_id, conv_id, principal)
        if principal.is_user:
            self.auth.set_preference(principal.id, f"project:{project_id}", "active_conv", conv.id)
        return conv

    # --- Filesystem paths for conversation transcript & memory ------------

    @staticmethod
    def transcript_path(project_state_dir: Path, conv: ConversationRecord) -> Path:
        root = project_state_dir.resolve()
        target = (root / conv.state_file).resolve()
        if not target.is_relative_to(root):
            raise WebAgentError("Invalid conversation storage path.", status=400)
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    @classmethod
    def meta_path(cls, project_state_dir: Path, conv: ConversationRecord) -> Path:
        return cls.transcript_path(project_state_dir, conv).with_suffix(".meta.json")

    @classmethod
    def load_meta(cls, project_state_dir: Path, conv: ConversationRecord) -> dict[str, Any]:
        path = cls.meta_path(project_state_dir, conv)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            return {}

    @classmethod
    def save_meta(cls, project_state_dir: Path, conv: ConversationRecord, meta: dict[str, Any]) -> None:
        path = cls.meta_path(project_state_dir, conv)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".meta.json.tmp")
        try:
            tmp.write_text(json.dumps(meta, default=str), encoding="utf-8")
            tmp.replace(path)
        except (OSError, TypeError, ValueError):
            tmp.unlink(missing_ok=True)

    def save_conversation_meta(
        self,
        project_id: str,
        conv_id: str,
        project_state_dir: Path,
        meta: dict[str, Any],
    ) -> bool:
        """Persist provider sidecar metadata for `conv_id` without leaking SQL details to callers."""
        row = self.db.query_one(
            """
            SELECT c.*, '' AS creator_name
            FROM agent_conversations c
            WHERE c.project_id = ? AND c.id = ?
            """,
            (project_id, conv_id),
        )
        if row is None:
            return False
        self.save_meta(project_state_dir, _row_to_conversation(row), meta)
        return True

    # --- Opt-in remote SSH execution for bound SSH projects ---------------

    def remote_exec_status(self, project_id: str) -> dict[str, Any]:
        binding = self.ssh.get_project_binding(project_id)
        if binding is None:
            return {"bound": False, "allowed": False, "hostAlias": "", "remotePath": ""}
        has_host = bool(binding.get("hostId") and binding.get("hostname"))
        allowed = bool(binding.get("allowRemoteExec") and has_host)
        return {
            "bound": has_host,
            "allowed": allowed,
            "hostAlias": str(binding.get("alias") or ""),
            "remotePath": str(binding.get("remotePath") or ""),
        }

    def run_remote_ssh_command(self, project_id: str, command: str, *, timeout: int = 60) -> dict[str, Any]:
        """Run a command on the project's bound SSH host if owner opted into `allow_remote_exec`."""
        clean_cmd = (command or "").strip()
        if not clean_cmd:
            raise WebAgentError("Command is required.", status=400)
        try:
            resolved = self.ssh.resolve_project_target(project_id)
        except SshConfigError as exc:
            raise WebAgentError(str(exc), status=exc.status) from exc
        if resolved is None:
            raise WebAgentError("This project is not bound to an SSH host.", status=403)
        target, remote_path, allow_remote = resolved
        if not allow_remote:
            raise WebAgentError(
                "Remote SSH execution is disabled for this project. "
                "The project owner must enable allowRemoteExec in SSH binding settings.",
                status=403,
            )
        result = ssh_run_remote_command(
            target,
            remote_path,
            clean_cmd,
            timeout=max(5, min(int(timeout), 300)),
        )
        return {
            "ok": bool(result.get("ok")),
            "exitCode": int(result.get("code", -1)),
            "stdout": str(result.get("stdout") or ""),
            "stderr": str(result.get("stderr") or ""),
            "hostAlias": target.alias,
            "remotePath": remote_path,
        }
