"""HTTP middleware, authentication, ACL enforcement, security headers, and sync WebSocket."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import secrets
import time
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Match

from nexttex import auth, diag
from server import runtime as rt
from server.acl import AccessLevel, evaluate_access, match_http_rule, match_ws_rule
from server.auth_pages import all_auth_pages_for_csp, bootstrap_page, lab_sign_in_page
from server.context import get_context
from server.deps import client_ip, user_project_role
from server.session import ProjectSession
from texbang.models import Principal, ProjectRole, TexBangError, role_allows

log = logging.getLogger("nexttex.server")

OPEN_PATHS = (
    "/assets/",
    "/favicon",
    "/api/login",
    "/signup",
    "/register",
    "/bootstrap",
    "/api/register",
    "/api/bootstrap/",
)
KATEX_PATH = "/assets/katex/"
PAGE_STATE_PATH = re.compile(r"^/api/projects/[A-Za-z0-9_-]+/pages/[a-z0-9-]+/state$")
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
PROJECT_PATH = re.compile(r"^/api/projects/([^/]+)/")

SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
}

CONTENT_POLICY = ""


def supplied_token(request: Request) -> str:
    """Resolve credential offered by a request: Bearer header, cookie, or query token."""
    header = request.headers.get("authorization", "")
    bearer = header[7:].strip() if header.lower().startswith("bearer ") else ""
    return (
        bearer
        or request.cookies.get(rt.COOKIE)
        or request.headers.get("x-nexttex-token")
        or request.query_params.get("token")
        or ""
    )


def resolve_principal(supplied: str) -> tuple[str, Principal | None]:
    """Resolve a user session cookie or revocable agent bearer token into `(kind, Principal)`."""
    if not supplied:
        return "", None
    ctx = get_context()
    user_principal = ctx.auth.principal_from_session(supplied)
    if user_principal is not None:
        return "user_session", user_principal
    if ctx.agent_gw is not None:
        agent_principal = ctx.agent_gw.resolve_token(supplied)
        if agent_principal is not None:
            return "agent", agent_principal
    return "", None


def authorise_socket_principal(websocket: WebSocket) -> Principal | None:
    """Authenticate a WebSocket handshake and return its resolved Principal, or None."""
    origin = websocket.headers.get("origin")
    if origin:
        host = websocket.headers.get("host", "")
        try:
            if urlsplit(origin).netloc != host:
                return None
        except ValueError:
            return None

    supplied = (
        websocket.cookies.get(rt.COOKIE)
        or websocket.query_params.get("token")
        or ""
    )
    _, principal = resolve_principal(supplied)
    return principal


def authorise_socket(websocket: WebSocket) -> bool:
    return authorise_socket_principal(websocket) is not None


async def authorise_websocket(
    websocket: WebSocket,
    path: str,
    *,
    project_id: str | None = None,
) -> tuple[Principal | None, ProjectRole | None]:
    """Authenticate and evaluate `WS_RULES` ACL for a WebSocket handshake.

    Closes the socket with `1008` and returns `(None, None)` on denial.
    """
    principal = authorise_socket_principal(websocket)
    rule, params = match_ws_rule(path)
    pid = project_id if project_id is not None else params.get("project_id")
    role = user_project_role(principal, pid) if pid else None
    allowed, _code, _msg = evaluate_access(
        principal, rule, project_id=pid, project_role=role
    )
    if not allowed or principal is None:
        await websocket.close(code=1008)
        return None, None
    return principal, role


async def open_ws_session(websocket: WebSocket, project_id: str) -> ProjectSession | None:
    """Wait for any in-flight close and return the active `ProjectSession`, or close with `1003`."""
    await rt.wait_for_close(project_id)
    try:
        return rt.session_for(project_id)
    except HTTPException:
        await websocket.close(code=1003)
        return None


def same_origin_request(request: Request) -> bool:
    fetch_site = request.headers.get("sec-fetch-site", "")
    if fetch_site:
        if fetch_site in ("same-origin", "none"):
            return True
        # Allow top-level browser navigations (clicking links from email/chat
        # or following HTTP-to-HTTPS redirects) to HTML pages such as `/`,
        # `/bootstrap`, and `/register`, while keeping `/api/*`, subresource
        # fetches, iframes, and unsafe methods strictly same-origin.
        if (
            request.method in SAFE_METHODS
            and not request.url.path.startswith("/api/")
            and request.headers.get("sec-fetch-mode", "") == "navigate"
            and request.headers.get("sec-fetch-dest", "") == "document"
        ):
            return True
        return False

    if request.method in SAFE_METHODS:
        return True

    origin = request.headers.get("origin", "")
    if not origin:
        return True
    try:
        return urlsplit(origin).netloc == request.headers.get("host", "")
    except ValueError:
        return False


def _inline_hashes() -> str:
    sources: list[str] = list(all_auth_pages_for_csp())
    index = rt.FRONTEND / "index.html"
    if index.is_file():
        try:
            sources.append(index.read_text(encoding="utf-8"))
        except OSError:
            pass

    hashes: list[str] = []
    for text in sources:
        for body in re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", text, re.S):
            digest = hashlib.sha256(body.encode("utf-8")).digest()
            hashes.append(f"'sha256-{base64.b64encode(digest).decode()}'")
    return " ".join(dict.fromkeys(hashes))


def _content_policy() -> str:
    return "; ".join([
        "default-src 'self'",
        f"script-src 'self' 'wasm-unsafe-eval' {_inline_hashes()}".strip(),
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self' data:",
        "connect-src 'self' ws: wss:",
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])


def secure(response: Response) -> Response:
    """Stamp security headers and strict CSP onto a response."""
    global CONTENT_POLICY
    if not CONTENT_POLICY:
        CONTENT_POLICY = _content_policy()
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    response.headers.setdefault("content-security-policy", CONTENT_POLICY)
    return response


def sign_in_page() -> str:
    """Return the first-admin bootstrap form before setup, or the lab sign-in page."""
    ctx = get_context()
    if not ctx.auth.has_users():
        return bootstrap_page()
    return lab_sign_in_page(allow_self_register=ctx.allow_self_register)


def register_middleware(app: FastAPI) -> None:
    """Register HTTP middleware (inner-to-outer), exception handlers, and CRDT sync socket."""

    @app.middleware("http")
    async def wait_for_closing(request: Request, call_next):
        found = PROJECT_PATH.match(request.url.path)
        if found and found.group(1) in rt.CLOSING:
            await rt.wait_for_close(found.group(1))
        return await call_next(request)

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        if request.method in SAFE_METHODS and request.url.path.startswith(KATEX_PATH):
            return await call_next(request)
        if request.method == "POST" and PAGE_STATE_PATH.match(request.url.path):
            return await call_next(request)
        if not same_origin_request(request):
            return JSONResponse(
                {"error": "This request came from another page, so it was refused."},
                status_code=403,
            )

        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > rt.MAX_BODY_BYTES:
            return JSONResponse(
                {"error": "That request is larger than this install accepts at once."},
                status_code=413,
            )

        if request.url.path.startswith(OPEN_PATHS):
            return await call_next(request)

        supplied = supplied_token(request)
        kind, principal = resolve_principal(supplied)
        if not kind or principal is None:
            explicit_header_or_query = bool(
                request.headers.get("authorization")
                or request.headers.get("x-nexttex-token")
                or request.query_params.get("token")
            )
            if supplied and (explicit_header_or_query or not request.cookies.get(rt.COOKIE)):
                address = client_ip(request)
                auth.note_failure(address)
                delay = auth.failure_delay(address)
                if delay:
                    await asyncio.sleep(delay)
            if request.url.path.startswith("/api/"):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return HTMLResponse(sign_in_page(), status_code=401)

        request.state.principal = principal

        if request.url.path.startswith("/api/"):
            rule, params = match_http_rule(request.method, request.url.path)
            if rule is not None:
                request.state.route_template = rule.template
            if rule is None:
                best_match = Match.NONE
                for route in app.routes:
                    if not hasattr(route, "original_router"):
                        route_path = getattr(route, "path", "") or ""
                        if not route_path.startswith("/api/"):
                            continue
                    matched, _ = route.matches(request.scope)
                    if matched == Match.FULL:
                        best_match = Match.FULL
                        break
                    if matched == Match.PARTIAL:
                        best_match = Match.PARTIAL
                if best_match == Match.NONE:
                    return JSONResponse({"error": "Not found."}, status_code=404)
                if best_match == Match.PARTIAL:
                    return JSONResponse({"error": "Method not allowed."}, status_code=405)
            project_id = params.get("project_id")
            ctx = get_context()
            project_role = None
            if (
                project_id
                and rule is not None
                and rule.level
                in (
                    AccessLevel.ADMIN,
                    AccessLevel.PROJECT_READ,
                    AccessLevel.PROJECT_WRITE,
                    AccessLevel.PROJECT_ADMIN,
                    AccessLevel.AGENT_PROTOCOL,
                )
                and principal.is_user
            ):
                project_role = ctx.projects.role_for(project_id, principal.id)
            allowed, status_code, message = evaluate_access(
                principal,
                rule,
                project_id=project_id,
                project_role=project_role,
            )
            if not allowed:
                return JSONResponse({"error": message}, status_code=status_code)

        return await call_next(request)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        return secure(await call_next(request))

    @app.middleware("http")
    async def timed(request: Request, call_next):
        if not diag.active():
            return await call_next(request)
        started = time.monotonic()
        key = id(request.scope)
        diag.inflight[key] = (request.scope, started)
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            diag.inflight.pop(key, None)
            route = diag.route_of(request.scope)
            if request.scope.get("route") is None:
                matched_template = getattr(request.state, "route_template", "")
                if matched_template:
                    route = matched_template
            diag.request_done(
                request.method,
                route,
                status,
                time.monotonic() - started,
            )

    @app.exception_handler(TexBangError)
    async def domain_error(_request: Request, exc: TexBangError) -> Response:
        message = str(exc)
        return secure(JSONResponse({"detail": message, "error": message}, status_code=exc.status))

    @app.exception_handler(RequestValidationError)
    async def malformed(request: Request, exc: RequestValidationError) -> Response:
        first = (exc.errors() or [{}])[0]
        where = [part for part in (first.get("loc") or []) if isinstance(part, str)]
        field = where[-1] if where else "the request"
        said = first.get("msg") or "is not acceptable"
        return secure(JSONResponse({"error": f"{field}: {said}"}, status_code=422))

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> Response:
        reference = secrets.token_hex(4)
        log.error(
            "unhandled %s during %s %s [%s]",
            type(exc).__name__,
            request.method,
            request.url.path,
            reference,
        )
        return secure(
            JSONResponse(
                {
                    "error": "Something went wrong inside NextTex. The server's log has "
                    f"the details, under {reference}."
                },
                status_code=500,
            )
        )

    @app.websocket("/api/projects/{project_id}/sync/{doc_id:path}")
    async def sync_socket(websocket: WebSocket, project_id: str, doc_id: str):
        ws_path = f"/api/projects/{project_id}/sync/{doc_id}"
        principal, role = await authorise_websocket(
            websocket,
            ws_path,
            project_id=project_id,
        )
        if principal is None:
            return

        session = await open_ws_session(websocket, project_id)
        if session is None:
            return

        # Re-verify principal and role right after open_ws_session to eliminate
        # any TOCTOU window during session opening or close waits.
        principal, role = await authorise_websocket(
            websocket,
            ws_path,
            project_id=project_id,
        )
        if principal is None:
            return

        if principal.is_agent:
            read_only = not principal.can_agent_access(project_id, "write")
        else:
            read_only = not role_allows(role, "editor")

        def _still_authorized() -> bool:
            fresh = authorise_socket_principal(websocket)
            rule, _ = match_ws_rule(ws_path)
            fresh_role = user_project_role(fresh, project_id)
            ok, _, _ = evaluate_access(fresh, rule, project_id=project_id, project_role=fresh_role)
            if not ok or fresh is None:
                return False
            if not read_only:
                if fresh.is_agent:
                    return fresh.can_agent_access(project_id, "write")
                return role_allows(fresh_role, "editor")
            return True

        await session.sync.serve(
            websocket,
            doc_id,
            read_only=read_only,
            actor=principal.actor_dict(),
            principal_id=principal.id,
            session_id=principal.session_id,
            verify_access=_still_authorized,
        )
