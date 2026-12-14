"""FastAPI request dependencies for authenticated TexBang principals."""

from __future__ import annotations

import ipaddress
import os
import re

from fastapi import HTTPException, Request

from server.context import LabContext, get_context
from texbang.auth_service import parse_trusted_proxies, resolve_client_ip
from texbang.models import Principal, ProjectRole, role_allows

_SAFE_HOST_RE = re.compile(
    r"^(?:\[[0-9A-Fa-f:]+\]|[A-Za-z0-9](?:[A-Za-z0-9.-]{0,253}[A-Za-z0-9])?)(?::\d{1,5})?$"
)


def get_lab() -> LabContext:
    return get_context()


def _trusted_proxy_nets():
    try:
        stored = get_context().auth.get_lab_setting("trusted_proxies")
        raw_cidrs = str(stored.get("cidrs", "")).strip() if isinstance(stored, dict) else ""
    except Exception:
        raw_cidrs = ""
    return parse_trusted_proxies(raw_cidrs) if raw_cidrs else parse_trusted_proxies()


def is_trusted_proxy(socket_host: str) -> bool:
    """Whether `socket_host` belongs to configured trusted reverse proxies."""
    if not socket_host:
        return False
    try:
        addr = ipaddress.ip_address(socket_host.strip())
    except ValueError:
        return False
    return any(addr in net for net in _trusted_proxy_nets())


def client_ip(request: Request) -> str:
    """Resolve real client IP honoring X-Forwarded-For only from configured trusted proxies."""
    socket_host = request.client.host if request.client else "unknown"
    forwarded_for = request.headers.get("x-forwarded-for", "")
    if not forwarded_for:
        return socket_host
    return resolve_client_ip(socket_host, forwarded_for, trusted_proxies=_trusted_proxy_nets())


def _clean_host_header(raw: str) -> str:
    candidate = (raw or "").split(",", 1)[0].strip()
    if candidate and _SAFE_HOST_RE.fullmatch(candidate):
        return candidate
    return ""


def trusted_base_url(request: Request) -> str:
    """Build external base URL honoring `TEXBANG_PUBLIC_URL` or trusted proxy headers."""
    configured = (os.environ.get("TEXBANG_PUBLIC_URL") or "").strip().rstrip("/")
    if configured and re.match(r"^https?://[^\s@]+$", configured, re.IGNORECASE):
        return configured

    socket_host = request.client.host if request.client else ""
    fallback_host = _clean_host_header(request.url.netloc) or "127.0.0.1:8450"
    if is_trusted_proxy(socket_host):
        raw_proto = (request.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
        proto = raw_proto if raw_proto in ("http", "https") else (request.url.scheme or "http")
        host = (
            _clean_host_header(request.headers.get("x-forwarded-host") or "")
            or _clean_host_header(request.headers.get("host") or "")
            or fallback_host
        )
    else:
        proto = request.url.scheme or "http"
        host = _clean_host_header(request.headers.get("host") or "") or fallback_host
    return f"{proto}://{host}".rstrip("/")


def current_principal(request: Request) -> Principal | None:
    return getattr(request.state, "principal", None)


def require_principal(request: Request) -> Principal:
    principal = current_principal(request)
    if principal is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return principal


def require_user(request: Request) -> Principal:
    principal = require_principal(request)
    if principal.is_agent:
        raise HTTPException(status_code=403, detail="Agent tokens cannot access this endpoint.")
    return principal


def require_admin(request: Request) -> Principal:
    principal = require_principal(request)
    if not principal.is_admin:
        raise HTTPException(status_code=403, detail="Administrator permission required.")
    return principal


def user_project_role(principal: Principal | None, project_id: str) -> ProjectRole | None:
    """Look up the explicit membership role of a user principal on `project_id`."""
    if principal is None or not principal.is_user:
        return None
    return get_context().projects.role_for(project_id, principal.id)


def has_project_access(principal: Principal | None, project_id: str) -> bool:
    """Whether `principal` can access `project_id` (read or higher)."""
    if principal is None or principal.is_admin:
        return True
    if principal.is_agent:
        return principal.can_agent_access(project_id, "read")
    return user_project_role(principal, project_id) is not None


def can_write_project(principal: Principal | None, project_id: str) -> bool:
    """Whether `principal` is allowed to mutate shared state for `project_id`."""
    if principal is None or principal.is_admin:
        return True
    if principal.is_agent:
        return principal.can_agent_access(project_id, "write")
    return role_allows(user_project_role(principal, project_id), "editor")


def can_compile_project(principal: Principal | None, project_id: str) -> bool:
    """Whether `principal` is allowed to trigger a LaTeX build for `project_id`."""
    if not get_context().auth.has_users():
        return True
    if principal is None:
        return False
    if principal.is_agent:
        return principal.can_agent_access(project_id, "compile")
    if principal.is_admin:
        return True
    return role_allows(user_project_role(principal, project_id), "editor")


def can_manage_project(principal: Principal | None, project_id: str) -> bool:
    """Whether `principal` is a project owner or lab administrator."""
    return bool(
        principal
        and principal.is_user
        and (principal.is_admin or user_project_role(principal, project_id) == "owner")
    )


def project_access(principal: Principal | None, project_id: str) -> dict:
    """Per-subscriber project permissions shared by open and reconnect."""
    role: ProjectRole | str = "owner"
    if principal is not None:
        if principal.is_agent:
            role = "editor" if principal.can_agent_access(project_id, "write") else "viewer"
        elif principal.is_user:
            role = user_project_role(principal, project_id) or (
                "owner" if principal.is_admin else "viewer"
            )
    return {
        "myRole": role,
        "canEdit": role_allows(role, "editor") or bool(principal and principal.is_admin),  # type: ignore[arg-type]
    }


async def read_bounded_body(
    request: Request,
    limit: int,
    *,
    too_large_detail: str = "Request body exceeds limit.",
) -> bytes:
    """Stream a request body into memory while enforcing a hard `limit` in bytes."""
    raw_len = request.headers.get("content-length")
    if raw_len:
        try:
            if int(raw_len) > limit:
                raise HTTPException(413, too_large_detail)
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HTTPException(413, too_large_detail)
        chunks.append(chunk)
    return b"".join(chunks)
