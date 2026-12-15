"""Shared application runtime state, lifecycle, watcher, reaper, and file helpers.

Centralizes all live server state (`SESSIONS`, `CLOSING`, `SETTINGS`,
`REGISTRY`, `SSH_PROJECTS`, `STOPPING`, `LIBRARY_JOBS`, file watcher, idle
reaper, and project/session helpers) so every domain router under
`server/routers/` depends on `AppRuntime` rather than globals in `server/main.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
from pathlib import Path
import secrets
import time
from contextlib import asynccontextmanager
from typing import Any, Callable

from fastapi import FastAPI, HTTPException

from nexttex import deps as tex_deps, diag, gitrepo, references, sshpaths, venues
from nexttex.atomic import NotAFile, read_text, write_atomically
from nexttex.config import Settings, ensure_tex_on_path, missing_tools
from nexttex.harness.dsh_web import DshWebManager
from nexttex.harness.pty_manager import PtySessionManager
from nexttex.history import now_ms
from nexttex.library import Scan
from nexttex.project import (
    CONTROL_DIRS,
    IGNORED_DIRS,
    PathRefused,
    Project,
    ProjectConfig,
    Registry,
    ignored_directory,
    is_control_path,
    is_ours,
    kind_of_file,
    under_ignored_directory,
)
from nexttex.symbols import walk_project
from server.agent_windows import AgentWindowRegistry
from server.context import get_context
from server.project_writes import MAX_TEXT_BYTES, project_write_lock
from server.events import spawn
from server.session import DocumentState, ProjectSession
from server.ssh_projects import SSHProjects
from texbang.models import Principal

log = logging.getLogger("nexttex.server")

COOKIE = "nexttex_token"
FRONTEND = Path(__file__).resolve().parent.parent / "frontend" / "dist"

CLOSE_WAIT_SECONDS = 3.0
BLANK_SETTLE = 0.3
SESSION_IDLE_TIMEOUT = 30 * 60
COLLECT_EVERY = 60 * 60

MAX_BODY_BYTES = 512 * 1024 * 1024
MAX_UPLOAD_BYTES = 256 * 1024 * 1024
MAX_UPLOAD_TOTAL = MAX_BODY_BYTES
MAX_UPLOAD_FILES = 200
MAX_LOG_BYTES = 2 * 1024 * 1024


class _Stopping:
    """Loop-independent shutdown signal shared across tests and uvicorn shutdown."""

    def __init__(self) -> None:
        self._set = False
        self._waiters: set[asyncio.Future] = set()

    def is_set(self) -> bool:
        return self._set

    def set(self) -> None:
        self._set = True
        for waiter in list(self._waiters):
            waiter.get_loop().call_soon_threadsafe(
                lambda w=waiter: w.done() or w.set_result(None)
            )

    def clear(self) -> None:
        self._set = False

    async def wait(self) -> None:
        if self._set:
            return
        waiter = asyncio.get_running_loop().create_future()
        self._waiters.add(waiter)
        try:
            await waiter
        finally:
            self._waiters.discard(waiter)


STOPPING = _Stopping()
STOPPED = object()

SESSIONS: dict[str, ProjectSession] = {}
CLOSING: dict[str, asyncio.Event] = {}
LIBRARY_JOBS: dict[str, Scan] = {}
WATCH_RESTART: list[asyncio.Event] = []
WATCH_WAKE: asyncio.Event | None = None
_WATCHER_COMPLAINED = False

SETTINGS = Settings.load()
REGISTRY = Registry()
SSH_PROJECTS = SSHProjects(lambda: REGISTRY, lambda project_id: SESSIONS.get(project_id))
DSH_WEB = DshWebManager()
PTY_SESSIONS = PtySessionManager()
AGENT_WINDOWS = AgentWindowRegistry(pty_sessions=PTY_SESSIONS, dsh_web=DSH_WEB)
GIT_SSH_SERVER = None
references.set_contact(SETTINGS.contact_email)

INSTALL_ROOT = Path(
    os.environ.get("NEXTTEX_INSTALL_ROOT") or Path(__file__).resolve().parent.parent
)
BOOT = secrets.token_hex(8)

_LISTENERS = 0
_BACKGROUND: list[asyncio.Task] = []
_SHUTDOWN_HOOKS: list[Callable[[], Any]] = []


def register_shutdown_hook(hook: Callable[[], Any]) -> None:
    """Register an async cleanup callback invoked during server lifespan shutdown."""
    if hook not in _SHUTDOWN_HOOKS:
        _SHUTDOWN_HOOKS.append(hook)

diag.gauges.update({
    "sessions": lambda: len(SESSIONS),
    "event_streams": lambda: sum(s.events.watchers for s in SESSIONS.values()),
    "sync_sockets": lambda: sum(
        len(room) for s in SESSIONS.values() for room in s.sync.rooms.values()
    ),
    "agents_busy": lambda: sum(1 for s in SESSIONS.values() if s.any_agent_busy()),
})


def head_now() -> str:
    """The git commit the working tree is currently on."""
    try:
        return gitrepo._run(INSTALL_ROOT, "rev-parse", "--short", "HEAD").strip()
    except gitrepo.GitError:
        return ""


HEAD_AT_BOOT = head_now()


async def next_or_stop(queue: asyncio.Queue, timeout: float):
    """Return the queue's next item, None on timeout, or STOPPED during shutdown."""
    if STOPPING.is_set():
        return STOPPED
    getting = asyncio.ensure_future(queue.get())
    stopping = asyncio.ensure_future(STOPPING.wait())
    try:
        await asyncio.wait(
            {getting, stopping}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        stopping.cancel()
        if not getting.done():
            getting.cancel()
    if getting.done() and not getting.cancelled():
        return getting.result()
    return STOPPED if STOPPING.is_set() else None


async def close_session(project_id: str, session) -> None:
    """Take a session down with nothing able to replace it halfway."""
    over = CLOSING.setdefault(project_id, asyncio.Event())
    scan = LIBRARY_JOBS.pop(project_id, None)
    if scan is not None:
        scan.stop()
    try:
        await session.close()
    finally:
        SESSIONS.pop(project_id, None)
        if CLOSING.get(project_id) is over:
            del CLOSING[project_id]
        over.set()


async def wait_for_close(project_id: str) -> None:
    """Wait up to CLOSE_WAIT_SECONDS for an in-flight session close to finish."""
    over = CLOSING.get(project_id)
    if over is None:
        return
    try:
        await asyncio.wait_for(over.wait(), CLOSE_WAIT_SECONDS)
    except asyncio.TimeoutError:
        pass


async def ingest_on_loop(session, relative: str, text: str) -> None:
    """Fold text into a shared document on the event loop."""
    session.collab.ingest(relative, text)


def open_session(project: Project, quiet: bool = False) -> ProjectSession:
    """Build a ProjectSession and register it in SESSIONS."""
    effective_llm = get_context().web_agent.resolve_llm_config(None, SETTINGS)
    session = ProjectSession(
        project,
        model=effective_llm.model or SETTINGS.model,
        provider=effective_llm.provider,
        api_key=effective_llm.api_key,
        base_url=effective_llm.base_url,
        auth_mode=effective_llm.auth_mode,
        settings=lambda: SETTINGS,
        run_remote=lambda cmd: asyncio.to_thread(
            get_context().web_agent.run_remote_ssh_command, project.id, cmd
        ),
        remote_allowed=lambda: bool(
            get_context().web_agent.remote_exec_status(project.id).get("allowed")
        ),
    )
    session.quiet = quiet
    SESSIONS[project.id] = session
    SSH_PROJECTS.start(project.id, project.root)
    session.start_agent_pump()

    async def lost() -> None:
        if SESSIONS.get(project.id) is session:
            await close_session(project.id, session)
            restart_watch()

    session.on_root_lost = lost
    session.on_renamed = lambda name: REGISTRY.rename(project.root, name)
    session.on_activity = lambda: REGISTRY.touch(project.root)
    restart_watch()
    return session


def session_for(project_id: str, quiet: bool = False) -> ProjectSession:
    """Return the active ProjectSession for `project_id`, opening it on demand."""
    if project_id in CLOSING:
        raise HTTPException(503, "That project is closing; try again in a moment.")
    session = SESSIONS.get(project_id)
    if session is not None:
        session.touched = time.monotonic()
        if not quiet:
            session.wake()
        return session
    project = REGISTRY.find(project_id)
    if project is None:
        raise HTTPException(404, "unknown project")
    return open_session(project, quiet=quiet)


def tag(text: str | None) -> str:
    if text is None:
        return ""
    return hashlib.blake2b(text.encode("utf-8"), digest_size=8).hexdigest()


def size_label(count: int) -> str:
    if count >= 1 << 20:
        return f"{count / (1 << 20):.0f} MB"
    if count >= 1 << 10:
        return f"{count / (1 << 10):.0f} kB"
    return f"{count} bytes"


def ingest(session: ProjectSession, target: Path, text: str) -> None:
    """Fold a disk write into the shared CRDT document without discarding the write on error."""
    try:
        session.collab.ingest(session.project.relative(target), text)
    except Exception:
        log.warning(
            "could not fold %s into the shared document",
            target.name,
            exc_info=True,
        )


def safe_resolve(session: ProjectSession, relative: str) -> Path:
    try:
        return session.project.resolve(relative)
    except PermissionError:
        raise HTTPException(403, "path is outside the project")
    except (OSError, ValueError):
        raise HTTPException(400, "bad path")


TEX_DOCUMENT_SUFFIXES = frozenset({".tex", ".ltx"})


def safe_resolve_user_path(
    session: ProjectSession,
    relative: str,
    *,
    for_write: bool = False,
) -> Path:
    """Resolve a user-supplied project path while enforcing control-path fences.

    Write operations delegate to `Project.resolve_for_write()` (blocking `.git`,
    `.nexttex`, `.claude`, `.agents`, `latexmkrc`, `Makefile`, `.envrc`, etc.).
    Read operations delegate to `Project.resolve_for_read()` (blocking `.git`,
    `.nexttex`, `.claude`, `.agents` anywhere in the path) so secrets, private
    transcripts, and git credentials cannot be read or downloaded.
    """
    resolver = session.project.resolve_for_write if for_write else session.project.resolve_for_read
    try:
        return resolver(relative)
    except PathRefused as exc:
        raise HTTPException(403, str(exc)) from exc
    except PermissionError:
        raise HTTPException(403, "path is outside the project")
    except (OSError, ValueError):
        raise HTTPException(400, "bad path")


def resolve_tex_document(
    session: ProjectSession,
    document_name: str,
    *,
    require_standalone: bool = False,
    standalone_status: int = 400,
    standalone_detail: str | None = None,
    not_found_detail: str = "no such document",
    empty_status: int | None = None,
    empty_detail: str = "Name a TeX root document.",
) -> tuple[Path, str]:
    """Resolve a project-relative `.tex`/`.ltx` document with control-dir fencing."""
    if not isinstance(document_name, str) or not document_name:
        if empty_status is not None:
            raise HTTPException(empty_status, empty_detail)
        state = document(session)
        return state.paths.main, state.path
    state = session.documents.get(document_name)
    if state is not None:
        return state.paths.main, state.path
    target = safe_resolve_user_path(session, document_name, for_write=False)
    if not target.is_file() or target.suffix.lower() not in TEX_DOCUMENT_SUFFIXES:
        raise HTTPException(404, not_found_detail)
    relative = session.project.relative(target)
    if require_standalone and relative not in session.documents:
        text = read_text(target)
        if not tex_deps.is_standalone(text or ""):
            detail = standalone_detail or (
                f"{document_name} cannot be built by itself; it has no "
                "\\documentclass and \\begin{document} of its own"
            )
            raise HTTPException(standalone_status, detail)
    return target, relative


def safe_rel(session: ProjectSession, relative: str) -> tuple[Path, str]:
    target = safe_resolve(session, relative)
    try:
        return target, session.project.relative(target)
    except (OSError, ValueError):
        raise HTTPException(400, "bad path")


def safe_rel_user_path(
    session: ProjectSession,
    relative: str,
    *,
    for_write: bool = False,
) -> tuple[Path, str]:
    target = safe_resolve_user_path(session, relative, for_write=for_write)
    try:
        return target, session.project.relative(target)
    except (OSError, ValueError):
        raise HTTPException(400, "bad path")


def document(session: ProjectSession, name: str = "", *, pinned: bool = False) -> DocumentState:
    if pinned and name:
        state = session.documents.get(name)
        if state is None or not state.paths.main.is_file():
            raise HTTPException(404, "This document is no longer being previewed.")
        return state
    try:
        return session.document_for(name or None)
    except LookupError as error:
        raise HTTPException(404, str(error))


async def save_text(
    session: ProjectSession,
    target: Path,
    text: str,
    *,
    source: str = "",
    why: str = "",
    principal: Principal | None = None,
    expected_text: str | None = None,
) -> str | None:
    """Write one text file atomically, record history, fold into CRDT, and notify compiler."""
    async with project_write_lock(session.project.id):
        # Flush pending debounced CRDT projections first so they cannot fire
        # mid-save and overwrite the newly written file or diverge from CRDT.
        session.collab.flush()
        previous = await asyncio.to_thread(read_text, target)
        if expected_text is not None and previous != expected_text:
            raise HTTPException(409, "The file changed before the suggestion could be applied.")
        try:
            await asyncio.to_thread(write_atomically, target, text)
        except NotAFile as error:
            raise HTTPException(400, str(error))
        except OSError as error:
            raise HTTPException(500, f"could not save: {error}")
        session.mark_written(target)
        peer = None
        who = None
        by = "you"
        agent = None
        if principal is not None and principal.is_user:
            peer = principal.id
            who = principal.display_name
            if not source:
                source = f"user:{principal.id}"
        elif principal is not None and principal.is_agent:
            by = "claude"
            peer = principal.id
            who = principal.display_name
            agent = principal.display_name
            if not source:
                source = f"agent:{principal.id}"
        await asyncio.to_thread(
            session.record_version,
            target,
            text,
            by=by,
            previous=previous,
            source=source,
            why=why,
            peer=peer,
            who=who,
            agent=agent,
        )
        ingest(session, target, text)
        await asyncio.to_thread(session.note_edit, target, text, previous)
        return previous


def comments_for(session: ProjectSession, principal: Principal | None = None):
    from server.annotations import Threads

    return Threads(session, principal)


def ensure_project_in_db(project_id: str) -> None:
    """Ensure a project registered on disk is also present in SQLite."""
    ctx = get_context()
    if ctx.projects.get_project(project_id) is not None:
        return
    root = REGISTRY.path_for(project_id)
    if root is None:
        raise HTTPException(404, "unknown project")
    ctx.projects.ensure_registered(project_id, root)


def publish_members_changed(project_id: str) -> None:
    session = SESSIONS.get(project_id)
    if session is not None:
        spawn(
            session.events.publish({"type": "members_changed"}),
            "announce lab members changed",
        )


def copy_tree_skips():
    """Filter used by `shutil.copytree` when duplicating a folder or project."""

    def skip(directory: str, names: list[str]) -> set[str]:
        here = Path(directory)
        left: set[str] = set()
        for name in names:
            path = here / name
            if path.is_symlink() or is_ours(name):
                left.add(name)
            elif name.endswith((".nexttex-tmp", ".part")):
                left.add(name)
            elif path.is_dir() and ignored_directory(path):
                left.add(name)
        return left

    return skip


def project_settings_payload(session: ProjectSession) -> dict:
    return session.settings_payload()


def template_scaffolds(name: str) -> bool:
    """Return whether the named template wants blank project scaffolding."""
    template = venues.get(name)
    return template.scaffold if template else True


async def live_project_texts(session: ProjectSession) -> dict[str, str]:
    """Read project text files with live CRDT buffers overlaid on top of disk."""
    live = session.collab.open_texts()
    texts = await asyncio.to_thread(project_texts, session)
    texts.update({path: body for path, body in live.items() if path in texts})
    return texts


async def sync_and_publish_instructions(session: ProjectSession):
    """Flush CRDT edits, regenerate managed instruction blocks, ingest, and publish."""
    from nexttex.harness.workspace_sync import sync_project_instructions

    async with project_write_lock(session.project.id):
        session.collab.flush()
        result = await asyncio.to_thread(
            sync_project_instructions, session.project.root, session.context
        )
        if result.changed_files:
            for rel_changed in result.changed_files:
                target = session.project.root / rel_changed
                session.mark_written(target)
                if target.is_file():
                    txt = read_text(target)
                    if txt is not None:
                        ingest(session, target, txt)
                else:
                    session.collab.ingest(rel_changed, None, gone=True)
    if result.changed_files:
        await session.events.publish({
            "type": "files_changed",
            "paths": list(result.changed_files),
            "origin": "",
            "structural": result.structural,
        })
    return result


def project_texts(session: ProjectSession) -> dict[str, str]:
    """Read every project text file on disk within MAX_TEXT_BYTES."""
    texts: dict[str, str] = {}
    project = session.project
    for path in walk_project(project.root, build_dir=project.build_dir):
        if path.is_symlink() or kind_of_file(path) != "text" or is_ours(path.name):
            continue
        try:
            if path.stat().st_size > MAX_TEXT_BYTES:
                continue
        except OSError:
            continue
        try:
            relative = project.relative(path)
        except ValueError:
            continue
        if is_control_path(relative):
            continue
        body = read_text(path)
        if body is not None:
            texts[relative] = body
    return texts


def attachment_header(filename: str) -> str:
    """Build a Content-Disposition attachment header safe for ASCII and UTF-8 names."""
    from urllib.parse import quote

    quoted = quote(filename)
    if quoted != filename:
        return f"attachment; filename*=utf-8''{quoted}"
    return f'attachment; filename="{filename}"'


async def whole_pdf(pdf: Path, stat: os.stat_result) -> bytes | None:
    """Read a complete PDF file into memory, returning None if a build is mid-write."""
    data = await asyncio.to_thread(pdf.read_bytes)
    try:
        after = pdf.stat()
    except OSError:
        return None
    if (
        after.st_mtime_ns != stat.st_mtime_ns
        or after.st_size != stat.st_size
        or len(data) != stat.st_size
        or not data.rstrip().endswith(b"%%EOF")
    ):
        return None
    return data


# ---------------------------------------------------------------------------
# Background tasks: file watcher, idle reaper, agent warm-up, lifespan


async def warm_the_agent() -> None:
    if SETTINGS.provider not in ("claude", ""):
        return

    def load() -> None:
        try:
            import nexttex.agent  # noqa: F401
        except Exception:
            pass

    try:
        await asyncio.get_running_loop().run_in_executor(None, load)
    except Exception:
        pass


def _read_empty_over_text(session: ProjectSession, paths: set[str]) -> bool:
    collab = session.collab
    for relative in paths:
        file_id = collab.file_id_for(relative)
        if file_id is None or not collab.last_projected.get(file_id):
            continue
        try:
            path = session.project.resolve(relative)
            if path.is_file() and path.stat().st_size == 0:
                return True
        except (OSError, ValueError, PermissionError):
            continue
    return False


def _folders_in_tick(session: ProjectSession, paths: set[str]) -> set[str]:
    collab = session.collab
    went: list[tuple[str, dict[str, str]]] = []
    came: list[str] = []
    for relative in paths:
        try:
            target = session.project.resolve(relative)
        except (PermissionError, OSError, ValueError):
            continue
        if target.is_dir():
            came.append(relative)
        elif not target.exists():
            inside = collab.live_under(relative)
            if inside:
                went.append((relative, inside))
    if not went and not came:
        return paths
    out = set(paths)
    on_disk = {new: collab.files_under(new) for new in came}
    claimed: set[str] = set()
    for old, inside in went:
        out.discard(old)
        matches = [
            new
            for new in came
            if new not in claimed
            and on_disk[new]
            and set(inside) <= on_disk[new]
            and not collab.live_under(new)
        ]
        if len(matches) != 1:
            out |= {f"{old}/{rest}" for rest in inside}
            continue
        new = matches[0]
        claimed.add(new)
        collab.rename(old, new)
        session.history.note_move(old, new)
        session.note_moved(old, new)
    for new in came:
        out.discard(new)
        known = collab.live_under(new)
        out |= {f"{new}/{rest}" for rest in on_disk[new] if rest not in known}
    return out


async def fold_tick(session: ProjectSession, paths: set[str]) -> None:
    """Fold one watcher tick's outside changes into CRDT documents, history, and builds."""
    stamp = f"outside:{now_ms()}"
    collab = session.collab
    paths = _folders_in_tick(session, paths)
    if _read_empty_over_text(session, paths):
        await asyncio.sleep(BLANK_SETTLE)
    changed: list[tuple[Path, str, str | None, bool]] = []
    edited: list[tuple[Path, str | None, str | None]] = []
    with collab.live_outside_edits(stamp):
        for relative in paths:
            try:
                path = session.project.resolve(relative)
                here = path.exists()
                text = read_text(path) if here else None
                before = None
                was_open = False
                if text is not None:
                    file_id = collab.file_id_for(relative)
                    if file_id is not None:
                        was_open = file_id in collab.texts
                        body = collab.body(file_id)
                        before = str(body) if body is not None else None
                folded = collab.ingest(relative, text, gone=not here)
                if text is not None:
                    changed.append((path, text, before if folded else None, folded))
                if here and (folded or not was_open or text is None):
                    edited.append((path, text, before if folded else None))
            except (OSError, ValueError):
                continue
    if any(p.startswith("prompts/") for p in paths):
        from nexttex.harness.workspace_sync import sync_project_commands

        await asyncio.to_thread(sync_project_commands, session.project.root)
    if edited:
        for path, text, before in edited:
            try:
                written_at = path.stat().st_mtime
            except OSError:
                written_at = None
            session.note_edit(path, text, before, written_at)
        session.schedule_compile()
    if not changed:
        return

    def record() -> None:
        for path, text, before, folded in changed:
            relative = session.project.relative(path)
            known = bool(session.history.versions(relative))
            if not folded and known:
                continue
            session.record_version(
                path,
                text,
                by="outside",
                op="edit" if (before is not None or known) else "create",
                previous=before,
                why="changed outside NextTex",
                source=stamp,
            )

    await asyncio.to_thread(record)


def restart_watch() -> None:
    """Wake the file watcher so it picks up a newly opened or closed project."""
    while WATCH_RESTART:
        WATCH_RESTART.pop().set()
    if WATCH_WAKE is not None:
        WATCH_WAKE.set()


async def adopt_what_appeared(sessions) -> None:
    """Fold files that appeared or changed before the file watcher started."""
    for session in sessions:
        try:
            collab = session.collab
            known = set(collab.files)
            collab.adopt()
            paths: set[str] = set()
            for file_id in set(collab.files) - known:
                record = collab.files.get(file_id)
                if record is not None and not record.get("trashed"):
                    paths.add(str(record.get("path") or ""))
            for relative in collab.open_texts():
                file_id = collab.file_id_for(relative)
                if file_id is None:
                    continue
                try:
                    on_disk = read_text(session.project.resolve(relative))
                except (OSError, ValueError):
                    continue
                if on_disk is not None and on_disk != collab.last_projected.get(file_id):
                    paths.add(relative)
            paths.discard("")
            if not paths:
                continue
            await fold_tick(session, paths)
            await session.events.publish({"type": "files_changed", "paths": sorted(paths)})
        except Exception:
            log.warning(
                "could not fold what appeared in %s",
                session.project.root,
                exc_info=True,
            )


async def watch_projects() -> None:
    """Watch all open project directories for external writes."""
    from watchfiles import awatch

    global WATCH_WAKE, _WATCHER_COMPLAINED
    WATCH_WAKE = asyncio.Event()
    while True:
        roots = []
        watched = []
        for session in list(SESSIONS.values()):
            root = Path(session.project.root)
            if root.is_dir():
                roots.append(root)
                watched.append(session)
            else:
                session.note_root_lost()
        if not roots:
            WATCH_WAKE.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(WATCH_WAKE.wait(), 1.0)
            continue
        stop = asyncio.Event()
        WATCH_RESTART.append(stop)
        await adopt_what_appeared(watched)
        try:
            async for changes in awatch(
                *roots, step=120, debounce=300, recursive=True, stop_event=stop
            ):
                touched: dict[str, set[str]] = {}
                context_touched: set[str] = set()
                for _change, raw in changes:
                    path = Path(raw)
                    for session in SESSIONS.values():
                        root = session.project.root
                        if path == root:
                            if not root.is_dir():
                                session.note_root_lost()
                            continue
                        if root not in path.parents:
                            continue
                        rel = path.relative_to(root)
                        rel_posix = rel.as_posix()
                        if rel_posix in (
                            ".nexttex/context/style.md",
                            ".nexttex/context/voice.md",
                        ):
                            context_touched.add(session.project.id)
                            continue
                        if rel.parts and rel.parts[0] in {
                            session.project.config.build_dir,
                            ".nexttex",
                            ".git",
                        }:
                            continue
                        if under_ignored_directory(root, rel):
                            continue
                        if is_ours(path.name) or path.suffix in {
                            ".nexttex-tmp",
                            ".part",
                            ".swp",
                        }:
                            continue
                        if ".tmp." in path.name or path.name.endswith("~"):
                            continue
                        if session.is_own_write(path):
                            continue
                        touched.setdefault(session.project.id, set()).add(rel_posix)
                for project_id in context_touched:
                    session = SESSIONS.get(project_id)
                    if not session:
                        continue
                    try:
                        await sync_and_publish_instructions(session)
                        await session.events.publish({"type": "context_changed"})
                    except Exception:
                        log.warning(
                            "could not sync context summaries for %s",
                            project_id,
                            exc_info=True,
                        )
                for project_id, paths in touched.items():
                    session = SESSIONS.get(project_id)
                    if not session:
                        continue
                    async with project_write_lock(project_id):
                        await fold_tick(session, paths)
                    await session.events.publish(
                        {"type": "files_changed", "paths": sorted(paths)}
                    )
        except (asyncio.CancelledError, GeneratorExit):
            raise
        except Exception:
            if not _WATCHER_COMPLAINED:
                _WATCHER_COMPLAINED = True
                log.warning(
                    "the file watcher stopped and is retrying every second; "
                    "changes made outside NextTex may not appear",
                    exc_info=True,
                )
            await asyncio.sleep(1.0)
        finally:
            if stop in WATCH_RESTART:
                WATCH_RESTART.remove(stop)


async def reap_once() -> None:
    """Run one pass of idle session eviction and history garbage collection."""
    for project_id, session in list(SESSIONS.items()):
        try:
            if not Path(session.project.root).is_dir():
                session.note_root_lost()
                continue
            if (
                not session.in_use()
                and time.monotonic() - session.touched > SESSION_IDLE_TIMEOUT
            ):
                if SESSIONS.get(project_id) is session:
                    await close_session(project_id, session)
                    await asyncio.to_thread(session.history.collect)
                    restart_watch()
                continue
            await session.reap_idle_agent()
            if time.monotonic() - session.collected_at > COLLECT_EVERY:
                session.collected_at = time.monotonic()
                await asyncio.to_thread(session.history.collect)
        except Exception:
            log.warning(
                "could not reap the idle session for %s",
                session.project.id,
                exc_info=True,
            )
    try:
        await AGENT_WINDOWS.reap_idle()
    except Exception:
        log.warning("could not reap idle coding agent instances", exc_info=True)


async def reap_idle() -> None:
    while True:
        await asyncio.sleep(60)
        await reap_once()


def git_ssh_config() -> tuple[str, int, str, int]:
    """Read deployment-time Git-over-SSH bind host, TCP port, public host, and public port overrides."""
    raw_port = os.environ.get("TEXBANG_SSH_PORT", "").strip()
    port = 0
    if raw_port:
        try:
            port = int(raw_port)
        except ValueError:
            log.warning("Invalid TEXBANG_SSH_PORT=%r; Git-over-SSH disabled.", raw_port)
            port = 0
    if port < 0 or port > 65535:
        log.warning("Out-of-range TEXBANG_SSH_PORT=%d; Git-over-SSH disabled.", port)
        port = 0
    bind_host = os.environ.get("TEXBANG_SSH_HOST", "").strip() or "0.0.0.0"
    public_host = os.environ.get("TEXBANG_SSH_PUBLIC_HOST", "").strip()
    raw_pub_port = os.environ.get("TEXBANG_SSH_PUBLIC_PORT", "").strip()
    public_port = 0
    if raw_pub_port:
        try:
            parsed_pub = int(raw_pub_port)
            if 1 <= parsed_pub <= 65535:
                public_port = parsed_pub
        except ValueError:
            pass
    return bind_host, port, public_host, public_port


def git_ssh_status() -> dict:
    """Return runtime status of the isolated Git-over-SSH server for the UI."""
    _bind_host, configured_port, public_host, public_port = git_ssh_config()
    if GIT_SSH_SERVER is not None:
        return {
            "enabled": True,
            "publicHost": public_host,
            "port": public_port or GIT_SSH_SERVER.port,
            "username": "texbang",
            "hostKeyFingerprint": GIT_SSH_SERVER.host_key_fingerprint,
        }
    return {
        "enabled": False,
        "publicHost": public_host,
        "port": public_port or configured_port or 2222,
        "username": "texbang",
        "hostKeyFingerprint": "",
    }


async def _start_background() -> None:
    global GIT_SSH_SERVER
    tex = ensure_tex_on_path()
    print(f"  LaTeX      {tex or 'NOT FOUND, so compiling will fail'}")
    for item in missing_tools():
        print(f"  missing    {item}")
    _BACKGROUND.append(asyncio.create_task(watch_projects()))
    _BACKGROUND.append(asyncio.create_task(reap_idle()))
    SSH_PROJECTS.resume()
    bind_host, ssh_port, public_host, _public_port = git_ssh_config()
    if ssh_port > 0:
        from server.git_ssh_server import GitSshServer
        from server.git_ssh_sync import GitSyncContext

        loop = asyncio.get_running_loop()
        srv = GitSshServer(
            bind_host, ssh_port, loop=loop,
            sync=GitSyncContext(SESSIONS.get, REGISTRY.touch, INSTALL_ROOT),
        )
        try:
            srv.start()
            GIT_SSH_SERVER = srv
            shown_host = public_host or bind_host
            print(f"  Git SSH    ssh://texbang@{shown_host}:{srv.port} ({srv.host_key_fingerprint})")
        except OSError as exc:
            log.error("Could not start Git-over-SSH server on %s:%d: %s", bind_host, ssh_port, exc)
    _BACKGROUND.append(asyncio.create_task(warm_the_agent()))


async def _stop_background() -> None:
    global GIT_SSH_SERVER
    if GIT_SSH_SERVER is not None:
        srv, GIT_SSH_SERVER = GIT_SSH_SERVER, None
        await asyncio.to_thread(srv.stop)
    while _BACKGROUND:
        _BACKGROUND.pop().cancel()
    for session in list(SESSIONS.values()):
        await session.close()
    await AGENT_WINDOWS.shutdown()
    await SSH_PROJECTS.close()
    for hook in list(_SHUTDOWN_HOOKS):
        try:
            res = hook()
            if asyncio.iscoroutine(res):
                await res
        except Exception:
            log.debug("Shutdown hook error", exc_info=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _LISTENERS
    _LISTENERS += 1
    if _LISTENERS == 1:
        await _start_background()
    try:
        yield
    finally:
        _LISTENERS -= 1
        if _LISTENERS == 0:
            await _stop_background()


class AppRuntime:
    """Structured dependency facade exposing shared server state and operations to routers."""

    @property
    def sessions(self) -> dict[str, ProjectSession]:
        return SESSIONS

    @property
    def closing(self) -> dict[str, asyncio.Event]:
        return CLOSING

    @property
    def settings(self) -> Settings:
        return SETTINGS

    @property
    def registry(self) -> Registry:
        return REGISTRY

    @property
    def ssh_projects(self) -> SSHProjects:
        return SSH_PROJECTS

    @property
    def dsh_web(self) -> DshWebManager:
        return DSH_WEB

    @property
    def pty_sessions(self) -> PtySessionManager:
        return PTY_SESSIONS

    @property
    def agent_windows(self) -> AgentWindowRegistry:
        return AGENT_WINDOWS

    @property
    def library_jobs(self) -> dict[str, Scan]:
        return LIBRARY_JOBS

    @property
    def stopping(self) -> _Stopping:
        return STOPPING

    @property
    def install_root(self) -> Path:
        return INSTALL_ROOT

    @property
    def boot(self) -> str:
        return BOOT

    @property
    def head_at_boot(self) -> str:
        return HEAD_AT_BOOT

    @property
    def cookie(self) -> str:
        return COOKIE

    @property
    def frontend(self) -> Path:
        return FRONTEND

    def head_now(self) -> str:
        return head_now()

    def session_for(self, project_id: str, quiet: bool = False) -> ProjectSession:
        return session_for(project_id, quiet=quiet)

    async def close_session(self, project_id: str, session: ProjectSession) -> None:
        await close_session(project_id, session)

    async def wait_for_close(self, project_id: str) -> None:
        await wait_for_close(project_id)

    def safe_resolve(self, session: ProjectSession, relative: str) -> Path:
        return safe_resolve(session, relative)

    def safe_rel(self, session: ProjectSession, relative: str) -> tuple[Path, str]:
        return safe_rel(session, relative)

    def document(self, session: ProjectSession, name: str = "", *, pinned: bool = False) -> DocumentState:
        return document(session, name, pinned=pinned)

    async def save_text(
        self,
        session: ProjectSession,
        target: Path,
        text: str,
        *,
        source: str = "",
        why: str = "",
        principal: Principal | None = None,
    ) -> str | None:
        return await save_text(session, target, text, source=source, why=why, principal=principal)

    def ingest(self, session: ProjectSession, target: Path, text: str) -> None:
        ingest(session, target, text)

    async def ingest_on_loop(self, session: ProjectSession, relative: str, text: str) -> None:
        await ingest_on_loop(session, relative, text)

    def comments_for(self, session: ProjectSession, principal: Principal | None = None):
        return comments_for(session, principal)

    def ensure_project_in_db(self, project_id: str) -> None:
        ensure_project_in_db(project_id)

    async def live_project_texts(self, session: ProjectSession) -> dict[str, str]:
        return await live_project_texts(session)

    async def sync_and_publish_instructions(self, session: ProjectSession):
        return await sync_and_publish_instructions(session)

    def publish_members_changed(self, project_id: str) -> None:
        publish_members_changed(project_id)

    def restart_watch(self) -> None:
        restart_watch()

    def tag(self, text: str | None) -> str:
        return tag(text)

    def size_label(self, count: int) -> str:
        return size_label(count)

    def copy_tree_skips(self) -> Callable[[str, list[str]], set[str]]:
        return copy_tree_skips()

    def project_settings(self, session: ProjectSession) -> dict:
        return project_settings_payload(session)

    async def next_or_stop(self, queue: asyncio.Queue, timeout: float):
        return await next_or_stop(queue, timeout)


runtime = AppRuntime()
