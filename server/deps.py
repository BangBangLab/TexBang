"""FastAPI request dependencies for authenticated TexBang principals."""

from __future__ import annotations

import ipaddress

from fastapi import HTTPException, Request

from server.context import LabContext, get_context
from texbang.auth_service import parse_trusted_proxies, resolve_client_ip
from texbang.models import Principal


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


def trusted_base_url(request: Request) -> str:
    """Build external base URL honoring X-Forwarded-* headers only from trusted proxies."""
    socket_host = request.client.host if request.client else ""
    if is_trusted_proxy(socket_host):
        raw_proto = (request.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
        proto = raw_proto if raw_proto in ("http", "https") else (request.url.scheme or "http")
        raw_host = (request.headers.get("x-forwarded-host") or "").split(",", 1)[0].strip()
        host = raw_host or request.headers.get("host") or request.url.netloc
    else:
        proto = request.url.scheme or "http"
        host = request.headers.get("host") or request.url.netloc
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
