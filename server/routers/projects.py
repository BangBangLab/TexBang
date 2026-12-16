"""Unified projects router: CRUD, lifecycle, open, browse, and lab member sharing."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import re
import shutil
import zipfile

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile

from nexttex import arrive, gitrepo, sshpaths, venues, webbuild
from nexttex.atomic import unique_name
from nexttex.library import MAX_PDFS as LIBRARY_MAX, walk as library_walk
from nexttex.project import PROJECT_STATES, ProjectConfig, id_for
from server import pdf_splits, runtime as rt
from server.context import get_context
from server.deps import (
    can_manage_project,
    client_ip,
    current_principal,
    project_access,
    require_principal,
    require_user,
    user_project_role,
)
from server.revocation import revoke_principal
from texbang.project_service import unique_managed_dir

BLANK_DOCUMENT = """\\documentclass[12pt]{article}

\\begin{document}

\\end{document}
"""

PROJECT_NAME_LIMIT = 80
template_scaffolds = rt.template_scaffolds


async def _member_role_changed(project_id: str, user_id: str, role: str) -> None:
    """Keep the open sockets and the per-subscriber access snapshot in sync."""
    rt.publish_members_changed(project_id)
    if role == "viewer":
        await revoke_principal(user_id, project_id=project_id, downgrade_to_readonly=True)
        return
    session = rt.SESSIONS.get(project_id)
    if session is not None:
        session.sync.update_actor_readonly(user_id, False)


def build_projects_router() -> APIRouter:
    router = APIRouter()

    # --- Project list & creation ------------------------------------------

    @router.get("/api/projects")
    async def list_projects(request: Request):
        projects = rt.REGISTRY.list()
        for entry in projects:
            entry["shared"] = False
            entry["shareId"] = ""
            entry["removed"] = False
            entry["people"] = 0
        principal = current_principal(request)
        if principal is not None:
            projects = get_context().projects.filter_and_enrich_projects(principal, projects)
        visible_ids = {str(p.get("id") or "") for p in projects}
        return {
            "projects": projects,
            "open": [pid for pid in rt.SESSIONS if pid in visible_ids],
            "watched": [
                pid for pid, s in rt.SESSIONS.items() if s.events.watchers and pid in visible_ids
            ],
            "home": str(Path.home()) if (principal is None or principal.is_admin) else "",
        }

    @router.post("/api/projects")
    async def add_project(request: Request, path: str = Body(..., embed=True)):
        try:
            resolved = Path(path).expanduser().resolve()
        except (OSError, ValueError):
            raise HTTPException(400, f"no such directory: {path}")
        if not resolved.is_dir():
            raise HTTPException(400, f"no such directory: {path}")
        principal = current_principal(request)
        owner_id = principal.id if (principal and principal.is_user) else None
        get_context().projects.check_path_access_conflict(
            resolved,
            owner_id=owner_id,
            managed_root=webbuild.managed_root(),
        )
        try:
            project = rt.REGISTRY.add(resolved)
        except FileNotFoundError:
            raise HTTPException(400, f"no such directory: {path}")
        get_context().projects.register_project(
            project.id,
            project.config.name or project.root.name,
            project.root,
            owner_id=owner_id,
            source_kind="local",
        )
        return project.as_dict()

    @router.post("/api/projects/create")
    async def create_project(
        request: Request,
        path: str = Body(""),
        name: str = Body(""),
        template: str = Body(venues.DEFAULT_TEMPLATE),
    ):
        """Create an empty managed or server-path project folder."""
        principal = current_principal(request)
        is_regular_member = bool(principal and principal.is_user and not principal.is_admin)
        if is_regular_member and path.strip():
            raise HTTPException(403, "Only administrators can create projects at custom server paths.")
        managed = not path.strip()
        if managed:
            title = name.strip()
            if (
                not title
                or title in {".", ".."}
                or "/" in title
                or "\\" in title
                or title.startswith(".")
            ):
                raise HTTPException(400, "Enter a project name without a directory separator.")
            if principal and principal.is_user:
                root = unique_managed_dir(webbuild.managed_root(), title)
            else:
                root = webbuild.managed_root() / title
        else:
            root = Path(path).expanduser()
        if not root.is_absolute():
            root = Path.home() / root
        owner_id = principal.id if (principal and principal.is_user) else None
        if not managed:
            get_context().projects.check_path_access_conflict(
                root,
                owner_id=owner_id,
                managed_root=webbuild.managed_root(),
            )
        if not managed and root.exists() and (not root.is_dir() or any(root.iterdir())):
            raise HTTPException(400, f"{root} already has files in it")
        try:
            root.mkdir(parents=True, exist_ok=not managed)
        except FileExistsError:
            raise HTTPException(409, "A project folder with that name already exists.")
        except OSError as error:
            raise HTTPException(400, f"could not make that folder: {error}")

        if template_scaffolds(template):
            (root / "main.tex").write_text(BLANK_DOCUMENT, encoding="utf-8")
            (root / "references.bib").write_text("", encoding="utf-8")
            (root / "figures").mkdir(exist_ok=True)
        title = name.strip() or root.name
        tmpl = venues.get(template)
        ProjectConfig(name=title, build_dir="build", engine=tmpl.engine if tmpl else "").save(root)
        project = rt.REGISTRY.add(root)
        get_context().projects.register_project(
            project.id,
            title,
            project.root,
            owner_id=owner_id,
            source_kind="managed" if managed else "local",
        )
        rt.restart_watch()
        return {**project.as_dict(), "myRole": "owner"}

    @router.post("/api/projects/arrive")
    async def arrive_project(
        request: Request,
        path: str = Form(""),
        source: str = Form(""),
        file: UploadFile | None = File(None),
    ):
        """Import a project from a zip archive, arXiv id, or git URL."""
        principal = current_principal(request)
        is_regular_member = bool(principal and principal.is_user and not principal.is_admin)
        typed = source.strip()
        if file is not None and (file.filename or "").strip():
            way = "zip"
        elif arrive.arxiv_id(typed):
            way = "arxiv"
        elif arrive.is_git_url(typed):
            way = "git"
        else:
            raise HTTPException(400, "Type an arXiv id or a git URL, or choose a zip.")
        raw_path = path.strip()
        explicit_server_path = (
            not is_regular_member
            and bool(raw_path)
            and (
                raw_path.startswith(("/", "~"))
                or "/" in raw_path
                or "\\" in raw_path
                or (len(raw_path) >= 2 and raw_path[1] == ":")
            )
        )
        managed_arrival = not explicit_server_path
        custom_title = ""
        if managed_arrival:
            base_name = Path(raw_path).name if raw_path else ""
            if not base_name or base_name in (".", ".."):
                base_name = (
                    Path(file.filename).stem
                    if (way == "zip" and file and file.filename)
                    else (arrive.arxiv_id(typed) or Path(typed.rstrip("/")).stem or "imported-project")
                )
            elif "/" not in raw_path and "\\" not in raw_path:
                custom_title = raw_path
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", base_name).strip(".-") or "imported-project"
            root = unique_managed_dir(webbuild.managed_root(), safe_name)
            root.mkdir(parents=True, exist_ok=False)
            if not custom_title:
                custom_title = base_name
        else:
            owner_id = principal.id if (principal and principal.is_user) else None
            try:
                candidate = Path(raw_path).expanduser()
                if not candidate.is_absolute():
                    candidate = Path.home() / candidate
                get_context().projects.check_path_access_conflict(
                    candidate,
                    owner_id=owner_id,
                    managed_root=webbuild.managed_root(),
                )
                root = arrive.empty_folder(raw_path)
            except arrive.ArriveError as error:
                raise HTTPException(400, str(error))

        def bring() -> arrive.Unpacked:
            if way == "zip":
                data = file.file.read(rt.MAX_UPLOAD_BYTES + 1)
                if len(data) > rt.MAX_UPLOAD_BYTES:
                    raise arrive.ArriveError("the zip is over 256 MB")
                try:
                    return arrive.unpack_zip(data, root)
                except zipfile.BadZipFile:
                    raise arrive.ArriveError("that is not a zip file")
            if way == "arxiv":
                identifier = arrive.arxiv_id(typed) or ""
                return arrive.unpack_arxiv(arrive.fetch_arxiv(identifier), identifier, root)
            gitrepo.clone(typed, root, isolate_host_auth=get_context().auth.has_users())
            return arrive.Unpacked()

        try:
            unpacked = await asyncio.to_thread(bring)
        except (arrive.ArriveError, gitrepo.GitError) as error:
            await asyncio.to_thread(arrive.discard, root)
            raise HTTPException(400, str(error))
        except Exception:
            await asyncio.to_thread(arrive.discard, root)
            raise
        if managed_arrival and custom_title and not (root / "nexttex.toml").exists():
            ProjectConfig(name=custom_title, build_dir="build").save(root)
        project = rt.REGISTRY.add(root)
        owner_id = principal.id if (principal and principal.is_user) else None
        get_context().projects.register_project(
            project.id,
            project.config.name or project.root.name,
            project.root,
            owner_id=owner_id,
            source_kind="managed" if managed_arrival else "local",
        )
        rt.restart_watch()
        return {**project.as_dict(), "skipped": unpacked.skipped, "way": way, "myRole": "owner"}

    # --- Project lifecycle & open -----------------------------------------

    @router.delete("/api/projects/{project_id}")
    async def forget_project(project_id: str):
        """Remove a project from the registry without deleting files on disk."""
        session = rt.SESSIONS.get(project_id)
        project = session.project if session else rt.REGISTRY.find(project_id)
        if session:
            await rt.close_session(project_id, session)
            rt.restart_watch()
        root = project.root if project else rt.REGISTRY.path_for(project_id)
        if root is None:
            raise HTTPException(404, "unknown project")
        scan = rt.LIBRARY_JOBS.pop(project_id, None)
        if scan is not None:
            scan.stop()
        await rt.AGENT_WINDOWS.stop_project(project_id)
        await rt.SSH_PROJECTS.forget(project_id)
        rt.REGISTRY.remove(root)
        ctx = get_context()
        ctx.agent_gw.presence.clear_project(project_id)
        ctx.projects.delete_project(project_id)
        await asyncio.to_thread(webbuild.cleanup_store, project_id)
        await asyncio.to_thread(pdf_splits.cleanup_store, project_id)
        return {"ok": True}

    @router.post("/api/projects/{project_id}/duplicate")
    async def duplicate_project(request: Request, project_id: str):
        root = rt.REGISTRY.path_for(project_id)
        if root is None:
            raise HTTPException(404, "unknown project")
        if not root.is_dir():
            raise HTTPException(400, "the project's folder is not there to copy")
        session = rt.SESSIONS.get(project_id)
        if session:
            session.collab.flush()
        principal = current_principal(request)
        is_regular_member = bool(principal and principal.is_user and not principal.is_admin)
        use_managed = is_regular_member or bool(sshpaths.container(root))
        if use_managed:
            parent_dir = webbuild.managed_root()
            parent_dir.mkdir(parents=True, exist_ok=True)
        else:
            parent_dir = root.parent
        target = unique_name(parent_dir / f"{root.name} copy", directory=True)
        inner = rt.copy_tree_skips()

        def skip(directory: str, names: list[str]) -> set[str]:
            left = inner(directory, names)
            if Path(directory) == root:
                left |= {name for name in names if name == "build"}
            return left

        try:
            await asyncio.to_thread(shutil.copytree, root, target, ignore=skip, symlinks=False)
        except OSError as error:
            shutil.rmtree(target, ignore_errors=True)
            raise HTTPException(400, f"could not copy the project: {error}")
        copied = rt.REGISTRY.add(str(target))
        owner_id = principal.id if (principal and principal.is_user) else None
        get_context().projects.register_project(
            copied.id,
            copied.config.name or copied.root.name,
            copied.root,
            owner_id=owner_id,
            source_kind="managed",
        )
        return copied.as_dict()

    @router.post("/api/projects/{project_id}/state")
    async def set_project_state(project_id: str, state: str = Body(..., embed=True)):
        if state not in PROJECT_STATES:
            raise HTTPException(400, f"not a project state: {state}")
        root = rt.REGISTRY.path_for(project_id)
        if root is None:
            raise HTTPException(404, "unknown project")
        if state == "trashed":
            session = rt.SESSIONS.get(project_id)
            if session:
                await rt.close_session(project_id, session)
                rt.restart_watch()
        rt.REGISTRY.set_state(root, state)
        get_context().projects.update_project_meta(project_id, state=state)
        return {"ok": True, "state": state}

    @router.post("/api/projects/{project_id}/name")
    async def rename_project(project_id: str, name: str = Body(..., embed=True)):
        root = rt.REGISTRY.path_for(project_id)
        if root is None:
            raise HTTPException(404, "unknown project")
        if not root.is_dir():
            raise HTTPException(409, "the project's folder is missing")
        clean = " ".join(name.split())
        if not clean:
            raise HTTPException(400, "a project needs a name")
        if len(clean) > PROJECT_NAME_LIMIT:
            raise HTTPException(400, f"a project's name is at most {PROJECT_NAME_LIMIT} characters")
        session = rt.SESSIONS.get(project_id)
        config = session.project.config if session else await asyncio.to_thread(ProjectConfig.load, root)
        config.name = clean
        try:
            await asyncio.to_thread(config.save, root)
        except OSError as error:
            raise HTTPException(500, f"could not save the project's name: {error}")
        rt.REGISTRY.rename(root, clean)
        get_context().projects.update_project_meta(project_id, name=clean)
        if session:
            await session.events.publish({"type": "project_changed", **rt.project_settings_payload(session)})
        return {"ok": True, "name": clean}

    @router.post("/api/projects/{project_id}/relocate")
    async def relocate_project(request: Request, project_id: str, path: str = Body(..., embed=True)):
        old_root = rt.REGISTRY.path_for(project_id)
        if old_root is None:
            raise HTTPException(404, "unknown project")
        if sshpaths.container(old_root):
            raise HTTPException(400, "Select the new remote directory from the SSH project browser.")

        root = Path(path).expanduser()
        if not root.is_absolute():
            root = Path.home() / root
        root = root.resolve()
        if not root.is_dir():
            raise HTTPException(400, f"no such directory: {root}")

        principal = current_principal(request)
        owner_id = principal.id if (principal and principal.is_user) else None
        new_id = id_for(root)
        other = rt.REGISTRY.path_for(new_id)
        if other is not None and other.resolve() != old_root.resolve():
            raise HTTPException(409, f"another project is already at {root}")
        get_context().projects.check_relocate_conflict(project_id, new_id, root)
        get_context().projects.check_path_access_conflict(
            root,
            owner_id=owner_id,
            exclude_project_id=project_id,
            managed_root=webbuild.managed_root(),
        )

        await rt.AGENT_WINDOWS.stop_project(project_id)
        session = rt.SESSIONS.get(project_id)
        if session:
            await rt.close_session(project_id, session)

        try:
            project = rt.REGISTRY.relocate(old_root, root)
        except (FileNotFoundError, OSError) as error:
            raise HTTPException(400, f"could not open {root}: {error}")
        relocated = get_context().projects.relocate_project(
            project_id,
            project.id,
            root,
            name=project.config.name or root.name,
        )
        if relocated is None:
            get_context().projects.register_project(
                project.id,
                project.config.name or root.name,
                root,
                owner_id=owner_id,
                source_kind="local",
            )
        rt.restart_watch()
        return project.as_dict()

    @router.post("/api/projects/{project_id}/open")
    async def open_project(request: Request, project_id: str):
        session = rt.session_for(project_id)
        principal = current_principal(request)
        ctx = get_context()
        access = project_access(principal, project_id)

        # Opening a project alone does not bump its recent-use timestamp; only an
        # actual edit or compile updates ordering on the projects screen.
        # Only callers with write permission restore an archived/trashed project to active.
        if access["canEdit"]:
            rt.REGISTRY.set_state(session.project.root, "active")
            ctx.projects.update_project_meta(project_id, state="active")

        def gather() -> dict:
            return {
                "tree": session.project.tree(),
                "context": [d.as_dict() for d in session.context.documents()],
                "transcript": session.transcript.items(),
                "agentBusy": bool(session.agent.busy),
                **session.documents_payload(),
            }

        gathered = await asyncio.to_thread(gather)
        if principal is not None and principal.is_user:
            pref = ctx.auth.get_preference(principal.id, f"project:{project_id}", "previews")
            if isinstance(pref, dict):
                available = set(gathered.get("previews") or [])
                wanted_visible = str(pref.get("visible") or "")
                if wanted_visible and wanted_visible in available:
                    gathered["visible"] = wanted_visible
        return {
            **session.project.as_dict(),
            "shellEscape": session.shell_escape_state(),
            **access,
            **gathered,
        }

    @router.get("/api/projects/{project_id}/tree")
    async def project_tree(project_id: str):
        return await asyncio.to_thread(rt.session_for(project_id).project.tree)

    # --- Admin server folder browser --------------------------------------

    @router.get("/api/browse")
    async def browse(path: str = "", count: bool = False, pdfs: bool = True):
        home = Path.home()
        where = Path(path).expanduser() if path else home
        try:
            where = where.resolve()
        except (OSError, ValueError):
            raise HTTPException(400, "There is no folder at that path.")
        if not where.exists():
            raise HTTPException(400, "There is no folder at that path.")
        if not where.is_dir():
            raise HTTPException(400, "That is a file, not a folder.")

        def listing() -> dict:
            folders = []
            here = 0
            try:
                for item in sorted(os.scandir(where), key=lambda e: e.name.lower()):
                    if item.name.startswith("."):
                        continue
                    if item.is_dir(follow_symlinks=False):
                        found = 0
                        if pdfs:
                            try:
                                found = sum(
                                    1
                                    for child in os.scandir(item.path)
                                    if child.is_file() and child.name.lower().endswith(".pdf")
                                )
                            except OSError:
                                found = 0
                        folders.append({"name": item.name, "path": item.path, "pdfs": found})
                    elif pdfs and item.is_file() and item.name.lower().endswith(".pdf"):
                        here += 1
            except PermissionError:
                raise HTTPException(403, "NextTex cannot read that folder.")
            except OSError as error:
                raise HTTPException(400, str(error))
            return {"folders": folders, "pdfsHere": here}

        body = await asyncio.to_thread(listing)
        deep = None
        if count:
            found, unreadable = await asyncio.to_thread(library_walk, where)
            deep = {"pdfs": len(found), "unreadable": unreadable, "capped": len(found) > LIBRARY_MAX}
        return {
            "path": str(where),
            "parent": str(where.parent) if where.parent != where else None,
            "home": str(home),
            **body,
            "deep": deep,
        }

    # --- Project member sharing -------------------------------------------

    @router.get("/api/projects/{project_id}/members")
    async def list_members(request: Request, project_id: str):
        principal = require_principal(request)
        rt.ensure_project_in_db(project_id)
        ctx = get_context()
        members = ctx.projects.list_members(project_id)
        my_role = user_project_role(principal, project_id)
        return {
            "projectId": project_id,
            "myRole": my_role,
            "canManage": can_manage_project(principal, project_id),
            "members": [m.to_dict() for m in members],
        }

    @router.post("/api/projects/{project_id}/members")
    async def add_member(
        request: Request,
        project_id: str,
        userId: str | None = Body(None),
        email: str | None = Body(None),
        role: str = Body("editor"),
    ):
        principal = require_user(request)
        rt.ensure_project_in_db(project_id)
        ctx = get_context()
        member = ctx.projects.add_or_update_member(
            project_id,
            user_id=userId,
            email=email,
            role=role,  # type: ignore[arg-type]
            added_by=principal.id,
        )
        ctx.audit.record_principal(
            principal,
            action="project.member_added",
            target_type="project",
            target_id=project_id,
            ip_address=client_ip(request),
            detail={"memberId": member.user_id, "email": member.email, "role": member.role},
        )
        await _member_role_changed(project_id, member.user_id, member.role)
        return {
            "member": member.to_dict(),
            "members": [m.to_dict() for m in ctx.projects.list_members(project_id)],
        }

    @router.patch("/api/projects/{project_id}/members/{user_id}")
    async def update_member_role(
        request: Request,
        project_id: str,
        user_id: str,
        role: str = Body(..., embed=True),
    ):
        principal = require_user(request)
        rt.ensure_project_in_db(project_id)
        ctx = get_context()
        member = ctx.projects.add_or_update_member(
            project_id,
            user_id=user_id,
            role=role,  # type: ignore[arg-type]
            added_by=principal.id,
        )
        ctx.audit.record_principal(
            principal,
            action="project.member_updated",
            target_type="project",
            target_id=project_id,
            ip_address=client_ip(request),
            detail={"memberId": member.user_id, "role": member.role},
        )
        await _member_role_changed(project_id, member.user_id, member.role)
        return {
            "member": member.to_dict(),
            "members": [m.to_dict() for m in ctx.projects.list_members(project_id)],
        }

    @router.delete("/api/projects/{project_id}/members/{user_id}")
    async def remove_member(request: Request, project_id: str, user_id: str):
        principal = require_user(request)
        rt.ensure_project_in_db(project_id)
        ctx = get_context()
        ctx.projects.remove_member(project_id, user_id)
        ctx.audit.record_principal(
            principal,
            action="project.member_removed",
            target_type="project",
            target_id=project_id,
            ip_address=client_ip(request),
            detail={"memberId": user_id},
        )
        rt.publish_members_changed(project_id)
        await revoke_principal(user_id, project_id=project_id)
        return {
            "ok": True,
            "members": [m.to_dict() for m in ctx.projects.list_members(project_id)],
        }

    @router.post("/api/projects/{project_id}/members/leave")
    async def leave_project(request: Request, project_id: str):
        principal = require_user(request)
        rt.ensure_project_in_db(project_id)
        ctx = get_context()
        ctx.projects.remove_member(project_id, principal.id)
        ctx.audit.record_principal(
            principal,
            action="project.member_left",
            target_type="project",
            target_id=project_id,
            ip_address=client_ip(request),
        )
        rt.publish_members_changed(project_id)
        await revoke_principal(principal.id, project_id=project_id)
        return {"ok": True}

    return router
