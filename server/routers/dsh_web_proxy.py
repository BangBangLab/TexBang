"""Authenticated HTTP & WebSocket reverse proxy for sandboxed native DSH WebUI.

All requests under `/api/projects/{project_id}/agent/dsh-web*` first pass
TexBang's session authentication, same-origin check, and `PROJECT_WRITE` ACL
in `server/middleware.py` and `server/acl.py`. This router then:

1. Resolves the calling user's own isolated DSH API key, base URL, model, and
   `auth_home` (never sharing credentials across users).
2. Lazily starts or reuses that `(user_scope, project_id)` sandboxed
   `dsh --profile web` instance via `rt.DSH_WEB` (max 16 concurrent projects
   per user, 24-hour idle reaper).
3. Strips TexBang's own session cookies and forwards the loopback request with
   the server-managed `dsh-auth-*` cookie so the embedded same-origin iframe
   (and standalone new tab) authenticate transparently with zero token URLs.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from nexttex.harness.dsh_web import DshWebError, DshWebInstance
from server import runtime as rt
from server.acl import evaluate_access, match_ws_rule
from server.context import get_context
from server.deps import current_principal
from server.middleware import authorise_socket_principal
from server.revocation import register_handle

log = logging.getLogger("nexttex.dsh_web_proxy")

_DSH_IFRAME_CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' 'wasm-unsafe-eval' blob:",
    "style-src 'self' 'unsafe-inline' blob:",
    "img-src 'self' data: blob: https:",
    "font-src 'self' data: blob:",
    "media-src 'self' data: blob:",
    "connect-src 'self' ws: wss: blob: data:",
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'self'",
])

_HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
})

_STRIP_REQUEST_HEADERS = _HOP_BY_HOP_HEADERS | frozenset({
    "host",
    "cookie",
    "authorization",
    "x-nexttex-token",
    "origin",
    "referer",
    "sec-fetch-site",
    "sec-fetch-mode",
    "sec-fetch-dest",
    "sec-fetch-user",
    "accept-encoding",
    "content-length",
})

_STRIP_RESPONSE_HEADERS = _HOP_BY_HOP_HEADERS | frozenset({
    "set-cookie",
    "content-length",
    "content-encoding",
    "x-frame-options",
    "content-security-policy",
})

_PROXY_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]


@dataclass(frozen=True)
class _DshContext:
    user_scope: str
    auth_home: Path | None
    project_root: Path
    state_dir: Path
    api_key: str
    base_url: str
    model: str


def _user_scope_and_home(principal: Any, *, create: bool = True) -> tuple[str, Path | None]:
    if principal is not None and getattr(principal, "is_user", False):
        auth_home = get_context().web_agent.user_auth_home(principal, create=create)
        return str(getattr(principal, "id", "host")), auth_home
    return "host", None


def _resolve_dsh_credentials(principal: Any) -> tuple[str, str, str]:
    """Return `(api_key, base_url, model)` exclusively for the calling user's DSH config."""
    ctx = get_context()
    effective = ctx.web_agent.resolve_llm_config(principal, rt.SETTINGS)
    if effective.provider == "dsh":
        return effective.api_key, effective.base_url, effective.model

    if principal is not None and getattr(principal, "is_user", False):
        raw_store = ctx.auth.get_user_llm_config(principal.id) or {}
        providers = raw_store.get("providers") if isinstance(raw_store, dict) else {}
        entry = providers.get("dsh") if isinstance(providers, dict) else {}
        if isinstance(entry, dict):
            return (
                str(entry.get("apiKey") or ""),
                str(entry.get("baseUrl") or ""),
                str(entry.get("model") or ""),
            )
        return "", "", ""

    host_cfg = (
        rt.SETTINGS.harness_configs.get("dsh")
        if isinstance(rt.SETTINGS.harness_configs, dict)
        else {}
    )
    if isinstance(host_cfg, dict):
        return (
            str(host_cfg.get("apiKey") or ""),
            str(host_cfg.get("baseUrl") or ""),
            str(host_cfg.get("model") or ""),
        )
    return "", "", ""


def _resolve_dsh_context(principal: Any, project_id: str) -> _DshContext:
    session = rt.session_for(project_id)
    user_scope, auth_home = _user_scope_and_home(principal, create=True)
    api_key, base_url, model = _resolve_dsh_credentials(principal)
    return _DshContext(
        user_scope=user_scope,
        auth_home=auth_home,
        project_root=session.project.root,
        state_dir=session.project.state_dir,
        api_key=api_key,
        base_url=base_url,
        model=model,
    )


def _stamp_dsh_frame_headers(response: Response) -> Response:
    response.headers["x-frame-options"] = "SAMEORIGIN"
    response.headers["content-security-policy"] = _DSH_IFRAME_CSP
    return response


def _build_upstream_headers(request: Request, inst: DshWebInstance) -> dict[str, str]:
    headers: dict[str, str] = {}
    for key, value in request.headers.items():
        if key.lower() in _STRIP_REQUEST_HEADERS:
            continue
        headers[key] = value
    headers["host"] = f"127.0.0.1:{inst.port}"
    headers["cookie"] = inst.cookie_header
    # Avoid double-compression or mismatched content-encoding headers across the loopback hop.
    headers["accept-encoding"] = "identity"
    return headers


def _build_downstream_headers(
    upstream_headers: Any,
    *,
    project_id: str,
) -> dict[str, str]:
    prefix = f"/api/projects/{project_id}/agent/dsh-web"
    headers: dict[str, str] = {}
    for key, value in upstream_headers.items():
        low = key.lower()
        if low in _STRIP_RESPONSE_HEADERS:
            continue
        if low == "location" and value.startswith("/") and not value.startswith("//"):
            value = f"{prefix}{value}"
        headers[key] = value
    headers["x-frame-options"] = "SAMEORIGIN"
    headers["content-security-policy"] = _DSH_IFRAME_CSP
    return headers


def build_dsh_web_router() -> APIRouter:
    router = APIRouter()
    _http_client: list[Any] = []

    def _client():
        if not _http_client:
            import httpx

            _http_client.append(
                httpx.AsyncClient(
                    follow_redirects=False,
                    timeout=httpx.Timeout(connect=10.0, read=None, write=60.0, pool=10.0),
                )
            )
        return _http_client[0]

    async def _ensure_instance(dsh_ctx: _DshContext, project_id: str) -> DshWebInstance:
        return await rt.DSH_WEB.ensure_running(
            dsh_ctx.user_scope,
            project_id,
            project_root=dsh_ctx.project_root,
            state_dir=dsh_ctx.state_dir,
            auth_home=dsh_ctx.auth_home,
            api_key=dsh_ctx.api_key,
            base_url=dsh_ctx.base_url,
            model=dsh_ctx.model,
        )

    async def _proxy_http(request: Request, project_id: str, subpath: str) -> Response:
        principal = current_principal(request)
        dsh_ctx = _resolve_dsh_context(principal, project_id)
        try:
            inst = await _ensure_instance(dsh_ctx, project_id)
        except DshWebError as exc:
            return _stamp_dsh_frame_headers(
                JSONResponse({"error": str(exc)}, status_code=exc.status_code)
            )

        body = await request.body()
        query = request.url.query
        clean_sub = subpath.lstrip("/")
        client = _client()

        async def _send(target_inst: DshWebInstance):
            upstream_url = f"{target_inst.base_url}/{clean_sub}"
            if query:
                upstream_url = f"{upstream_url}?{query}"
            req = client.build_request(
                request.method,
                upstream_url,
                headers=_build_upstream_headers(request, target_inst),
                content=body if body else None,
            )
            return await client.send(req, stream=True)

        import httpx

        try:
            upstream_resp = await _send(inst)
        except (httpx.ConnectError, httpx.RemoteProtocolError):
            # Process may have died right between health check and request; restart once.
            await rt.DSH_WEB.restart(dsh_ctx.user_scope, project_id)
            try:
                inst = await _ensure_instance(dsh_ctx, project_id)
                upstream_resp = await _send(inst)
            except (DshWebError, httpx.HTTPError) as exc:
                status = exc.status_code if isinstance(exc, DshWebError) else 502
                return _stamp_dsh_frame_headers(
                    JSONResponse({"error": str(exc)}, status_code=status)
                )
        except httpx.HTTPError as exc:
            return _stamp_dsh_frame_headers(
                JSONResponse({"error": f"DSH WebUI proxy error: {exc}"}, status_code=502)
            )

        # If upstream rejected the cached cookie (401), restart once to mint a fresh cookie.
        if upstream_resp.status_code == 401:
            await upstream_resp.aclose()
            await rt.DSH_WEB.restart(dsh_ctx.user_scope, project_id)
            try:
                inst = await _ensure_instance(dsh_ctx, project_id)
                upstream_resp = await _send(inst)
            except (DshWebError, httpx.HTTPError) as exc:
                status = exc.status_code if isinstance(exc, DshWebError) else 502
                return _stamp_dsh_frame_headers(
                    JSONResponse({"error": str(exc)}, status_code=status)
                )

        rt.DSH_WEB.touch(dsh_ctx.user_scope, project_id)
        out_headers = _build_downstream_headers(upstream_resp.headers, project_id=project_id)
        media_type = upstream_resp.headers.get("content-type")

        async def _iter_body():
            try:
                async for chunk in upstream_resp.aiter_bytes():
                    rt.DSH_WEB.touch(dsh_ctx.user_scope, project_id)
                    yield chunk
            except httpx.HTTPError:
                return

        return StreamingResponse(
            _iter_body(),
            status_code=upstream_resp.status_code,
            headers=out_headers,
            media_type=media_type,
            background=BackgroundTask(upstream_resp.aclose),
        )

    @router.get("/api/projects/{project_id}/agent/dsh-web-status")
    async def dsh_web_status(project_id: str, request: Request):
        principal = current_principal(request)
        dsh_ctx = _resolve_dsh_context(principal, project_id)
        try:
            inst = await _ensure_instance(dsh_ctx, project_id)
        except DshWebError as exc:
            return {
                "ready": False,
                "error": str(exc),
                "needsApiKey": exc.status_code == 400,
                "url": f"/api/projects/{project_id}/agent/dsh-web/",
            }
        return {
            "ready": True,
            "url": f"/api/projects/{project_id}/agent/dsh-web/",
            "sandboxed": inst.sandboxed,
        }

    @router.post("/api/projects/{project_id}/agent/dsh-web-restart")
    async def dsh_web_restart(project_id: str, request: Request):
        principal = current_principal(request)
        rt.session_for(project_id)
        user_scope, _ = _user_scope_and_home(principal, create=False)
        await rt.DSH_WEB.restart(user_scope, project_id)
        return {"ok": True}

    @router.get("/api/projects/{project_id}/agent/dsh-web")
    async def dsh_web_redirect_slash(project_id: str, request: Request):
        target = f"/api/projects/{project_id}/agent/dsh-web/"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        return _stamp_dsh_frame_headers(RedirectResponse(url=target, status_code=307))

    @router.api_route(
        "/api/projects/{project_id}/agent/dsh-web/",
        methods=_PROXY_METHODS,
        include_in_schema=False,
    )
    async def dsh_web_proxy_root(project_id: str, request: Request):
        return await _proxy_http(request, project_id, "")

    @router.api_route(
        "/api/projects/{project_id}/agent/dsh-web/{subpath:path}",
        methods=_PROXY_METHODS,
        include_in_schema=False,
    )
    async def dsh_web_proxy_subpath(project_id: str, subpath: str, request: Request):
        return await _proxy_http(request, project_id, subpath)

    @router.websocket("/api/projects/{project_id}/agent/dsh-web/{subpath:path}")
    async def dsh_web_proxy_ws(websocket: WebSocket, project_id: str, subpath: str):
        principal = authorise_socket_principal(websocket)
        rule, _ = match_ws_rule(f"/api/projects/{project_id}/agent/dsh-web/{subpath}")
        ctx = get_context()
        role = (
            ctx.projects.role_for(project_id, principal.id)
            if principal is not None and principal.is_user
            else None
        )
        allowed, _code, _msg = evaluate_access(
            principal, rule, project_id=project_id, project_role=role
        )
        if not allowed:
            await websocket.close(code=1008)
            return

        await rt.wait_for_close(project_id)
        try:
            dsh_ctx = _resolve_dsh_context(principal, project_id)
            inst = await _ensure_instance(dsh_ctx, project_id)
        except (HTTPException, DshWebError):
            await websocket.close(code=1011)
            return

        import websockets

        clean_sub = subpath.lstrip("/")
        query = websocket.url.query
        upstream_ws_url = f"ws://127.0.0.1:{inst.port}/{clean_sub}"
        if query:
            upstream_ws_url = f"{upstream_ws_url}?{query}"

        raw_proto = websocket.headers.get("sec-websocket-protocol", "")
        subprotocols = [p.strip() for p in raw_proto.split(",") if p.strip()]

        try:
            upstream_cm = websockets.connect(
                upstream_ws_url,
                additional_headers={
                    "Cookie": inst.cookie_header,
                    "Host": f"127.0.0.1:{inst.port}",
                },
                subprotocols=subprotocols or None,
                max_size=None,
                open_timeout=15,
            )
            upstream = await upstream_cm.__aenter__()
        except Exception as exc:
            log.warning("DSH WebUI upstream WS connect failed: %s", exc)
            await websocket.close(code=1011)
            return

        unregister = None
        try:
            await websocket.accept(subprotocol=upstream.subprotocol)

            async def _client_to_upstream() -> None:
                try:
                    while True:
                        msg = await websocket.receive()
                        msg_type = msg.get("type")
                        if msg_type == "websocket.disconnect":
                            break
                        rt.DSH_WEB.touch(dsh_ctx.user_scope, project_id)
                        if msg.get("text") is not None:
                            await upstream.send(msg["text"])
                        elif msg.get("bytes") is not None:
                            await upstream.send(msg["bytes"])
                except WebSocketDisconnect:
                    pass
                except Exception:
                    pass

            async def _upstream_to_client() -> None:
                try:
                    async for payload in upstream:
                        rt.DSH_WEB.touch(dsh_ctx.user_scope, project_id)
                        if isinstance(payload, bytes):
                            await websocket.send_bytes(payload)
                        else:
                            await websocket.send_text(payload)
                except Exception:
                    pass

            tasks = [
                asyncio.create_task(_client_to_upstream()),
                asyncio.create_task(_upstream_to_client()),
            ]

            async def _revoke_dsh_ws() -> None:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                try:
                    await websocket.close(code=1008)
                except Exception:
                    pass

            if principal is not None:
                unregister = register_handle(
                    principal.id,
                    project_id=project_id,
                    session_id=principal.session_id,
                    write_only=True,
                    close_cb=_revoke_dsh_ws,
                )

            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, *done, return_exceptions=True)
        finally:
            if unregister is not None:
                unregister()
            try:
                await upstream_cm.__aexit__(None, None, None)
            except Exception:
                pass
            try:
                await websocket.close()
            except Exception:
                pass

    return router
