"""Project Git status, diffs, commits, blame, latexdiff PDFs, and GitHub backup routes."""

from __future__ import annotations

import asyncio
import re

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse

from nexttex import changes, gitrepo
from nexttex.compile import engine_for
from nexttex.project import is_ours
from server import runtime as rt
from server.context import get_context
from server.deps import current_principal
from server.git_ssh_sync import project_git_lock
from texbang.paths import ensure_private_dir, texbang_state_dir

router = APIRouter()

@router.get("/api/projects/{project_id}/git")
async def git_status(project_id: str):
    session = rt.SESSIONS.get(project_id)
    project = session.project if session else rt.REGISTRY.find(project_id)
    if project is None:
        raise HTTPException(404, "unknown project")
    # `git status` on a thesis with a large working tree is not instant, and
    # this route is called after every build.
    ready, reason = await asyncio.to_thread(gitrepo.gh_available)
    state = await asyncio.to_thread(gitrepo.status, project.root)
    # Whether a commit can offer "Changes as PDF" (Q-048).
    latexdiff = bool(await asyncio.to_thread(changes.binary))
    return {**state.as_dict(), "gh": ready, "ghReason": reason, "latexdiff": latexdiff}


@router.get("/api/projects/{project_id}/git/diff")
async def git_diff(project_id: str, path: str):
    """The patch for one changed file, against the last commit.

    "See what changed" is one of the four git buttons the README names,
    and what it showed was a status letter and a path. The path goes
    through the fence first, because a diff is a read of any file git can
    be pointed at.
    """
    session = rt.session_for(project_id)
    target = rt.safe_resolve_user_path(session, path)
    relative = session.project.relative(target)
    patch = await asyncio.to_thread(gitrepo.diff, session.project.root, relative)
    return {"path": relative, "patch": patch}


@router.get("/api/projects/{project_id}/git/log")
async def git_log(project_id: str):
    """The newest commits, for the Git drawer's History. Reading history
    is not one of the four operations; nothing here writes."""
    session = rt.session_for(project_id)
    commits = await asyncio.to_thread(gitrepo.log, session.project.root)
    return {"commits": commits}


@router.post("/api/projects/{project_id}/git/changes/{sha}")
async def git_changes_pdf(project_id: str, sha: str, document: str = Body("", embed=True)):
    """A typeset PDF of what changed in a document since a commit, by
    latexdiff, built with the document's own engine (Q-048). Answers the
    address the PDF is served at; a sentence when latexdiff is missing,
    the commit is not one, or the marked-up document does not build."""
    session = rt.session_for(project_id)
    if not gitrepo.SHA.fullmatch(sha):
        raise HTTPException(400, "that is not a commit")
    try:
        state = session.document_for(document or None)
    except LookupError as error:
        raise HTTPException(404, str(error))
    relative = session.project.relative(state.paths.main)
    session.collab.flush()
    try:
        main_src = await asyncio.to_thread(
            state.paths.main.read_text, encoding="utf-8", errors="replace"
        )
    except OSError:
        main_src = ""
    resolved_engine = engine_for(
        main_src,
        session.project.config.engine,
        session.project.root,
        workdir=state.paths.workdir,
    )
    try:
        pdf = await asyncio.to_thread(
            changes.marked_up, session.project.root, relative, sha,
            state.paths.build_dir, resolved_engine,
            state.paths.search_env(),
        )
    except changes.ChangesError as error:
        raise HTTPException(400, str(error))
    return {"name": pdf.name, "url": f"/api/projects/{project_id}/git/changes/{pdf.name}"}



@router.get("/api/projects/{project_id}/git/changes/{name}")
async def git_changes_file(project_id: str, name: str):
    """A marked-up PDF built above, by its name and nothing else."""
    session = rt.session_for(project_id)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}-(?:since-[0-9a-f]{7}|at-\d{8}-\d{6})\.pdf", name):
        raise HTTPException(404, "no such file")
    for state in session.documents.values():
        path = state.paths.build_dir / "changes" / name
        if path.is_file():
            return FileResponse(path, media_type="application/pdf",
                                headers={"Cache-Control": "no-store"})
    raise HTTPException(404, "no such file")


@router.get("/api/projects/{project_id}/git/log/{sha}")
async def git_commit_patch(project_id: str, sha: str):
    """One commit's patch, which a History row opens to. The hash is
    checked for its shape before git is asked, so a range or an option
    never reaches the command line."""
    session = rt.session_for(project_id)
    if not gitrepo.SHA.fullmatch(sha):
        raise HTTPException(400, "that is not a commit")
    try:
        patch = await asyncio.to_thread(gitrepo.show, session.project.root, sha)
    except gitrepo.GitError as error:
        raise HTTPException(404, str(error))
    return {"sha": sha, "patch": patch}


@router.get("/api/projects/{project_id}/git/blame")
async def git_blame(project_id: str, path: str, line: int):
    """Which commit last touched one line, for "The line you are on".

    The path goes through the fence, since blame reads a file. The text
    git blames is the editor's, when the file is open, so a line typed a
    moment ago is uncommitted rather than attributed to whatever held that
    line number on disk.
    """
    session = rt.session_for(project_id)
    target = rt.safe_resolve_user_path(session, path)
    relative = session.project.relative(target)
    live = session.collab.open_texts().get(relative)
    found = await asyncio.to_thread(gitrepo.blame, session.project.root, relative, line, live)
    return {"path": relative, "blame": found}


@router.post("/api/projects/{project_id}/git/{action}")
async def git_action(
    project_id: str,
    action: str,
    message: str = Body("", embed=True),
    path: str = Body("", embed=True),
):
    session = rt.session_for(project_id)
    root = session.project.root
    is_multiuser = get_context().auth.has_users()
    async with project_git_lock(project_id):
        if action == "untrack":
            # Only NextTex's own files: Stop tracking is offered for the
            # preview stand-in a project committed by mistake, and a route that
            # untracked any path would be `git rm --cached` for anything.
            target = rt.safe_resolve_user_path(session, path)
            if not is_ours(target.name):
                raise HTTPException(400, f"{path} is not one of NextTex's own files")
            try:
                await asyncio.to_thread(
                    gitrepo.stop_tracking, root, session.project.relative(target))
            except gitrepo.GitError as error:
                raise HTTPException(400, str(error))
            return {"ok": True}
        try:
            if action == "commit":
                session.collab.flush()
                output = await asyncio.to_thread(gitrepo.commit, root, message)
                return {"ok": True, "output": output}
            if action == "push":
                return {
                    "ok": True,
                    "output": await asyncio.to_thread(gitrepo.push, root, isolate_host_auth=is_multiuser),
                }
            if action == "pull":
                session.collab.flush()
                output = await asyncio.to_thread(gitrepo.pull, root, isolate_host_auth=is_multiuser)
                await session.events.publish({"type": "files_changed", "paths": []})
                return {"ok": True, "output": output}
            if action == "init":
                session.collab.flush()
                await asyncio.to_thread(gitrepo.initialise, root)
                return {"ok": True}
        except gitrepo.GitError as error:
            raise HTTPException(400, str(error))
    raise HTTPException(404, "no such action")


@router.post("/api/projects/{project_id}/git/backup/github")
async def git_backup(
    request: Request,
    project_id: str,
    name: str = Body(""),
    url: str = Body(""),
    token: str = Body(""),
    private: bool = Body(True),
):
    """Point a project at GitHub, either by making the repository or joining one."""
    session = rt.session_for(project_id)
    root = session.project.root
    is_multiuser = get_context().auth.has_users()
    principal = current_principal(request)
    # The same reason as the route above, and this one was not in the
    # finding: `create_github` shells out to `gh`, which makes its own
    # network calls, so it is the slowest thing here.
    try:
        if url:
            cred_store = None
            if is_multiuser and token:
                safe_pid = re.sub(r"[^A-Za-z0-9._-]+", "_", project_id).strip("._-") or "project"
                cred_store = ensure_private_dir(texbang_state_dir() / "git-credentials") / f"{safe_pid}.credentials"
            remote = await asyncio.to_thread(
                gitrepo.attach_remote,
                root,
                url,
                token,
                isolate_credentials=is_multiuser,
                credential_store=cred_store,
            )
        else:
            if is_multiuser and not (principal and principal.is_admin):
                raise HTTPException(
                    403,
                    "Creating a GitHub repository via the server's gh CLI is restricted to administrators. Connect a repository URL and personal token instead.",
                )
            remote = await asyncio.to_thread(
                gitrepo.create_github, root,
                name or session.project.config.name, private,
            )
        return {"ok": True, "remote": remote}
    except gitrepo.GitError as error:
        raise HTTPException(400, str(error))



def build_git_router() -> APIRouter:
    return router
