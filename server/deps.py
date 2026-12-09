"""FastAPI request dependencies for authenticated TexBang principals."""

from __future__ import annotations

from fastapi import HTTPException, Request

from server.context import LabContext, get_context
from texbang.models import Principal


def get_lab() -> LabContext:
    return get_context()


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
