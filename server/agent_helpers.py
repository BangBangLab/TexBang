"""Shared stateless helpers for Web Agent, Harness CLI, and Agent Pages routers."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import Body, HTTPException, Request

from nexttex import claude_auth
from nexttex.harness.config_store import sync_harness_selection_config
from nexttex.harness.registry import (
    CLI_HARNESSES,
    HARNESS_SPECS,
    HarnessStatus,
    is_harness_ready,
    mask_key_tail,
    probe_harness,
    resolve_auth_mode,
)
from nexttex.providers import PROVIDERS
from server import runtime as rt
from server.context import get_context
from server.deps import current_principal
from texbang.web_agent_manager import WebAgentError

SELECTION_LINES = 200
SELECTION_CHARS = 24_000

CLAUDE_MODELS = [
    {"id": "", "name": "Default", "note": "Whatever your Claude plan gives"},
    {"id": "claude-opus-5-5", "name": "Opus 5.5", "note": "The most careful"},
    {"id": "claude-sonnet-5", "name": "Sonnet 5", "note": "Quick, and good at prose"},
    {"id": "claude-haiku-4-5", "name": "Haiku 4.5", "note": "Fastest, for small edits"},
]

CODEX_MODELS = [
    {"id": "", "name": "Default", "note": "CodeX default"},
]

AGY_MODELS = [
    {"id": "", "name": "Default", "note": "Agy account default"},
]

DSH_MODELS = [
    {"id": "", "name": "Default", "note": "deepseek-flash"},
    {"id": "deepseek-flash", "name": "DeepSeek-V4.1-Flash", "note": "Fast default"},
    {"id": "deepseek-v4-pro", "name": "DeepSeek-V4-Pro", "note": "Deep reasoning"},
    {"id": "deepseek-chat", "name": "DeepSeek Chat", "note": "General chat"},
    {"id": "deepseek-reasoner", "name": "DeepSeek Reasoner", "note": "Reasoning"},
]


def http_error(exc: WebAgentError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


def user_auth_scope(principal: object, *, create: bool = False) -> tuple[str, Path | None]:
    """Return `(scope_key, isolated_auth_home)` for the authenticated principal.

    In multi-user mode (`principal.is_user`), every user gets their own private
    `<state_dir>/harness-auth/<user_id>` directory and isolated PTY scope so
    accounts, logins, and billing never leak across users or touch host `/root`.
    In single-user standalone mode (`principal is None` or legacy token), returns
    `("host", None)`.
    """
    if principal is not None and getattr(principal, "is_user", False):
        auth_home = get_context().web_agent.user_auth_home(principal, create=create)  # type: ignore[arg-type]
        return str(getattr(principal, "id", "host")), auth_home
    return "host", None


def models_for(provider: str, agent: object = None) -> list[dict]:
    if agent is not None:
        getter = getattr(agent, "available_models", None)
        if callable(getter):
            live = getter()
            if live:
                return list(live)
    if provider == "codex":
        return CODEX_MODELS
    if provider == "agy":
        return AGY_MODELS
    if provider == "dsh":
        return DSH_MODELS
    return CLAUDE_MODELS


def model_is_wrong_provider(provider: str, model: str, *, auth_mode: str = "") -> bool:
    if not model:
        return False
    if provider in ("codex", "agy", "dsh"):
        return False
    if provider == "claude" and auth_mode == "api_key":
        return False
    return not model.startswith("claude-")


def selected_context(selection: dict | None) -> str:
    """Format the highlighted editor passage as a preamble for the model."""
    if not selection:
        return ""
    text = str(selection.get("text") or "")
    if not text.strip():
        return ""
    name = str(selection.get("file") or "the open file")
    first = selection.get("fromLine")
    last = selection.get("toLine")

    lines = text.split("\n")
    dropped = 0
    if len(lines) > SELECTION_LINES:
        dropped = len(lines) - SELECTION_LINES
        lines = lines[:SELECTION_LINES]
        text = "\n".join(lines)
    if len(text) > SELECTION_CHARS:
        text = text[:SELECTION_CHARS]
        dropped = max(dropped, 1)

    where = (
        f"{name}, lines {first}\u2013{last}"
        if isinstance(first, int) and isinstance(last, int) and last != first
        else f"{name}, line {first}" if isinstance(first, int) else name
    )
    tail = f"\n[\u2026and {dropped} more lines, not shown]" if dropped else ""
    return (
        "The writer has this passage selected in the editor "
        f"({where}). Their question is most likely about it.\n"
        f"<selection>\n{text}{tail}\n</selection>"
    )


def instance_harness_summary(provider: str) -> dict:
    configs = rt.SETTINGS.harness_configs if isinstance(rt.SETTINGS.harness_configs, dict) else {}
    entry = configs.get(provider) if isinstance(configs.get(provider), dict) else {}
    key = str(entry.get("apiKey") or "").strip()
    base = str(entry.get("baseUrl") or "").strip()
    model = str(entry.get("model") or "").strip()
    mode = resolve_auth_mode(provider, str(entry.get("authMode") or ""), api_key=key, base_url=base)
    return {
        "authMode": mode,
        "hasApiKey": bool(key),
        "keyTail": mask_key_tail(key),
        "baseUrl": base,
        "model": model,
    }


async def agent_status_handler(
    request: Request | None = None,
    *,
    preprobed: dict[str, HarnessStatus] | None = None,
):
    principal = current_principal(request) if request is not None else None
    _, auth_home = user_auth_scope(principal, create=False)
    effective = get_context().web_agent.resolve_llm_config(principal, rt.SETTINGS)
    provider = effective.provider if effective.provider in PROVIDERS else "claude"
    source_extra = {"source": effective.source} if effective.source != "instance" else {}
    if provider == "none":
        return {"provider": "none", "ready": True, **source_extra}

    async def _get_probe(hid: str) -> HarnessStatus:
        if preprobed is not None and hid in preprobed:
            return preprobed[hid]
        return await asyncio.to_thread(
            probe_harness, hid, include_version=False, auth_home=auth_home
        )

    if provider == "claude":
        if effective.auth_mode == "api_key":
            probe = await _get_probe("claude")
            ready = is_harness_ready(
                probe,
                auth_mode="api_key",
                has_api_key=bool(effective.api_key),
                base_url=effective.base_url,
            )
            return {
                "provider": "claude",
                "authMode": "api_key",
                "installed": probe.installed,
                "ready": ready,
                "model": effective.model,
                "baseUrl": effective.base_url,
                "keyTail": mask_key_tail(effective.api_key),
                "compactPercent": rt.SETTINGS.compact_percent,
                **source_extra,
            }

        def _claude_status_for(home: Path | None) -> dict:
            try:
                return claude_auth.status(auth_home=home)
            except TypeError:
                return claude_auth.status()

        status = await asyncio.to_thread(_claude_status_for, auth_home)
        return {
            "provider": "claude",
            "authMode": "account",
            "ready": bool(status.get("loggedIn")),
            **status,
            "compactPercent": rt.SETTINGS.compact_percent,
            **source_extra,
        }

    # External CLI harnesses: `codex`, `agy`, `dsh`.
    probe = await _get_probe(provider)
    auth_mode = resolve_auth_mode(
        provider,
        effective.auth_mode,
        api_key=effective.api_key,
        base_url=effective.base_url,
    )
    ready = is_harness_ready(
        probe,
        auth_mode=auth_mode,
        has_api_key=bool(effective.api_key),
        base_url=effective.base_url,
    )
    return {
        "provider": provider,
        "authMode": auth_mode,
        "installed": probe.installed,
        "loggedIn": probe.account_logged_in,
        "accountLabel": probe.account_label,
        "email": probe.account_label,
        "ready": ready,
        "model": effective.model,
        "baseUrl": effective.base_url if auth_mode == "api_key" else "",
        "keyTail": mask_key_tail(effective.api_key) if auth_mode == "api_key" else "",
        "reason": probe.reason,
        **source_extra,
    }


def save_instance_harness_config(
    *,
    provider: str,
    key: str = "",
    model: str = "",
    baseUrl: str | None = None,
    authMode: str | None = None,
    request: Request | None = None,
    clearApiKey: bool = False,
    keep_selected_provider: bool = False,
) -> None:
    """Persist standalone/instance harness config without closing active project sessions."""
    if provider not in PROVIDERS:
        raise HTTPException(400, f"provider must be one of {', '.join(PROVIDERS)}")
    clean_base = (baseUrl or "").strip() if baseUrl is not None else None
    if clean_base is not None:
        if clean_base and not clean_base.lower().startswith(("http://", "https://")):
            raise HTTPException(400, "the base URL must start with http:// or https://")
    if provider == "agy" and (key.strip() or clean_base):
        raise HTTPException(400, "Agy uses account sign-in only.")

    if not keep_selected_provider:
        changed = rt.SETTINGS.provider != provider
        rt.SETTINGS.provider = provider
        if changed and not model.strip():
            rt.SETTINGS.model = ""
    if not isinstance(rt.SETTINGS.harness_configs, dict):
        rt.SETTINGS.harness_configs = {}

    if provider in CLI_HARNESSES:
        prev = dict(rt.SETTINGS.harness_configs.get(provider) or {})
        prev_model = str(prev.get("model") or "")
        if clearApiKey:
            next_key = ""
        elif key.strip():
            next_key = key.strip()
        else:
            next_key = str(prev.get("apiKey") or "")
        next_base = clean_base if clean_base is not None else str(prev.get("baseUrl") or "")
        next_model = model.strip()[:120] if model.strip() else prev_model
        if provider == "agy":
            next_key = ""
            next_base = ""
        requested_mode = authMode or (
            "api_key" if (key.strip() or clean_base) else str(prev.get("authMode") or "")
        )
        next_mode = resolve_auth_mode(
            provider, requested_mode, api_key=next_key, base_url=next_base
        )
        rt.SETTINGS.harness_configs[provider] = {
            "authMode": next_mode,
            "apiKey": next_key,
            "baseUrl": next_base,
            "model": next_model,
        }
        if next_model and not keep_selected_provider:
            rt.SETTINGS.model = next_model
        principal = current_principal(request) if request is not None else None
        _, auth_home = user_auth_scope(principal, create=False)
        if auth_home is not None:
            sync_harness_selection_config(
                provider,
                auth_home=auth_home,
                auth_mode=next_mode,
                api_key=next_key,
                base_url=next_base,
                model=next_model,
                model_changed=bool(model.strip()) and next_model != prev_model,
            )
    elif provider == "none" and not keep_selected_provider:
        rt.SETTINGS.openai_key = ""
        rt.SETTINGS.openai_base_url = ""

    try:
        rt.SETTINGS.save()
    except OSError as error:
        raise HTTPException(500, f"could not save settings: {error}")


async def agent_provider_handler(
    provider: str = Body(...),
    key: str = Body(""),
    model: str = Body(""),
    baseUrl: str | None = Body(None),
    authMode: str | None = Body(None),
    request: Request = None,  # type: ignore[assignment]
    clearApiKey: bool = Body(False),
):
    save_instance_harness_config(
        provider=provider,
        key=key,
        model=model,
        baseUrl=baseUrl,
        authMode=authMode,
        request=request,
        clearApiKey=clearApiKey,
        keep_selected_provider=False,
    )

    open_sessions = list(rt.SESSIONS.values())
    for session in open_sessions:
        if session.any_agent_busy():
            await session.agent_runtimes.interrupt_all()
    await asyncio.sleep(0)
    for project_id, session in [(i, s) for i, s in rt.SESSIONS.items() if s in open_sessions]:
        await rt.close_session(project_id, session)
    rt.SESSIONS.clear()
    await rt.AGENT_WINDOWS.stop_user("host")
    return await agent_status_handler(request)
