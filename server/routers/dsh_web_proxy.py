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
import inspect
import logging
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from nexttex.harness.config_store import validate_slot_id
from nexttex.harness.dsh_web import DshWebError, DshWebInstance
from server import runtime as rt
from server.agent_helpers import user_auth_scope
from server.context import get_context
from server.deps import current_principal, read_bounded_body
from server.middleware import authorise_websocket
from server.revocation import close_ws_on_revoke, registered_revocation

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

_DSH_FILE_CSP = "default-src 'none'; sandbox; frame-ancestors 'self'"
_DSH_SVG_ASSET_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox; frame-ancestors 'self'"

_FILE_PREVIEW_SEGMENTS = frozenset({
    "raw",
    "download",
    "downloads",
    "attachment",
    "attachments",
    "file",
    "files",
    "blob",
    "preview",
})

_ACTIVE_DOC_SUFFIXES = frozenset({".html", ".htm", ".xhtml"})
_SVG_XML_SUFFIXES = frozenset({".svg", ".xml"})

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
    "x-content-type-options",
})

_PROXY_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]
_SAFE_RETRY_METHODS = frozenset({"GET", "HEAD"})
_WS_SUPPORTS_PROXY_KW: bool | None = None


def _ws_supports_proxy_kw(connect_fn: Any) -> bool:
    global _WS_SUPPORTS_PROXY_KW
    if _WS_SUPPORTS_PROXY_KW is None:
        try:
            _WS_SUPPORTS_PROXY_KW = "proxy" in inspect.signature(connect_fn).parameters
        except (TypeError, ValueError):
            _WS_SUPPORTS_PROXY_KW = False
    return _WS_SUPPORTS_PROXY_KW


def _dsh_web_prefix(project_id: str, slot_id: str = "") -> str:
    if slot_id:
        return f"/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}"
    return f"/api/projects/{project_id}/agent/dsh-web"


def _dsh_web_public_url(project_id: str, slot_id: str = "") -> str:
    path = f"{_dsh_web_prefix(project_id, slot_id)}/"
    origin = os.environ.get("TEXBANG_DSH_PUBLIC_ORIGIN", "").strip().rstrip("/")
    if origin and (origin.startswith("http://") or origin.startswith("https://")):
        return f"{origin}{path}"
    return path


def _require_registered_slot(user_scope: str, project_id: str, raw_slot_id: str) -> str:
    """Validate an explicit DSH slot id and confirm it belongs to an open window for this user."""
    try:
        clean = validate_slot_id(raw_slot_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not clean:
        raise HTTPException(400, "DSH slot id is required.")
    win = rt.AGENT_WINDOWS.get_window(user_scope, project_id, clean)
    if win is None or win.provider != "dsh" or win.dsh_slot != clean:
        raise HTTPException(404, "DSH agent window not found.")
    return clean


def _classify_subpath_csp(
    subpath: str,
    upstream_headers: Any,
) -> tuple[str, bool]:
    """Return `(csp, force_attachment)` for a proxied DSH WebUI subpath."""
    clean = subpath.lstrip("/")
    lower = clean.lower()
    segments = [seg for seg in lower.split("/") if seg]
    suffix = Path(lower).suffix if segments else ""

    disposition = str(upstream_headers.get("content-disposition") or "").lower()
    is_attachment = disposition.startswith("attachment")
    in_file_route = any(seg in _FILE_PREVIEW_SEGMENTS for seg in segments)
    is_spa_root = lower in ("", "index.html")

    if is_attachment or in_file_route:
        return _DSH_FILE_CSP, True
    if not is_spa_root and suffix in _ACTIVE_DOC_SUFFIXES:
        return _DSH_FILE_CSP, True
    if suffix in _SVG_XML_SUFFIXES:
        return _DSH_SVG_ASSET_CSP, False
    return _DSH_IFRAME_CSP, False


def _rewrite_location(value: str, *, prefix: str, port: int) -> str:
    if value.startswith("/") and not value.startswith("//"):
        return f"{prefix}{value}"
    loopback_base = f"http://127.0.0.1:{port}"
    if value == loopback_base:
        return f"{prefix}/"
    if value.startswith(f"{loopback_base}/"):
        return f"{prefix}{value[len(loopback_base):]}"
    return value


@dataclass(frozen=True)
class _DshContext:
    user_scope: str
    auth_home: Path | None
    project_root: Path
    state_dir: Path
    api_key: str
    base_url: str
    model: str


def _resolve_dsh_context(principal: Any, project_id: str) -> _DshContext:
    session = rt.session_for(project_id)
    user_scope, auth_home = user_auth_scope(principal, create=True)
    cfg = get_context().web_agent.resolve_harness_config(principal, "dsh", rt.SETTINGS)
    return _DshContext(
        user_scope=user_scope,
        auth_home=auth_home,
        project_root=session.project.root,
        state_dir=session.project.state_dir,
        api_key=cfg.api_key,
        base_url=cfg.base_url,
        model=cfg.model,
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
    port: int,
    subpath: str = "",
    slot_id: str = "",
) -> dict[str, str]:
    prefix = _dsh_web_prefix(project_id, slot_id)
    headers: dict[str, str] = {}
    has_disposition = False
    for key, value in upstream_headers.items():
        low = key.lower()
        if low in _STRIP_RESPONSE_HEADERS:
            continue
        if low == "location":
            value = _rewrite_location(value, prefix=prefix, port=port)
        elif low == "content-disposition":
            has_disposition = True
        headers[key] = value
    csp, force_attachment = _classify_subpath_csp(subpath, upstream_headers)
    if force_attachment and not has_disposition:
        headers["content-disposition"] = "attachment"
    elif force_attachment:
        # Ensure an upstream inline disposition on a file-preview route cannot execute inline.
        for k in list(headers):
            if k.lower() == "content-disposition" and not headers[k].lower().startswith("attachment"):
                headers[k] = "attachment"
    headers["x-content-type-options"] = "nosniff"
    headers["x-frame-options"] = "SAMEORIGIN"
    headers["content-security-policy"] = csp
    return headers


def build_dsh_web_router() -> APIRouter:
    router = APIRouter()
    _http_client: list[Any] = []

    async def _close_http_client() -> None:
        while _http_client:
            client = _http_client.pop()
            try:
                await client.aclose()
            except Exception:
                pass

    rt.register_shutdown_hook(_close_http_client)

    def _client():
        if not _http_client:
            import httpx

            _http_client.append(
                httpx.AsyncClient(
                    follow_redirects=False,
                    trust_env=False,
                    timeout=httpx.Timeout(connect=10.0, read=None, write=60.0, pool=10.0),
                )
            )
        return _http_client[0]

    async def _ensure_instance(
        dsh_ctx: _DshContext, project_id: str, *, slot_id: str = ""
    ) -> DshWebInstance:
        async with rt.AGENT_WINDOWS.process_slot(
            dsh_ctx.user_scope,
            incoming_project_id=project_id,
            incoming_dsh_slot=slot_id,
        ):
            return await rt.DSH_WEB.ensure_running(
                dsh_ctx.user_scope,
                project_id,
                project_root=dsh_ctx.project_root,
                state_dir=dsh_ctx.state_dir,
                auth_home=dsh_ctx.auth_home,
                api_key=dsh_ctx.api_key,
                base_url=dsh_ctx.base_url,
                model=dsh_ctx.model,
                slot_id=slot_id,
            )

    async def _proxy_http(
        request: Request, project_id: str, subpath: str, *, slot_id: str = ""
    ) -> Response:
        principal = current_principal(request)
        dsh_ctx = _resolve_dsh_context(principal, project_id)
        if slot_id:
            slot_id = _require_registered_slot(dsh_ctx.user_scope, project_id, slot_id)
        try:
            inst = await _ensure_instance(dsh_ctx, project_id, slot_id=slot_id)
        except DshWebError as exc:
            return _stamp_dsh_frame_headers(
                JSONResponse({"error": str(exc)}, status_code=exc.status_code)
            )

        body = await read_bounded_body(request, rt.MAX_BODY_BYTES)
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

        async def _restart_and_retry(failed_inst: DshWebInstance):
            await rt.DSH_WEB.restart(
                dsh_ctx.user_scope,
                project_id,
                slot_id=slot_id,
                expected_instance=failed_inst,
            )
            try:
                fresh_inst = await _ensure_instance(dsh_ctx, project_id, slot_id=slot_id)
                return fresh_inst, await _send(fresh_inst), None
            except (DshWebError, httpx.HTTPError) as exc:
                status = exc.status_code if isinstance(exc, DshWebError) else 502
                return failed_inst, None, _stamp_dsh_frame_headers(
                    JSONResponse({"error": str(exc)}, status_code=status)
                )

        try:
            upstream_resp = await _send(inst)
        except (httpx.ConnectError, httpx.RemoteProtocolError):
            # Process may have died right between health check and request; restart once
            # only if the stored instance is still the failed one.
            inst, upstream_resp, err_resp = await _restart_and_retry(inst)
            if err_resp is not None or upstream_resp is None:
                return err_resp or _stamp_dsh_frame_headers(
                    JSONResponse({"error": "DSH WebUI proxy error."}, status_code=502)
                )
        except httpx.HTTPError as exc:
            return _stamp_dsh_frame_headers(
                JSONResponse({"error": f"DSH WebUI proxy error: {exc}"}, status_code=502)
            )

        # If upstream rejected the cached cookie (401) on a safe idempotent method,
        # restart once (guarded by expected_instance) to mint a fresh cookie.
        if upstream_resp.status_code == 401 and request.method.upper() in _SAFE_RETRY_METHODS:
            await upstream_resp.aclose()
            inst, upstream_resp, err_resp = await _restart_and_retry(inst)
            if err_resp is not None or upstream_resp is None:
                return err_resp or _stamp_dsh_frame_headers(
                    JSONResponse({"error": "DSH WebUI proxy error."}, status_code=502)
                )

        rt.DSH_WEB.touch(dsh_ctx.user_scope, project_id, slot_id=slot_id)
        out_headers = _build_downstream_headers(
            upstream_resp.headers,
            project_id=project_id,
            port=inst.port,
            subpath=clean_sub,
            slot_id=slot_id,
        )
        media_type = upstream_resp.headers.get("content-type")

        closed_upstream = False

        async def _close_upstream() -> None:
            nonlocal closed_upstream
            if closed_upstream:
                return
            closed_upstream = True
            await upstream_resp.aclose()

        async def _iter_body():
            try:
                async for chunk in upstream_resp.aiter_bytes():
                    rt.DSH_WEB.touch(dsh_ctx.user_scope, project_id, slot_id=slot_id)
                    yield chunk
            except httpx.HTTPError:
                return
            finally:
                await _close_upstream()

        return StreamingResponse(
            _iter_body(),
            status_code=upstream_resp.status_code,
            headers=out_headers,
            media_type=media_type,
            background=BackgroundTask(_close_upstream),
        )

    @router.get("/api/projects/{project_id}/agent/dsh-web-status")
    async def dsh_web_status(project_id: str, request: Request):
        principal = current_principal(request)
        dsh_ctx = _resolve_dsh_context(principal, project_id)
        public_url = _dsh_web_public_url(project_id)
        try:
            inst = await _ensure_instance(dsh_ctx, project_id)
        except DshWebError as exc:
            return {
                "ready": False,
                "error": str(exc),
                "needsApiKey": exc.status_code == 400,
                "url": public_url,
            }
        return {
            "ready": True,
            "url": public_url,
            "sandboxed": inst.sandboxed,
        }

    @router.post("/api/projects/{project_id}/agent/dsh-web-restart")
    async def dsh_web_restart(project_id: str, request: Request):
        principal = current_principal(request)
        rt.session_for(project_id)
        user_scope, _ = user_auth_scope(principal, create=False)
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

    @router.get("/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}/status")
    async def dsh_web_slot_status(project_id: str, slot_id: str, request: Request):
        principal = current_principal(request)
        dsh_ctx = _resolve_dsh_context(principal, project_id)
        clean_slot = _require_registered_slot(dsh_ctx.user_scope, project_id, slot_id)
        public_url = _dsh_web_public_url(project_id, clean_slot)
        try:
            inst = await _ensure_instance(dsh_ctx, project_id, slot_id=clean_slot)
        except DshWebError as exc:
            return {
                "ready": False,
                "error": str(exc),
                "needsApiKey": exc.status_code == 400,
                "url": public_url,
            }
        return {
            "ready": True,
            "url": public_url,
            "sandboxed": inst.sandboxed,
        }

    @router.post("/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}/restart")
    async def dsh_web_slot_restart(project_id: str, slot_id: str, request: Request):
        principal = current_principal(request)
        rt.session_for(project_id)
        user_scope, _ = user_auth_scope(principal, create=False)
        clean_slot = _require_registered_slot(user_scope, project_id, slot_id)
        await rt.DSH_WEB.restart(user_scope, project_id, slot_id=clean_slot)
        return {"ok": True}

    @router.get("/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}")
    async def dsh_web_slot_redirect_slash(project_id: str, slot_id: str, request: Request):
        principal = current_principal(request)
        rt.session_for(project_id)
        user_scope, _ = user_auth_scope(principal, create=False)
        clean_slot = _require_registered_slot(user_scope, project_id, slot_id)
        target = f"/api/projects/{project_id}/agent/dsh-web-slots/{clean_slot}/"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        return _stamp_dsh_frame_headers(RedirectResponse(url=target, status_code=307))

    @router.api_route(
        "/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}/",
        methods=_PROXY_METHODS,
        include_in_schema=False,
    )
    async def dsh_web_slot_proxy_root(project_id: str, slot_id: str, request: Request):
        return await _proxy_http(request, project_id, "", slot_id=slot_id)

    @router.api_route(
        "/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}/{subpath:path}",
        methods=_PROXY_METHODS,
        include_in_schema=False,
    )
    async def dsh_web_slot_proxy_subpath(
        project_id: str, slot_id: str, subpath: str, request: Request
    ):
        return await _proxy_http(request, project_id, subpath, slot_id=slot_id)

    async def _proxy_ws(
        websocket: WebSocket, project_id: str, subpath: str, *, slot_id: str = ""
    ) -> None:
        ws_path = f"{_dsh_web_prefix(project_id, slot_id)}/{subpath}"
        principal, _ = await authorise_websocket(
            websocket,
            ws_path,
            project_id=project_id,
        )
        if principal is None:
            return

        await rt.wait_for_close(project_id)
        try:
            dsh_ctx = _resolve_dsh_context(principal, project_id)
            if slot_id:
                slot_id = _require_registered_slot(dsh_ctx.user_scope, project_id, slot_id)
        except HTTPException as exc:
            await websocket.close(code=1008 if exc.status_code in (400, 404) else 1011)
            return
        try:
            inst = await _ensure_instance(dsh_ctx, project_id, slot_id=slot_id)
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
            connect_kwargs: dict[str, Any] = {
                "additional_headers": {
                    "Cookie": inst.cookie_header,
                    "Host": f"127.0.0.1:{inst.port}",
                },
                "subprotocols": subprotocols or None,
                "max_size": None,
                "open_timeout": 15,
            }
            if _ws_supports_proxy_kw(websockets.connect):
                connect_kwargs["proxy"] = None
            upstream_cm = websockets.connect(upstream_ws_url, **connect_kwargs)
            upstream = await upstream_cm.__aenter__()
        except Exception as exc:
            log.warning("DSH WebUI upstream WS connect failed: %s", exc)
            await websocket.close(code=1011)
            return

        tasks: list[asyncio.Task[Any]] = []
        revoked = asyncio.Event()

        def _on_revoke() -> None:
            revoked.set()
            close_ws_on_revoke(websocket, *tasks)()

        try:
            # Register revocation BEFORE re-verifying against DB and accepting,
            # closing any TOCTOU window during slow upstream boot/handshake.
            with registered_revocation(
                principal,
                project_id=project_id,
                write_only=True,
                close_cb=_on_revoke,
            ):
                recheck, _ = await authorise_websocket(
                    websocket, ws_path, project_id=project_id
                )
                if recheck is None or revoked.is_set():
                    return

                await websocket.accept(subprotocol=upstream.subprotocol)
                if revoked.is_set():
                    return

                async def _client_to_upstream() -> None:
                    try:
                        while True:
                            msg = await websocket.receive()
                            msg_type = msg.get("type")
                            if msg_type == "websocket.disconnect":
                                break
                            rt.DSH_WEB.touch(dsh_ctx.user_scope, project_id, slot_id=slot_id)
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
                            rt.DSH_WEB.touch(dsh_ctx.user_scope, project_id, slot_id=slot_id)
                            if isinstance(payload, bytes):
                                await websocket.send_bytes(payload)
                            else:
                                await websocket.send_text(payload)
                    except Exception:
                        pass

                tasks.extend([
                    asyncio.create_task(_client_to_upstream()),
                    asyncio.create_task(_upstream_to_client()),
                ])
                if revoked.is_set():
                    for task in tasks:
                        task.cancel()
                done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, *done, return_exceptions=True)
        finally:
            try:
                await upstream_cm.__aexit__(None, None, None)
            except Exception:
                pass
            try:
                await websocket.close()
            except Exception:
                pass

    @router.websocket("/api/projects/{project_id}/agent/dsh-web/")
    async def dsh_web_proxy_ws_root(websocket: WebSocket, project_id: str):
        await _proxy_ws(websocket, project_id, "")

    @router.websocket("/api/projects/{project_id}/agent/dsh-web/{subpath:path}")
    async def dsh_web_proxy_ws(websocket: WebSocket, project_id: str, subpath: str):
        await _proxy_ws(websocket, project_id, subpath)

    @router.websocket("/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}/")
    async def dsh_web_slot_proxy_ws_root(websocket: WebSocket, project_id: str, slot_id: str):
        await _proxy_ws(websocket, project_id, "", slot_id=slot_id)

    @router.websocket("/api/projects/{project_id}/agent/dsh-web-slots/{slot_id}/{subpath:path}")
    async def dsh_web_slot_proxy_ws(
        websocket: WebSocket, project_id: str, slot_id: str, subpath: str
    ):
        await _proxy_ws(websocket, project_id, subpath, slot_id=slot_id)

    return router
