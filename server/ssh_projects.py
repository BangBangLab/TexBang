"""SSH project browser, saved workspace lifecycle and background synchronization."""

from __future__ import annotations

import asyncio
import logging
import posixpath
import secrets
import stat
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Body, HTTPException, Request, Response
from fastapi.responses import FileResponse

from nexttex import sshpaths
from server import ssh_client
from server.context import get_context
from server.deps import current_principal
from server.ssh_sync import Changed, Mirror, import_project, read_json, safe_absolute, safe_name
from texbang.ssh_service import SshConfigError, connect_isolated_sftp

log = logging.getLogger(__name__)
POLL = 3.0
BROWSER_TTL = 600


def reason(error):
    if isinstance(error, ssh_client.SSHError):
        return str(error)
    if isinstance(error, PermissionError):
        return "Permission denied for this SFTP directory or file."
    if isinstance(error, FileNotFoundError):
        return "The selected directory or file is unavailable."
    if isinstance(error, (EOFError, ConnectionError, TimeoutError)):
        return "SSH connection interrupted. Your local project remains available."
    return "The SFTP operation failed. Check the connection and access to the project directory."


def listing(sftp, path, home):
    canonical = safe_absolute(sftp.normalize(path or home))
    folders = []
    for item in sftp.listdir_attr(canonical):
        if not safe_name(item.filename):
            raise ssh_client.SSHError("The SFTP server returned an invalid folder name.")
        if stat.S_ISDIR(item.st_mode):
            folders.append({"name": item.filename, "path": posixpath.join(canonical, item.filename)})
    folders.sort(key=lambda f: f["name"].casefold())
    return {"path": canonical, "parent": posixpath.dirname(canonical) if canonical != "/" else None,
            "home": home, "folders": folders}


@dataclass
class Browser:
    alias: str
    sftp: object
    home: str
    owner_id: str = ""
    host_id: str | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    timer: asyncio.TimerHandle | None = None


class Worker:
    """Serialize periodic sync, explicit retries and conflict choices for one project."""

    def __init__(self, project_id, directory, session):
        self.id = project_id
        self.session = session
        self.mirror = Mirror(directory)
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.stopped = False
        self.urgent = True
        self.client = None
        self.next_attempt = 0.0
        self.delay = 2.0
        self.latest = self.mirror.status(self.id, "syncing", 0)
        self.task = asyncio.create_task(self.run(), name="ssh-project-" + project_id)

    def flush(self):
        if opened := self.session(self.id):
            opened.collab.flush()  # pycrdt documents belong to the server's event-loop thread.

    def retry(self):
        self.urgent = True
        self.next_attempt = 0
        self.wake.set()
        self.latest = dict(self.latest, state="syncing")
        return self.latest

    async def connected(self):
        if self.client is None:
            resolved = get_context().ssh.resolve_project_target(self.id)
            if resolved is not None:
                target, _remote_path, _allow_exec = resolved
                client = await asyncio.to_thread(connect_isolated_sftp, target)
            else:
                client = await asyncio.to_thread(ssh_client.connect, self.mirror.origin["alias"])
            try:
                await asyncio.to_thread(self.mirror.attach, client)
            except BaseException:
                await asyncio.to_thread(client.close)
                raise
            self.client = client

    async def disconnect(self):
        if self.client:
            client, self.client = self.client, None
            self.mirror.remote = None
            with suppress(Exception):
                await asyncio.to_thread(client.close)

    async def step(self):
        await asyncio.to_thread(self.mirror.recover_local)
        self.flush()
        urgent, self.urgent = self.urgent, False
        pending = await asyncio.to_thread(self.mirror.pending)
        if time.monotonic() < self.next_attempt and not urgent:
            self.latest = self.mirror.status(self.id, "offline", pending, self.latest.get("message", ""))
            return
        try:
            await self.connected()
            await asyncio.to_thread(self.mirror.sync, force=urgent)
        except Changed as error:
            # The next pass must bypass whole-second SFTP mtime caches.
            self.mirror.audit_at = 0
            self.latest = self.mirror.status(self.id, "syncing", pending, str(error))
            return
        except Exception as error:
            await self.disconnect()
            self.next_attempt = time.monotonic() + self.delay
            self.delay = min(30.0, self.delay * 2)
            self.latest = self.mirror.status(self.id, "offline", pending, reason(error))
            return
        self.delay = 2.0
        self.next_attempt = 0
        count = await asyncio.to_thread(self.mirror.pending)
        state = "conflict" if self.mirror.conflicts else ("syncing" if count else "synced")
        self.latest = self.mirror.status(self.id, state, count)

    async def run(self):
        try:
            while not self.stopped:
                self.wake.clear()
                async with self.lock:
                    if self.stopped:
                        break
                    try:
                        await self.step()
                    except Exception as error:
                        self.latest = dict(self.latest, state="offline", message=reason(error))
                        log.warning("SSH project %s could not scan its working copy", self.id, exc_info=True)
                if not self.stopped:
                    with suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(self.wake.wait(), POLL)
        finally:
            await self.disconnect()

    async def stop(self):
        self.stopped = True
        self.wake.set()
        await self.task

    async def resolve(self, record, choose):
        async with self.lock:
            try:
                self.flush()
                await self.connected()
                archive = await asyncio.to_thread(self.mirror.resolve, record, choose)
                count = await asyncio.to_thread(self.mirror.pending)
                state = "conflict" if self.mirror.conflicts else ("syncing" if count else "synced")
                self.latest = self.mirror.status(self.id, state, count)
                self.wake.set()
                return {**self.latest, "preservedPath": archive}
            except Changed as error:
                self.retry()
                raise HTTPException(409, str(error)) from error
            except Exception as error:
                await self.disconnect()
                self.retry()
                raise HTTPException(503, reason(error)) from error


class SSHProjects:
    def __init__(self, registry, session):
        self.registry = registry
        self.session = session
        self.browsers = {}
        self.workers = {}

    def start(self, project_id, root):
        directory = sshpaths.container(root)
        if directory and project_id not in self.workers:
            self.workers[project_id] = Worker(project_id, directory, self.session)
        return self.workers.get(project_id)

    def resume(self):
        registry = self.registry()
        for row in registry.list():
            if row.get("source", {}).get("kind") == "ssh" and not row["missing"] and row["state"] == "active":
                self.start(row["id"], Path(row["path"]))

    def worker(self, project_id):
        if project_id not in self.workers:
            path = self.registry().path_for(project_id)
            if not path or not sshpaths.origin(path):
                raise HTTPException(404, "Unknown SSH project.")
            self.start(project_id, path)
        return self.workers[project_id]

    async def forget(self, project_id):
        if worker := self.workers.pop(project_id, None):
            await worker.stop()

    def wake(self, project_id):
        """Immediately wake the SSH sync worker after a local or Agent edit."""
        if worker := self.workers.get(project_id):
            worker.urgent = True
            worker.wake.set()

    def browser(self, connection_id, owner_id: str = ""):
        browser = self.browsers.get(connection_id)
        if not browser:
            raise HTTPException(410, "SSH directory browser expired. Reconnect to browse.")
        if browser.owner_id and owner_id and browser.owner_id != owner_id:
            raise HTTPException(403, "This SSH browser session belongs to another user.")
        if browser.timer:
            browser.timer.cancel()
        browser.timer = asyncio.get_running_loop().call_later(
            BROWSER_TTL, lambda: asyncio.create_task(self.close_browser(connection_id)))
        return browser

    async def close_browser(self, connection_id):
        browser = self.browsers.pop(connection_id, None)
        if browser:
            if browser.timer:
                browser.timer.cancel()
            async with browser.lock:
                await asyncio.to_thread(browser.sftp.close)

    async def close(self):
        await asyncio.gather(*(self.forget(key) for key in list(self.workers)),
                             *(self.close_browser(key) for key in list(self.browsers)))

    def routes(self):
        router = APIRouter()

        @router.get("/api/ssh/hosts")
        async def hosts(request: Request):
            principal = current_principal(request)
            if principal is not None and principal.is_user:
                found = get_context().ssh.list_hosts(principal.id)
                return {"hosts": [h.to_dict() for h in found], "isolated": True}
            try:
                return {"hosts": [{"alias": alias} for alias in await asyncio.to_thread(ssh_client.aliases)]}
            except ssh_client.SSHError as error:
                raise HTTPException(400, str(error)) from error

        @router.post("/api/ssh/connections")
        async def connect(request: Request, alias: str = Body(..., embed=True)):
            principal = current_principal(request)
            owner_id = principal.id if (principal and principal.is_user) else ""
            host_id: str | None = None
            try:
                if principal is not None and principal.is_user:
                    target = get_context().ssh.resolve_target(principal.id, alias=alias)
                    host_id = target.host_id
                    client = await asyncio.to_thread(connect_isolated_sftp, target)
                else:
                    if alias not in await asyncio.to_thread(ssh_client.aliases):
                        raise HTTPException(400, "Select a host alias from the server SSH configuration.")
                    client = await asyncio.to_thread(ssh_client.connect, alias)
                try:
                    home = safe_absolute(await asyncio.to_thread(client.normalize, "."))
                except BaseException:
                    await asyncio.to_thread(client.close)
                    raise
            except SshConfigError as error:
                raise HTTPException(error.status, str(error)) from error
            except HTTPException:
                raise
            except Exception as error:
                raise HTTPException(502, reason(error)) from error
            key = secrets.token_urlsafe(24)
            self.browsers[key] = Browser(alias, client, home, owner_id=owner_id, host_id=host_id)
            self.browser(key, owner_id=owner_id)
            return {"connectionId": key, "home": home}

        @router.get("/api/ssh/connections/{key}/folders")
        async def folders(request: Request, key: str, path: str = ""):
            principal = current_principal(request)
            owner_id = principal.id if (principal and principal.is_user) else ""
            browser = self.browser(key, owner_id=owner_id)
            async with browser.lock:
                try:
                    return await asyncio.to_thread(listing, browser.sftp, path, browser.home)
                except Exception as error:
                    raise HTTPException(400, reason(error)) from error

        @router.delete("/api/ssh/connections/{key}", status_code=204)
        async def disconnect(request: Request, key: str):
            principal = current_principal(request)
            owner_id = principal.id if (principal and principal.is_user) else ""
            if key in self.browsers:
                self.browser(key, owner_id=owner_id)
            await self.close_browser(key)
            return Response(status_code=204)

        @router.post("/api/projects/ssh")
        async def add(request: Request, connectionId: str = Body(...), path: str = Body(...)):
            principal = current_principal(request)
            owner_id = principal.id if (principal and principal.is_user) else ""
            browser = self.browser(connectionId, owner_id=owner_id)
            remote_dir = path or browser.home
            async with browser.lock:
                try:
                    root = await asyncio.to_thread(import_project, browser.sftp, browser.alias, remote_dir)
                except Exception as error:
                    raise HTTPException(400, reason(error)) from error
            project = self.registry().add(root)
            ctx = get_context()
            ctx.projects.register_project(
                project.id,
                project.config.name or project.root.name,
                project.root,
                owner_id=owner_id or None,
                source_kind="ssh",
            )
            if owner_id and browser.host_id:
                ctx.ssh.bind_project(project.id, owner_id, browser.host_id, remote_dir)
            self.start(project.id, root)
            return {**project.as_dict(), "myRole": "owner"}

        @router.get("/api/projects/{project_id}/ssh-sync")
        async def status(project_id: str):
            return self.worker(project_id).latest

        @router.post("/api/projects/{project_id}/ssh-sync/retry")
        async def retry(project_id: str):
            return self.worker(project_id).retry()

        @router.post("/api/projects/{project_id}/ssh-sync/conflicts/{record}/resolve")
        async def resolve(project_id: str, record: str, choose: Literal["local", "remote"] = Body(..., embed=True)):
            return await self.worker(project_id).resolve(record, choose)

        @router.get("/api/projects/{project_id}/ssh-sync/conflicts/{record}/{side}")
        async def download(project_id: str, record: str, side: Literal["local", "remote"]):
            worker = self.worker(project_id)
            if len(record) != 32 or any(ch not in "0123456789abcdef" for ch in record):
                raise HTTPException(404, "Unknown conflict.")
            archive = worker.mirror.directory / "conflicts" / record
            file = archive / side
            if not file.is_file():
                raise HTTPException(404, "There is no file for this version.")
            name = posixpath.basename(read_json(archive / "record.json")["path"])
            return FileResponse(file, filename=name, media_type="application/octet-stream",
                                headers={"Cache-Control": "no-store"})

        return router
