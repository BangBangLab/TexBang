"""System instance info, contact settings, problem reports, client diagnostics, SSE, and SPA assets."""

from __future__ import annotations

import asyncio
import mimetypes
import os
import re
from pathlib import Path
from typing import Annotated, Optional

from fastapi import APIRouter, Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints

from nexttex import diag, gitrepo, references, report
from nexttex.project import instance_name
from nexttex.version import VERSION
from server import runtime as rt
from server.context import get_context
from server.deps import current_principal, project_access
from server.revocation import register_handle
from server.session import CLOSED

router = APIRouter()

@router.get("/api/settings/contact")
async def contact_get():
    """The address reference lookups name, and whether the environment
    set it, in which case the field is not the writer's to change."""
    address, from_environment = references.contact()
    return {"address": address, "fromEnvironment": from_environment}


@router.post("/api/settings/contact")
async def contact_set(address: str = Body("", embed=True)):
    """Set or clear the contact for reference lookups. Never filled in on
    the writer's behalf: Crossref and OpenAlex are told it, so it is the
    writer's to give."""
    address = address.strip()
    if address and (len(address) > 254 or not references.CONTACT_SHAPE.match(address)):
        raise HTTPException(400, "That is not an email address. Give one, or leave it empty.")
    rt.SETTINGS.contact_email = address
    rt.SETTINGS.save()
    references.set_contact(address)
    return await contact_get()




def _repo_slug() -> str:
    try:
        remote = gitrepo._run(rt.INSTALL_ROOT, "remote", "get-url", "origin").strip()
    except gitrepo.GitError:
        return "BangBangLab/TexBang"
    slug = re.sub(r"^git@github\.com:", "", remote)
    slug = re.sub(r"^(?:https?|ssh)://(?:[^@/]+@)?github\.com/", "", slug)
    slug = re.sub(r"\.git$", "", slug).strip("/")
    if slug == remote.strip("/") or slug.count("/") != 1:
        return "BangBangLab/TexBang"
    return slug


@router.get("/api/instance")
async def instance(request: Request):
    """Server identity and running commit metadata."""
    principal = current_principal(request)
    show_root = not get_context().auth.has_users() or bool(principal and principal.is_admin)
    return {
        "instance": instance_name(),
        "version": VERSION,
        "head": rt.HEAD_AT_BOOT,
        "diskHead": await asyncio.to_thread(rt.head_now),
        "boot": rt.BOOT,
        "supervised": bool(os.environ.get("INVOCATION_ID") or os.environ.get("XPC_SERVICE_NAME")),
        "root": str(rt.INSTALL_ROOT) if show_root else "",
    }


class ClientError(BaseModel):
    """One thing the interface saw go wrong, as the footer hands it over."""
    at: str = Field(default="", max_length=40)
    kind: str = Field(default="", max_length=32)
    message: str = Field(default="", max_length=report.MAX_MESSAGE)
    stack: str = Field(default="", max_length=4000)


class ReportRequest(BaseModel):
    errors: list[ClientError] = Field(default_factory=list,
                                      max_length=report.MAX_CLIENT_ERRORS)
    browser: str = Field(default="", max_length=300)


@router.post("/api/report")
async def report_problem(body: Optional[ReportRequest] = None):
    """The text for a bug report, and the issue page to paste it into.

    The interface sends what it saw (its last errors, which browser it is)
    and the server composes the whole thing, so that redaction happens in
    one place: a client error's message can quote `window.location`, and
    that carries the token.  Nothing here leaves the machine; the URL is
    handed back for the writer's own browser to open.

    Bounded by the model rather than by hand, so a page that had recorded
    a thousand errors is answered with a 422 that names the field.
    """
    client = (body or ReportRequest()).model_dump()

    def build() -> dict:
        text = report.compose(
            root=rt.INSTALL_ROOT, client=client, source="the projects screen",
            open_projects=len(rt.SESSIONS),
        )
        facts = report.facts_of(rt.INSTALL_ROOT)
        slug = _repo_slug()
        service = ("systemd" if os.environ.get("INVOCATION_ID")
                   else "launchd" if os.environ.get("XPC_SERVICE_NAME")
                   else "")
        return {
            "text": text,
            "newIssue": report.prefill(facts, slug, browser=client["browser"],
                                       service=service),
            "slug": slug,
        }

    return await asyncio.to_thread(build)


class SlowCall(BaseModel):
    """One API call the browser waited on for longer than it should have."""
    path: str = Field(default="", max_length=300)
    ms: int = Field(default=0, ge=0)
    status: int = Field(default=0, ge=0, le=999)


class LongFrame(BaseModel):
    """One cause of long frames in the page, summed since the last send."""
    cause: str = Field(default="", max_length=300)
    n: int = Field(default=0, ge=0)
    ms: int = Field(default=0, ge=0)
    max: int = Field(default=0, ge=0)


class ClientLog(BaseModel):
    """What a tab saw since it last said, as `frontend/src/errors.ts` sends it."""
    errors: list[ClientError] = Field(default_factory=list,
                                      max_length=report.MAX_CLIENT_ERRORS)
    slow: list[SlowCall] = Field(default_factory=list, max_length=report.MAX_CLIENT_ERRORS)
    long_tasks: int = Field(default=0, ge=0)
    long_task_max_ms: int = Field(default=0, ge=0)
    frames: list[LongFrame] = Field(default_factory=list, max_length=report.MAX_CLIENT_ERRORS)
    #: Harmless browser messages, counted rather than sent one by one.
    noise: dict[Annotated[str, StringConstraints(max_length=60)],
                Annotated[int, Field(ge=0)]] = Field(default_factory=dict, max_length=8)
    page: str = Field(default="", max_length=200)
    browser: str = Field(default="", max_length=300)


@router.post("/api/client-log", status_code=204)
async def client_log(body: ClientLog) -> Response:
    """The browser's errors and slow moments, into the diagnostics rt.log.

    Sent by the tab as they happen, a couple of seconds apart at most, and
    once more as the page goes away. Report a problem still sends the ring
    with the report; this is what makes the same errors visible to a
    review of the log without the writer having pressed anything. Bounded
    by the model, and redacted by `diag.event` like everything else there.
    """
    for entry in body.errors:
        diag.event("client", error_kind=entry.kind, message=entry.message,
                   stack="\n".join(entry.stack.splitlines()[:report.MAX_STACK_LINES]),
                   seen_at=entry.at, page=body.page, browser=body.browser)
    if body.slow or body.long_tasks or body.frames:
        diag.event("client-perf", page=body.page, long_tasks=body.long_tasks,
                   long_task_max_ms=body.long_task_max_ms,
                   slow=[call.model_dump() for call in body.slow],
                   frames=[frame.model_dump() for frame in body.frames])
    if body.noise:
        diag.event("client-noise", page=body.page, counts=body.noise)
    return Response(status_code=204)




# ---------------------------------------------------------------------------
# The event stream


@router.get("/api/projects/{project_id}/events")
async def events(project_id: str, request: Request):
    session = rt.session_for(project_id)
    subscriber_principal = current_principal(request)

    async def stream():
        import json as _json
        # Subscribed here rather than in the route above, so that nothing
        # can be queued before the snapshots are taken. A subscription made
        # in the handler is live from that moment, while the generator's
        # body does not run until the response starts streaming, and under
        # load that gap is long enough for an event to land in the queue:
        # the snapshot then went out first and the older event after it,
        # leaving the browser holding a state one transition out of date.
        # `compile_state` recovers from that at the next build; sharing
        # does not, because nothing republishes it. Subscribing and
        # snapshotting in that order, with no await between them, leaves no
        # window at all. It also means a request that is dropped before its
        # body is read leaves no queue behind.
        queue = session.events.subscribe()

        def _force_close_sse() -> None:
            while True:
                try:
                    queue.put_nowait(CLOSED)
                    return
                except asyncio.QueueFull:
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return

        unregister = (
            register_handle(
                subscriber_principal.id,
                project_id=project_id,
                session_id=subscriber_principal.session_id,
                write_only=False,
                close_cb=_force_close_sse,
            )
            if subscriber_principal is not None
            else None
        )
        try:
            yield "retry: 2000\n\n"
            # The first frame is what this connection missed. `compile_start`
            # goes to whoever is subscribed at that instant and is not kept,
            # so a tab that opens a project and builds in the same breath
            # misses its own build starting, and a stream that dropped
            # during a build comes back with the strip still saying
            # Compiling. Both are answered by beginning with the state
            # rather than only with the news.
            yield f"data: {_json.dumps(session.compile_snapshot())}\n\n"
            # And the same for sharing, which has exactly the same shape of
            # fault: `collab_peers` is published on a transition and the
            # browser has no way to ask, so a tab that connected a moment
            # late, or reloaded a project that was already shared, showed
            # the People drawer with no invite on a project with members.
            # And scripts, for the same reason as builds: a run's
            # `script_done` that went out while this stream was away left
            # the tab saying Running (Q-034).
            yield f"data: {_json.dumps(session.scripts.snapshot())}\n\n"
            initial = {"type": "project_access", **project_access(subscriber_principal, project_id)}
            yield f"data: {_json.dumps(initial)}\n\n"
            while True:
                if await request.is_disconnected():
                    return
                event = await rt.next_or_stop(queue, 15)
                if event is rt.STOPPED:
                    # The server is stopping; the tab reconnects to the
                    # next one, as it does after any restart.
                    return
                if event is None:
                    # A comment frame keeps intermediaries from closing an
                    # idle stream, and tells us when the client has gone.
                    yield ": keepalive\n\n"
                    continue
                if event is CLOSED:
                    # The server gave up on this subscriber because it
                    # had stopped reading.  Ending the response is what
                    # makes EventSource reconnect and re-read state; the
                    # alternative is keepalives on a queue nothing
                    # writes to, which looks alive and is not.
                    return
                if isinstance(event, dict) and event.get("_private_for"):
                    private_owner = str(event.get("_private_for"))
                    allowed_private = (
                        subscriber_principal is not None
                        and subscriber_principal.is_user
                        and subscriber_principal.id == private_owner
                    )
                    if not allowed_private:
                        continue
                    event = {k: v for k, v in event.items() if k != "_private_for"}
                if event.get("type") in ("members_changed", "project_access"):
                    event = {**event, **project_access(subscriber_principal, project_id)}
                yield f"data: {_json.dumps(event)}\n\n"
        finally:
            if unregister is not None:
                unregister()
            session.events.unsubscribe(queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )



# content hash, the extension.
HASHED_ASSET = re.compile(r"-[A-Za-z0-9_-]{8}\.[a-z0-9]+$")


class PrecompressedStatic(StaticFiles):
    """Static files, with the compressed copy served when one exists.

    Compression is not free, and doing it per request is the wrong trade
    for this app.  Starlette's GZipMiddleware compresses on every response:
    measured on the real bundle that is about 38 ms of CPU before the first
    byte moves, which over loopback took the file from 1.9 ms to 40 ms.
    Somebody running NextTex on the machine they are sitting at would have
    paid twenty times the latency for a saving their link did not need.

    So `npm run build` writes `.br` and `.gz` beside each asset and this
    hands over whichever one the browser asked for.  The bytes are already
    small, serving them costs a file read, and the ratio is better than
    anything worth computing per request: brotli at quality 11 gets the
    bundle to 202 kB where gzip on the fly managed 236 kB.

    `Vary: Accept-Encoding` is essential rather than decorative: without it
    a cache between the browser and here can hand a brotli body to a client
    that never asked for one.

    A file whose name carries the build's content hash is marked immutable.
    The name changes whenever a byte does, so a browser that has it never
    needs to ask again; it used to ask for every chunk on every reload and
    be told 304, one round trip per chunk for an answer that could not
    change. `index.html` is not served from here and keeps asking.
    """

    async def get_response(self, path: str, scope):
        response = await self._encoded(path, scope)
        if response.status_code == 200 and HASHED_ASSET.search(path):
            response.headers["cache-control"] = "public, max-age=31536000, immutable"
        # KaTeX is loaded by the agent's published pages, whose sandbox
        # gives them an origin of their own, and a font is fetched with
        # CORS: without this header every KaTeX font was refused and the
        # maths fell back to the system's serif.
        if path.startswith("katex/"):
            response.headers["access-control-allow-origin"] = "*"
        return response

    async def _encoded(self, path: str, scope):
        request = Request(scope)
        accepted = request.headers.get("accept-encoding", "")
        for suffix, encoding in ((".br", "br"), (".gz", "gzip")):
            if encoding not in accepted:
                continue
            try:
                full = Path(self.directory) / f"{path}{suffix}"  # type: ignore[arg-type]
                if not full.is_file():
                    continue
            except (OSError, ValueError):
                continue
            response = await super().get_response(f"{path}{suffix}", scope)
            if response.status_code != 200:
                continue
            # The type is the type of what it decompresses to, not of the
            # envelope: a browser handed `application/gzip` would download
            # the file rather than run it.
            kind, _ = mimetypes.guess_type(path)
            response.headers["content-type"] = kind or "application/octet-stream"
            response.headers["content-encoding"] = encoding
            response.headers["vary"] = "Accept-Encoding"
            return response
        response = await super().get_response(path, scope)
        response.headers["vary"] = "Accept-Encoding"
        return response



def build_system_router() -> APIRouter:
    return router


def mount_frontend(app: FastAPI) -> None:
    """Mount precompressed Vite assets and the SPA fallback last."""
    if rt.FRONTEND.is_dir():
        app.mount(
            "/assets",
            PrecompressedStatic(directory=rt.FRONTEND / "assets"),
            name="assets",
        )

        @app.get("/{path:path}")
        async def spa(path: str):
            if path.startswith("api/"):
                raise HTTPException(404, "no such route")
            index = rt.FRONTEND / "index.html"
            if not index.exists():
                return HTMLResponse("<h1>TexBang</h1><p>The frontend is not built.</p>")
            return FileResponse(index)
    else:
        @app.get("/")
        async def unbuilt():
            return HTMLResponse(
                "<h1>TexBang</h1><p>The frontend has not been built yet. "
                "Run <code>npm ci &amp;&amp; npm run build</code> in "
                "<code>frontend/</code>.</p>"
            )
