"""Multi-user Web Agent management: shared/private conversations, layered LLM config, and opt-in SSH exec."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import time
from typing import Any

from nexttex.harness.registry import CLI_HARNESSES, HARNESS_SPECS
from nexttex.providers import OPENAI_DEFAULT_MODEL, PROVIDERS
from texbang.auth_service import AuthService
from texbang.db import Database
from texbang.models import Principal, ProjectRole
from texbang.paths import texbang_state_dir
from texbang.ssh_service import SshConfigError, SshService, run_remote_command as ssh_run_remote_command

VALID_VISIBILITIES = ("shared", "private")
DEFAULT_SHARED_FILE = "transcript.jsonl"
MAX_TITLE_LEN = 120
_SAFE_USER_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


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
    auth_mode: str = ""  # "account" | "api_key" | ""

    @property
    def ready(self) -> bool:
        if self.provider == "none":
            return True
        if self.provider in ("openai", "dsh"):
            return bool(self.api_key or self.base_url)
        if self.provider in ("codex", "claude") and self.auth_mode == "api_key":
            return bool(self.api_key or self.base_url)
        return True

    def public_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "provider": self.provider,
            "authMode": self.auth_mode,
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


def _normalize_personal_store(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize both legacy flat `{apiKey, baseUrl, model}` and multi-harness user stores."""
    if not isinstance(raw, dict) or not raw:
        return {"selectedProvider": "", "providers": {}}

    selected = str(raw.get("selectedProvider") or "").strip()
    if selected and selected not in PROVIDERS:
        selected = ""

    providers_raw = raw.get("providers")
    providers: dict[str, dict[str, str]] = {}
    if isinstance(providers_raw, dict):
        for pid, entry in providers_raw.items():
            if pid not in PROVIDERS or not isinstance(entry, dict):
                continue
            providers[pid] = {
                "authMode": str(entry.get("authMode") or "").strip(),
                "apiKey": str(entry.get("apiKey") or "").strip(),
                "baseUrl": str(entry.get("baseUrl") or "").strip(),
                "model": str(entry.get("model") or "").strip(),
            }

    # Backward compatibility with legacy flat OpenAI override shape.
    legacy_key = str(raw.get("apiKey") or "").strip()
    legacy_base = str(raw.get("baseUrl") or "").strip()
    legacy_model = str(raw.get("model") or "").strip()
    if (legacy_key or legacy_base) and "openai" not in providers:
        providers["openai"] = {
            "authMode": "api_key",
            "apiKey": legacy_key,
            "baseUrl": legacy_base,
            "model": legacy_model,
        }
        if not selected:
            selected = "openai"

    return {"selectedProvider": selected, "providers": providers}


def _instance_provider_entry(instance_settings: Any, provider: str) -> dict[str, str]:
    if provider == "openai":
        return {
            "authMode": "api_key",
            "apiKey": str(getattr(instance_settings, "openai_key", "") or "").strip(),
            "baseUrl": str(getattr(instance_settings, "openai_base_url", "") or "").strip(),
            "model": str(getattr(instance_settings, "model", "") or "").strip(),
        }
    configs = getattr(instance_settings, "harness_configs", None)
    if isinstance(configs, dict):
        entry = configs.get(provider)
        if isinstance(entry, dict):
            return {
                "authMode": str(entry.get("authMode") or "").strip(),
                "apiKey": str(entry.get("apiKey") or "").strip(),
                "baseUrl": str(entry.get("baseUrl") or "").strip(),
                "model": str(entry.get("model") or "").strip(),
            }
    return {"authMode": "", "apiKey": "", "baseUrl": "", "model": ""}


def _resolve_auth_mode(provider: str, requested_mode: str, api_key: str, base_url: str) -> str:
    if provider == "none":
        return ""
    if provider in ("openai", "dsh"):
        return "api_key"
    if provider == "agy":
        return "account"
    clean = (requested_mode or "").strip().lower()
    if clean in ("account", "api_key"):
        return clean
    if api_key or base_url:
        return "api_key"
    return "account"


class WebAgentManager:
    """Coordinates multi-user conversations, isolated per-user harness auth, and opt-in SSH execution."""

    def __init__(
        self,
        db: Database,
        auth: AuthService,
        ssh: SshService,
        state_dir: Path | None = None,
    ) -> None:
        self.db = db
        self.auth = auth
        self.ssh = ssh
        self._state_dir = Path(state_dir) if state_dir is not None else None

    def _harness_auth_root(self) -> Path:
        base = (self._state_dir if self._state_dir is not None else texbang_state_dir()) / "harness-auth"
        return base.resolve()

    def user_auth_home(
        self,
        principal: Principal | None,
        *,
        create: bool = False,
    ) -> Path | None:
        """Return the isolated per-user CLI auth home directory, or None in single-user mode."""
        if principal is None or not principal.is_user:
            return None
        uid = str(principal.id or "").strip()
        if not uid or uid in (".", "..") or not _SAFE_USER_ID_RE.match(uid):
            raise WebAgentError("Invalid user identifier for harness credentials.", status=400)
        root = self._harness_auth_root()
        target = (root / uid).resolve()
        if not target.is_relative_to(root):
            raise WebAgentError("Invalid user credential path.", status=400)
        if create:
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(root, 0o700)
            except OSError:
                pass
            target.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(target, 0o700)
            except OSError:
                pass
        return target

    def cleanup_user_auth_home(self, user_id: str) -> None:
        uid = str(user_id or "").strip()
        if not uid or uid in (".", "..") or not _SAFE_USER_ID_RE.match(uid):
            return
        root = self._harness_auth_root()
        target = (root / uid).resolve()
        if target.is_relative_to(root) and target != root and target.exists():
            shutil.rmtree(target, ignore_errors=True)

    # --- Layered LLM provider configuration -------------------------------

    def resolve_llm_config(
        self,
        principal: Principal | None,
        instance_settings: Any = None,
    ) -> EffectiveLlmConfig:
        """Resolve effective agent & credential config: personal -> lab gateway -> instance."""
        personal_store = (
            _normalize_personal_store(self.auth.get_user_llm_config(principal.id))
            if principal is not None and principal.is_user
            else {"selectedProvider": "", "providers": {}}
        )
        p_selected = str(personal_store["selectedProvider"] or "")
        p_providers: dict[str, dict[str, str]] = personal_store["providers"]

        lab = self.auth.get_lab_setting("llm_gateway") or {}
        l_provider = str(lab.get("provider") or "").strip()
        l_key = str(lab.get("apiKey") or "").strip()
        l_base = str(lab.get("baseUrl") or "").strip()
        l_model = str(lab.get("model") or "").strip()
        if not l_provider and (l_key or l_base):
            l_provider = "openai"

        inst_provider = str(getattr(instance_settings, "provider", "claude") or "claude")
        if inst_provider not in PROVIDERS:
            inst_provider = "claude"

        # 1. Decide effective provider and source.
        if p_selected in PROVIDERS:
            provider = p_selected
            source = "personal"
        elif l_provider in PROVIDERS and (
            l_provider != "openai" or bool(l_key or l_base)
        ):
            provider = l_provider
            source = "lab"
        else:
            provider = inst_provider
            source = "instance"

        if provider == "none":
            return EffectiveLlmConfig(
                source=source,
                provider="none",
                base_url="",
                model="",
                api_key="",
                auth_mode="",
            )

        # 2. Resolve per-provider credentials.
        # In multi-user mode (`principal.is_user`), CLI harnesses (`codex`, `agy`, `claude`, `dsh`)
        # are strictly per-user isolated and NEVER inherit host/instance credentials so every user
        # pays strictly through their own account or own API key.
        is_multiuser = bool(principal is not None and principal.is_user)
        p_entry = p_providers.get(provider) or {}
        inst_entry = {} if is_multiuser else _instance_provider_entry(instance_settings, provider)

        if provider == "agy":
            model = p_entry.get("model") or inst_entry.get("model") or ""
            return EffectiveLlmConfig(
                source=source,
                provider="agy",
                base_url="",
                model=model,
                api_key="",
                auth_mode="account",
            )

        if provider == "openai":
            inst_openai = _instance_provider_entry(instance_settings, "openai")
            if p_entry.get("apiKey") or p_entry.get("baseUrl"):
                return EffectiveLlmConfig(
                    source="personal",
                    provider="openai",
                    base_url=p_entry.get("baseUrl", ""),
                    model=p_entry.get("model") or OPENAI_DEFAULT_MODEL,
                    api_key=p_entry.get("apiKey", ""),
                    auth_mode="api_key",
                )
            if l_provider == "openai" and (l_key or l_base):
                return EffectiveLlmConfig(
                    source="lab" if source != "personal" else "personal",
                    provider="openai",
                    base_url=l_base,
                    model=p_entry.get("model") or l_model or OPENAI_DEFAULT_MODEL,
                    api_key=l_key,
                    auth_mode="api_key",
                )
            return EffectiveLlmConfig(
                source=source,
                provider="openai",
                base_url=inst_openai.get("baseUrl", ""),
                model=p_entry.get("model") or inst_openai.get("model") or OPENAI_DEFAULT_MODEL,
                api_key=inst_openai.get("apiKey", ""),
                auth_mode="api_key",
            )

        if provider == "dsh":
            if p_entry.get("apiKey") or p_entry.get("baseUrl"):
                return EffectiveLlmConfig(
                    source="personal",
                    provider="dsh",
                    base_url=p_entry.get("baseUrl", ""),
                    model=p_entry.get("model") or HARNESS_SPECS["dsh"].default_model,
                    api_key=p_entry.get("apiKey", ""),
                    auth_mode="api_key",
                )
            return EffectiveLlmConfig(
                source=source,
                provider="dsh",
                base_url=inst_entry.get("baseUrl", ""),
                model=p_entry.get("model") or inst_entry.get("model") or HARNESS_SPECS["dsh"].default_model,
                api_key=inst_entry.get("apiKey", ""),
                auth_mode="api_key",
            )

        # Dual-mode harnesses: `codex` and `claude` (per-user isolated account OR personal API key).
        p_mode = p_entry.get("authMode", "")
        p_key = p_entry.get("apiKey", "")
        p_base = p_entry.get("baseUrl", "")
        p_model = p_entry.get("model", "")
        if p_mode == "api_key" or (p_mode != "account" and (p_key or p_base)):
            return EffectiveLlmConfig(
                source="personal",
                provider=provider,
                base_url=p_base,
                model=p_model,
                api_key=p_key,
                auth_mode="api_key",
            )
        if p_mode == "account" or is_multiuser:
            return EffectiveLlmConfig(
                source=source,
                provider=provider,
                base_url="",
                model=p_model or inst_entry.get("model", ""),
                api_key="",
                auth_mode="account",
            )

        inst_mode = _resolve_auth_mode(
            provider,
            inst_entry.get("authMode", ""),
            inst_entry.get("apiKey", ""),
            inst_entry.get("baseUrl", ""),
        )
        if inst_mode == "api_key":
            return EffectiveLlmConfig(
                source=source,
                provider=provider,
                base_url=inst_entry.get("baseUrl", ""),
                model=p_model or inst_entry.get("model", ""),
                api_key=inst_entry.get("apiKey", ""),
                auth_mode="api_key",
            )
        inst_default_model = str(getattr(instance_settings, "model", "") or "") if provider == inst_provider else ""
        return EffectiveLlmConfig(
            source=source,
            provider=provider,
            base_url="",
            model=p_model or inst_entry.get("model", "") or inst_default_model,
            api_key="",
            auth_mode="account",
        )

    def user_harness_configs(self, principal: Principal | None) -> dict[str, dict[str, Any]]:
        """Public per-provider personal config metadata (never raw API keys)."""
        if principal is None or not principal.is_user:
            return {}
        store = _normalize_personal_store(self.auth.get_user_llm_config(principal.id))
        out: dict[str, dict[str, Any]] = {}
        for pid, entry in store["providers"].items():
            key = entry.get("apiKey", "")
            base = entry.get("baseUrl", "")
            model = entry.get("model", "")
            mode = _resolve_auth_mode(pid, entry.get("authMode", ""), key, base)
            out[pid] = {
                "authMode": mode,
                "hasApiKey": bool(key),
                "keyTail": key[-4:] if len(key) >= 4 else "",
                "baseUrl": base,
                "model": model,
            }
        return out

    def user_selected_provider(self, principal: Principal | None) -> str:
        if principal is None or not principal.is_user:
            return ""
        store = _normalize_personal_store(self.auth.get_user_llm_config(principal.id))
        return str(store["selectedProvider"] or "")

    def update_user_harness_selection(
        self,
        principal: Principal,
        *,
        provider: str,
        auth_mode: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        clear_api_key: bool = False,
        reset_to_default: bool = False,
        instance_settings: Any = None,
    ) -> EffectiveLlmConfig:
        if not principal.is_user:
            raise WebAgentError("Personal harness selection requires a user account.", status=400)
        if reset_to_default:
            store = _normalize_personal_store(self.auth.get_user_llm_config(principal.id))
            store["selectedProvider"] = ""
            self.auth.set_user_llm_config(principal.id, store)
            return self.resolve_llm_config(principal, instance_settings)

        if provider not in PROVIDERS:
            raise WebAgentError(f"Unknown provider: {provider}", status=400)

        store = _normalize_personal_store(self.auth.get_user_llm_config(principal.id))
        store["selectedProvider"] = provider

        if provider != "none":
            providers_map: dict[str, dict[str, str]] = store["providers"]
            prev = dict(providers_map.get(provider) or {})

            if provider == "agy":
                if (api_key and api_key.strip()) or (base_url and base_url.strip()):
                    raise WebAgentError("Agy uses account sign-in only and does not accept an API key.", status=400)
                next_model = (model or "").strip()[:120] if model is not None else prev.get("model", "")
                providers_map[provider] = {
                    "authMode": "account",
                    "apiKey": "",
                    "baseUrl": "",
                    "model": next_model,
                }
            else:
                next_base = _validate_base_url(base_url) if base_url is not None else prev.get("baseUrl", "")
                next_model = (model or "").strip()[:120] if model is not None else prev.get("model", "")
                if clear_api_key:
                    next_key = ""
                elif api_key is not None and api_key.strip():
                    next_key = api_key.strip()
                else:
                    next_key = prev.get("apiKey", "")

                if provider in ("openai", "dsh"):
                    next_mode = "api_key"
                else:
                    # `codex` / `claude`: explicit auth_mode wins; otherwise supplying key/baseUrl switches to api_key.
                    if auth_mode in ("account", "api_key"):
                        next_mode = auth_mode
                    elif (api_key and api_key.strip()) or (base_url and base_url.strip()):
                        next_mode = "api_key"
                    else:
                        next_mode = _resolve_auth_mode(provider, prev.get("authMode", ""), next_key, next_base)

                if next_mode == "api_key" and provider == "openai" and next_base and not next_key and not next_model:
                    raise WebAgentError("A custom base URL without an API key requires a model name.", status=400)

                providers_map[provider] = {
                    "authMode": next_mode,
                    "apiKey": next_key,
                    "baseUrl": next_base,
                    "model": next_model,
                }

        self.auth.set_user_llm_config(principal.id, store)
        return self.resolve_llm_config(principal, instance_settings)

    def user_llm_summary(self, principal: Principal, instance_settings: Any = None) -> dict[str, Any]:
        store = (
            _normalize_personal_store(self.auth.get_user_llm_config(principal.id))
            if principal.is_user
            else {"selectedProvider": "", "providers": {}}
        )
        openai_entry = store["providers"].get("openai") or {}
        p_key = openai_entry.get("apiKey", "")
        p_base = openai_entry.get("baseUrl", "")
        p_model = openai_entry.get("model", "")
        has_override = bool(p_key or p_base or store["selectedProvider"])
        effective = self.resolve_llm_config(principal, instance_settings)
        return {
            "hasPersonalOverride": has_override,
            "selectedProvider": store["selectedProvider"],
            "personal": {
                "provider": store["selectedProvider"] or ("openai" if (p_key or p_base) else ""),
                "baseUrl": p_base,
                "model": p_model,
                "hasApiKey": bool(p_key),
                "keyTail": p_key[-4:] if len(p_key) >= 4 else "",
            },
            "providers": self.user_harness_configs(principal),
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
        store = _normalize_personal_store(self.auth.get_user_llm_config(principal.id))
        current = store["providers"].get("openai") or {}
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
            store["providers"].pop("openai", None)
            if store["selectedProvider"] == "openai":
                store["selectedProvider"] = ""
            self.auth.set_user_llm_config(principal.id, store if store["providers"] or store["selectedProvider"] else {})
        else:
            store["selectedProvider"] = "openai"
            store["providers"]["openai"] = {
                "authMode": "api_key",
                "baseUrl": next_base,
                "model": next_model or OPENAI_DEFAULT_MODEL,
                "apiKey": next_key,
            }
            self.auth.set_user_llm_config(principal.id, store)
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
