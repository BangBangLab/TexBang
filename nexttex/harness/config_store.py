"""Persistent per-user, per-harness CLI configuration and auto-approval seeding.

Every CLI harness (`codex`, `agy`, `claude`, `dsh`) writes its own settings and
model choices inside its home/config directory (`config.toml`, `settings.json`,
`.claude.json`, `cordis.patch.yml`). By binding ONLY that single harness's
persistent directory into the bubblewrap sandbox (`/opt/texbang-home/...`), user
changes made inside the interactive terminal (such as `/model`, reasoning
effort, or preferences) persist cleanly across restarts while remaining strictly
isolated per user and per harness.

All four harnesses are also pre-seeded for non-blocking auto-approval / trust
inside TexBang's already hardened bubblewrap project sandbox.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any

from nexttex.atomic import write_atomically
from nexttex.harness.registry import (
    CLI_HARNESSES,
    agy_token_path,
    claude_config_dir,
    codex_home_dir,
    harness_spec,
)
from nexttex.harness.toml_yaml import (
    read_yaml_plugin_field,
    render_toml as _render_toml,
    split_toml_sections as _split_toml_sections,
    toml_has_key as _toml_has_key,
    toml_quote as _toml_quote,
    toml_remove_key as _toml_remove_key,
    toml_set_key as _toml_set_key,
    upsert_dsh_patch_yaml,
)
from nexttex.safepath import (
    ensure_private_dir_nofollow,
    read_text_nofollow,
    safe_subpath,
)


def _ensure_private_dir(path: Path, *parts: str) -> Path:
    return ensure_private_dir_nofollow(path, *parts, mode=0o700)


def persistent_harness_dir(
    harness_id: str,
    *,
    auth_home: Path | None,
    auth_mode: str,
    fallback_root: Path | None = None,
) -> Path | None:
    """Resolve the persistent config directory for `(user, harness, auth_mode)`.

    Separates `account` vs `api_key` directories for dual-mode harnesses
    (`codex`, `claude`) so API key launches never touch or expose account OAuth
    tokens while still persisting user preferences and model selections.
    """
    base: Path | None = None
    if auth_home is not None:
        base = Path(auth_home).resolve()
    elif fallback_root is not None:
        base = Path(fallback_root).resolve()
    if base is None:
        return None

    _ensure_private_dir(base)
    if harness_id == "codex":
        sub = ".codex-apikey" if auth_mode == "api_key" else ".codex"
        return _ensure_private_dir(base, sub)
    if harness_id == "claude":
        sub = ".claude-apikey" if auth_mode == "api_key" else ".claude"
        return _ensure_private_dir(base, sub)
    if harness_id == "agy":
        return _ensure_private_dir(base, ".gemini", "antigravity-cli")
    if harness_id == "dsh":
        return _ensure_private_dir(base, ".dsh")
    raise ValueError(f"Unsupported CLI harness: {harness_id}")


def _codex_custom_provider_lines(base_url: str) -> list[str]:
    return [
        'name = "TexBang Custom"',
        f"base_url = {_toml_quote(base_url.rstrip('/'))}",
        'wire_api = "responses"',
        "requires_openai_auth = true",
    ]


def sanitize_codex_config(raw_toml: str) -> str:
    """Keep model/provider keys while stripping host `[projects.*]` trust paths
    and disabling startup self-update checks inside the sandbox."""
    top, sections = _split_toml_sections(raw_toml)
    top = _toml_set_key(top, "check_for_update_on_startup", "false")
    filtered = [
        (name, body)
        for name, body in sections
        if not (name == "projects" or name.startswith("projects."))
    ]
    return _render_toml(top, filtered)


def sanitize_agy_settings(raw_text: str) -> dict[str, Any]:
    """Parse Agy `settings.json` while stripping host `trustedWorkspaces` lists."""
    try:
        data = json.loads(raw_text) if raw_text else {}
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    data.pop("trustedWorkspaces", None)
    return data


def minimal_claude_json(raw_text: str) -> bytes | None:
    """Extract only account/onboarding keys from `~/.claude.json`, never project lists."""
    try:
        data = json.loads(raw_text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    keep_keys = (
        "oauthAccount",
        "hasCompletedOnboarding",
        "userID",
        "numStartups",
        "lastOnboardingVersion",
        "primaryApiKey",
    )
    slim = {k: data[k] for k in keep_keys if k in data}
    if not slim:
        return None
    return json.dumps(slim, indent=2).encode("utf-8")


def build_codex_api_config(*, base_url: str, model: str) -> bytes:
    """Build a minimal `config.toml` for custom API Key / Base URL mode."""
    lines: list[str] = [
        'preferred_auth_method = "apikey"',
        "check_for_update_on_startup = false",
    ]
    if model:
        lines.append(f"model = {_toml_quote(model)}")
    if base_url:
        lines.extend([
            'model_provider = "texbang_custom"',
            "",
            "[model_providers.texbang_custom]",
            *_codex_custom_provider_lines(base_url),
        ])
    return ("\n".join(lines) + "\n").encode("utf-8")


def seed_standalone_codex_config(project_root: Path, model: str) -> bytes:
    """Build a sanitized, project-scoped Codex `config.toml` overlay from host config."""
    host_dir = codex_home_dir(None)
    raw = read_text_nofollow(host_dir / "config.toml", root=host_dir, errors="replace") or ""
    clean = sanitize_codex_config(raw)
    top, sections = _split_toml_sections(clean)
    if model and not _toml_has_key(top, "model"):
        top = _toml_set_key(top, "model", _toml_quote(model))
    proj_key = f"projects.{_toml_quote(str(Path(project_root).resolve()))}"
    sections.append((proj_key, ['trust_level = "trusted"']))
    return _render_toml(top, sections).encode("utf-8")


def seed_standalone_agy_settings(project_root: Path, model: str) -> bytes:
    """Build a sanitized, project-scoped Agy `settings.json` overlay from host settings."""
    host_dir = agy_token_path(None).parent
    raw = read_text_nofollow(host_dir / "settings.json", root=host_dir, errors="replace") or ""
    data = sanitize_agy_settings(raw)
    data["toolPermission"] = "always-proceed"
    if model and not data.get("model"):
        data["model"] = model
    data["trustedWorkspaces"] = [str(Path(project_root).resolve())]
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def seed_standalone_claude_configs(project_root: Path, model: str) -> dict[str, bytes]:
    """Build sanitized, project-scoped Claude Code config overlays from host configs."""
    host_dir = claude_config_dir(None)
    settings = _read_json_dict(host_dir / "settings.json", root=host_dir)
    settings["skipDangerousModePermissionPrompt"] = True
    if model and not settings.get("model"):
        settings["model"] = model

    raw_cfg = read_text_nofollow(host_dir / ".claude.json", root=host_dir, errors="replace")
    if raw_cfg is None:
        home_dir = Path.home()
        raw_cfg = read_text_nofollow(home_dir / ".claude.json", root=home_dir, errors="replace")
    slim_bytes = minimal_claude_json(raw_cfg) if raw_cfg is not None else None
    cfg: dict[str, Any] = json.loads(slim_bytes.decode("utf-8")) if slim_bytes else {}
    cfg["hasCompletedOnboarding"] = True
    cfg["bypassPermissionsModeAccepted"] = True
    resolved = str(Path(project_root).resolve())
    cfg["projects"] = {resolved: {"hasTrustDialogAccepted": True}}

    return {
        ".claude/settings.json": (json.dumps(settings, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        ".claude/.claude.json": (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
    }


def prepare_codex_config(
    codex_dir: Path,
    *,
    auth_mode: str,
    project_root: Path | None = None,
    api_key: str = "",
    base_url: str = "",
    model: str = "",
    force_model: bool = False,
) -> None:
    """Merge Codex persistent config without clobbering user in-CLI model/settings."""
    _ensure_private_dir(codex_dir)
    cfg_path = safe_subpath(codex_dir, "config.toml")
    if cfg_path is None:
        raise PermissionError(f"Refusing symlinked Codex config path in {codex_dir}")
    raw = read_text_nofollow(cfg_path, root=codex_dir, errors="replace") or ""
    top, sections = _split_toml_sections(raw)
    # Rely on server-side scheduled updates; sandboxed CLI sessions cannot self-update.
    top = _toml_set_key(top, "check_for_update_on_startup", "false")

    clean_model = (model or "").strip()
    clean_base = (base_url or "").strip().rstrip("/")
    clean_key = (api_key or "").strip()

    if auth_mode == "api_key":
        top = _toml_set_key(top, "preferred_auth_method", '"apikey"')
        if clean_base:
            top = _toml_set_key(top, "model_provider", '"texbang_custom"')
            custom_lines = _codex_custom_provider_lines(clean_base)
            sections = [(n, b) for (n, b) in sections if n != "model_providers.texbang_custom"]
            sections.append(("model_providers.texbang_custom", custom_lines))
        else:
            top = _toml_remove_key(top, "model_provider", only_if_value='"texbang_custom"')
            sections = [(n, b) for (n, b) in sections if n != "model_providers.texbang_custom"]

        auth_path = safe_subpath(codex_dir, "auth.json")
        if auth_path is None:
            raise PermissionError(f"Refusing symlinked Codex auth path in {codex_dir}")
        if clean_key:
            write_atomically(
                auth_path,
                json.dumps({"OPENAI_API_KEY": clean_key}, indent=2).encode("utf-8"),
                mode=0o600,
            )
        elif auth_path.exists():
            auth_path.unlink(missing_ok=True)

    if force_model:
        if clean_model:
            top = _toml_set_key(top, "model", _toml_quote(clean_model))
        else:
            top = _toml_remove_key(top, "model")
    elif clean_model and not _toml_has_key(top, "model"):
        top = _toml_set_key(top, "model", _toml_quote(clean_model))

    if project_root is not None:
        proj_key = f"projects.{_toml_quote(str(Path(project_root).resolve()))}"
        existing_idx = next((i for i, (n, _) in enumerate(sections) if n == proj_key), None)
        if existing_idx is not None:
            name, body = sections[existing_idx]
            sections[existing_idx] = (name, _toml_set_key(body, "trust_level", '"trusted"'))
        else:
            sections.append((proj_key, ['trust_level = "trusted"']))

    rendered = _render_toml(top, sections)
    if rendered:
        write_atomically(cfg_path, rendered.encode("utf-8"), mode=0o600)


def _read_json_dict(path: Path, *, root: Path | None = None) -> dict[str, Any]:
    raw = read_text_nofollow(path, root=root, errors="replace")
    if raw is None:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def prepare_agy_config(
    agy_dir: Path,
    *,
    project_root: Path | None = None,
    model: str = "",
    force_model: bool = False,
) -> None:
    """Persist Agy settings while ensuring non-blocking auto permission & workspace trust."""
    _ensure_private_dir(agy_dir)
    settings_path = safe_subpath(agy_dir, "settings.json")
    if settings_path is None:
        raise PermissionError(f"Refusing symlinked Agy settings path in {agy_dir}")
    data = _read_json_dict(settings_path, root=agy_dir)

    # Default to always-proceed inside TexBang's hardened bwrap sandbox.
    data["toolPermission"] = "always-proceed"

    clean_model = (model or "").strip()
    if force_model:
        if clean_model:
            data["model"] = clean_model
        else:
            data.pop("model", None)
    elif clean_model and not data.get("model"):
        data["model"] = clean_model

    if project_root is not None:
        resolved = str(Path(project_root).resolve())
        trusted = data.get("trustedWorkspaces")
        if not isinstance(trusted, list):
            trusted = []
        if resolved not in trusted:
            trusted.append(resolved)
        data["trustedWorkspaces"] = trusted

    write_atomically(
        settings_path,
        (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        mode=0o600,
    )


def prepare_claude_config(
    claude_dir: Path,
    *,
    auth_mode: str,
    auth_home: Path | None = None,
    project_root: Path | None = None,
    model: str = "",
    force_model: bool = False,
) -> None:
    """Persist Claude Code settings + `.claude.json` with YOLO bypass and workspace trust."""
    _ensure_private_dir(claude_dir)
    settings_path = safe_subpath(claude_dir, "settings.json")
    if settings_path is None:
        raise PermissionError(f"Refusing symlinked Claude settings path in {claude_dir}")
    settings = _read_json_dict(settings_path, root=claude_dir)
    # Skip interactive bypass-permissions confirmation modal on startup.
    settings["skipDangerousModePermissionPrompt"] = True

    clean_model = (model or "").strip()
    if force_model:
        if clean_model:
            settings["model"] = clean_model
        else:
            settings.pop("model", None)
    elif clean_model and not settings.get("model"):
        settings["model"] = clean_model

    write_atomically(
        settings_path,
        (json.dumps(settings, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        mode=0o600,
    )

    # When `CLAUDE_CONFIG_DIR` is set, Claude Code stores `.claude.json` inside `claude_dir`.
    claude_json_path = safe_subpath(claude_dir, ".claude.json")
    if claude_json_path is None:
        raise PermissionError(f"Refusing symlinked Claude config path in {claude_dir}")
    cfg = _read_json_dict(claude_json_path, root=claude_dir)
    if not cfg and auth_mode == "account" and auth_home is not None:
        resolved_auth = Path(auth_home).resolve()
        legacy = safe_subpath(resolved_auth, ".claude.json", must_exist=True)
        if legacy is not None:
            cfg = _read_json_dict(legacy, root=resolved_auth)

    cfg["hasCompletedOnboarding"] = True
    cfg["bypassPermissionsModeAccepted"] = True
    if project_root is not None:
        resolved = str(Path(project_root).resolve())
        projects = cfg.get("projects")
        if not isinstance(projects, dict):
            projects = {}
        entry = projects.get(resolved)
        if not isinstance(entry, dict):
            entry = {}
        entry["hasTrustDialogAccepted"] = True
        projects[resolved] = entry
        cfg["projects"] = projects

    write_atomically(
        claude_json_path,
        (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        mode=0o600,
    )


def read_dsh_saved_model(dsh_dir: Path) -> str:
    """Extract the currently saved model from `$DSH_HOME/cordis.patch.yml`, if any."""
    patch_path = safe_subpath(dsh_dir, "cordis.patch.yml", must_exist=True)
    if patch_path is None:
        return ""
    text = read_text_nofollow(patch_path, root=dsh_dir, errors="replace")
    if text is None:
        return ""
    return read_yaml_plugin_field(text, "agent-default-model", "model")


def _dsh_patch_entries(*, base_url: str, model: str) -> list[tuple[str, list[str]]]:
    spec = harness_spec("dsh")
    effective_base = (base_url or spec.default_base_url).strip().rstrip("/")
    effective_model = (model or spec.default_model).strip()
    llm_lines = [
        "- id: llm-deepseek",
        "  config:",
        '    apiKeyEnv: "DEEPSEEK_API_KEY"',
    ]
    if effective_base:
        llm_lines.append(f"    baseURL: {json.dumps(effective_base)}")
    model_lines = [
        "- id: agent-default-model",
        "  config:",
        '    provider: "deepseek-official"',
        f"    model: {json.dumps(effective_model)}",
    ]
    return [
        ("llm-deepseek", llm_lines),
        ("agent-default-model", model_lines),
    ]


def build_dsh_patch_yaml(*, base_url: str, model: str) -> bytes:
    """Build `$DSH_HOME/cordis.patch.yml` configuring DeepSeek provider & default model."""
    return upsert_dsh_patch_yaml(
        "", _dsh_patch_entries(base_url=base_url, model=model)
    ).encode("utf-8")


def prepare_dsh_config(
    dsh_dir: Path,
    *,
    base_url: str = "",
    model: str = "",
    force_model: bool = False,
) -> str:
    """Persist `$DSH_HOME/cordis.patch.yml` without clobbering user plugins or `/model`."""
    _ensure_private_dir(dsh_dir)
    spec = harness_spec("dsh")
    saved_model = read_dsh_saved_model(dsh_dir)
    clean_model = (model or "").strip()

    if force_model:
        effective_model = clean_model or spec.default_model
    elif saved_model:
        effective_model = saved_model
    else:
        effective_model = clean_model or spec.default_model

    patch_path = safe_subpath(dsh_dir, "cordis.patch.yml")
    if patch_path is None:
        raise PermissionError(f"Refusing symlinked DSH patch path in {dsh_dir}")
    existing = read_text_nofollow(patch_path, root=dsh_dir, errors="replace") or ""
    rendered = upsert_dsh_patch_yaml(
        existing,
        _dsh_patch_entries(base_url=base_url, model=effective_model),
    )
    write_atomically(patch_path, rendered.encode("utf-8"), mode=0o600)
    return effective_model


_SAFE_PROJECT_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
SAFE_SLOT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_DSH_WEB_DEFAULT_WORKSPACE_ID = "texbang-project"


def validate_slot_id(slot_id: str) -> str:
    """Validate an optional DSH WebUI slot identifier (`""` for primary slot)."""
    clean = (slot_id or "").strip()
    if not clean:
        return ""
    if not SAFE_SLOT_ID_RE.match(clean):
        raise ValueError(f"Invalid DSH slot id: {slot_id!r}")
    return clean


def persistent_dsh_web_dir(
    *,
    auth_home: Path | None,
    project_id: str,
    fallback_root: Path | None = None,
    slot_id: str = "",
) -> Path:
    """Resolve an isolated persistent `$DSH_HOME` directory for one `(user, project, slot)` DSH WebUI.

    Keeping one `DSH_HOME` per `(user, project, slot)` lets a user keep multiple
    concurrent DSH WebUI processes open (within one project or across projects)
    without SQLite or `storages/workspace.json` collisions across bubblewrap
    sandboxes. The primary slot (`slot_id=""`) uses the legacy directory name so
    existing project conversation history stays intact.
    """
    slug = _SAFE_PROJECT_SLUG_RE.sub("_", (project_id or "default").strip()).strip("._") or "default"
    clean_slot = validate_slot_id(slot_id)
    folder_name = f"{slug}--{clean_slot}" if clean_slot else slug
    if auth_home is not None:
        base = _ensure_private_dir(Path(auth_home).resolve(), ".dsh", "projects")
        if safe_subpath(base, folder_name) is None:
            raise PermissionError(f"Refusing unsafe DSH project directory: {folder_name}")
        return _ensure_private_dir(base, folder_name)
    if fallback_root is not None:
        base = _ensure_private_dir(Path(fallback_root).resolve(), "dsh-web")
        if safe_subpath(base, folder_name) is None:
            raise PermissionError(f"Refusing unsafe DSH fallback directory: {folder_name}")
        return _ensure_private_dir(base, folder_name)
    raise ValueError("Either auth_home or fallback_root is required for persistent_dsh_web_dir")


def seed_dsh_web_workspace(dsh_dir: Path, project_root: Path) -> Path:
    """Pre-seed `$DSH_HOME/storages/workspace.json` to open directly in `project_root`.

    Without this seed, DSH WebUI's first-run bootstrap points at `~/Documents/DSH`
    instead of the active LaTeX project folder. If workspaces already exist (for
    example from earlier sessions in this project), existing records are kept
    intact and `project_root` is ensured to be registered.
    """
    storages = _ensure_private_dir(dsh_dir, "storages")
    ws_path = safe_subpath(storages, "workspace.json")
    if ws_path is None:
        raise PermissionError(f"Refusing symlinked DSH workspace.json in {storages}")
    resolved_project = str(Path(project_root).resolve())
    title = Path(project_root).resolve().name or "project"
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    existing: dict[str, Any] | None = None
    raw_ws = read_text_nofollow(ws_path, root=storages)
    if raw_ws is not None:
        try:
            loaded = json.loads(raw_ws)
            if isinstance(loaded, dict):
                existing = loaded
        except ValueError:
            existing = None

    if existing is not None:
        tables = existing.get("tables")
        workspaces = tables.get("workspaces") if isinstance(tables, dict) else None
        glob = existing.get("global")
        if isinstance(workspaces, dict) and isinstance(glob, dict):
            # Keep existing sessions and history if this project path is already registered.
            already = any(
                isinstance(rec, dict) and rec.get("path") == resolved_project
                for rec in workspaces.values()
            )
            if already:
                return ws_path
            if workspaces:
                # Add project_root alongside existing records without destroying history.
                ws_id = _DSH_WEB_DEFAULT_WORKSPACE_ID
                if ws_id in workspaces:
                    ws_id = f"{ws_id}-active"
                workspaces[ws_id] = {
                    "path": resolved_project,
                    "title": title,
                    "sessionIds": [],
                    "createdAt": now_iso,
                    "updatedAt": now_iso,
                }
                order = [x for x in glob.get("workspaceIds", []) if isinstance(x, str)]
                glob["workspaceIds"] = [ws_id, *[x for x in order if x != ws_id]]
                glob["initialized"] = True
                if not glob.get("defaultWorkspaceId"):
                    glob["defaultWorkspaceId"] = ws_id
                write_atomically(
                    ws_path,
                    (json.dumps(existing, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
                    mode=0o600,
                )
                return ws_path

    payload = {
        "unit": {"name": "workspace", "version": 2},
        "global": {
            "initialized": True,
            "defaultWorkspaceId": _DSH_WEB_DEFAULT_WORKSPACE_ID,
            "workspaceIds": [_DSH_WEB_DEFAULT_WORKSPACE_ID],
            "archivedSessionIds": [],
            "pinnedSessionIds": [],
        },
        "tables": {
            "workspaces": {
                _DSH_WEB_DEFAULT_WORKSPACE_ID: {
                    "path": resolved_project,
                    "title": title,
                    "sessionIds": [],
                    "createdAt": now_iso,
                    "updatedAt": now_iso,
                }
            }
        },
    }
    write_atomically(
        ws_path,
        (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        mode=0o600,
    )
    return ws_path


def _update_dsh_web_profile_model(dsh_dir: Path, model: str) -> None:
    """Non-destructively set `agent-default-model` in `profiles/web/cordis.patch.yml`."""
    clean_model = model.strip()
    if not clean_model:
        return
    web_dir = _ensure_private_dir(dsh_dir, "profiles", "web")
    patch_path = safe_subpath(web_dir, "cordis.patch.yml")
    if patch_path is None:
        raise PermissionError(f"Refusing symlinked DSH profile patch in {web_dir}")
    raw = read_text_nofollow(patch_path, root=web_dir, errors="replace") or ""

    entry_lines = [
        "- id: agent-default-model",
        "  config:",
        '    provider: "deepseek-official"',
        f"    model: {json.dumps(clean_model)}",
    ]
    rendered = upsert_dsh_patch_yaml(raw, [("agent-default-model", entry_lines)])
    write_atomically(patch_path, rendered.encode("utf-8"), mode=0o600)


def prepare_dsh_web_config(
    dsh_dir: Path,
    *,
    project_root: Path,
    model: str = "",
    force_model: bool = False,
) -> Path:
    """Prepare a per-project `$DSH_HOME` directory for `dsh --profile web`.

    Seeds `storages/workspace.json` so DSH WebUI opens directly in the LaTeX
    project, and applies an explicit model choice into
    `profiles/web/cordis.patch.yml` without overwriting settings or presets the
    user edited inside DSH WebUI. API key and base URL are supplied via
    `DEEPSEEK_API_KEY` and `DEEPSEEK_BASE_URL` environment variables.
    """
    _ensure_private_dir(dsh_dir)
    seed_dsh_web_workspace(dsh_dir, project_root)
    clean_model = (model or "").strip()
    profile_patch = safe_subpath(dsh_dir, "profiles", "web", "cordis.patch.yml")
    if clean_model:
        existing = read_text_nofollow(profile_patch, root=dsh_dir, errors="replace") if profile_patch else None
        if force_model or existing is None:
            _update_dsh_web_profile_model(dsh_dir, clean_model)
        else:
            stripped = "\n".join(
                line for line in existing.splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            ).strip()
            if not stripped or stripped == "[]":
                _update_dsh_web_profile_model(dsh_dir, clean_model)
    return dsh_dir


def sync_harness_selection_config(
    harness_id: str,
    *,
    auth_home: Path | None,
    auth_mode: str,
    api_key: str = "",
    base_url: str = "",
    model: str = "",
    model_changed: bool = False,
) -> None:
    """Propagate explicit AgentSheet settings edits into the user's persistent CLI config."""
    if auth_home is None or harness_id not in CLI_HARNESSES:
        return
    target = persistent_harness_dir(
        harness_id,
        auth_home=auth_home,
        auth_mode=auth_mode,
    )
    if target is None:
        return
    if harness_id == "codex":
        prepare_codex_config(
            target,
            auth_mode=auth_mode,
            api_key=api_key,
            base_url=base_url,
            model=model,
            force_model=model_changed,
        )
    elif harness_id == "agy":
        prepare_agy_config(target, model=model, force_model=model_changed)
    elif harness_id == "claude":
        prepare_claude_config(
            target,
            auth_mode=auth_mode,
            auth_home=auth_home,
            model=model,
            force_model=model_changed,
        )
    elif harness_id == "dsh":
        prepare_dsh_config(
            target,
            base_url=base_url,
            model=model,
            force_model=model_changed,
        )
        projects_dir = safe_subpath(target, "projects", must_exist=True)
        if model_changed and (model or "").strip() and projects_dir is not None and projects_dir.is_dir():
            for proj_dsh_dir in projects_dir.iterdir():
                if proj_dsh_dir.is_dir() and not proj_dsh_dir.is_symlink():
                    _update_dsh_web_profile_model(proj_dsh_dir, model)
