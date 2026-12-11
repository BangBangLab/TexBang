"""Git-over-SSH synchronization bridge between isolated Git pushes and TexBang projects.

Keeps all `ProjectSession` / `CollabStore` (`pycrdt`) interactions strictly on the
main asyncio event loop while delegating pure Git subprocess operations to threads.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

from nexttex import gitrepo
from nexttex.atomic import write_atomically
from nexttex.project import (
    BUILD_FOLDERS,
    IGNORED_DIRS,
    is_control_path,
    is_ours,
    kind_of_file,
)
from server import runtime as rt
from server.context import get_context
from texbang.models import Principal

MAX_GIT_PUSH_FILE_BYTES = 50 * 1024 * 1024   # 50 MB single file cap
MAX_GIT_PUSH_TOTAL_BYTES = 100 * 1024 * 1024  # 100 MB total tree cap
GIT_PACK_MAX_INPUT_BYTES = 100 * 1024 * 1024
ZERO_SHA = "0" * 40

_PROJECT_LOCKS: dict[str, asyncio.Lock] = {}


def project_git_lock(project_id: str) -> asyncio.Lock:
    """Return the per-project asyncio lock serializing Git-SSH snapshot/apply passes."""
    lock = _PROJECT_LOCKS.get(project_id)
    if lock is None:
        lock = asyncio.Lock()
        _PROJECT_LOCKS[project_id] = lock
    return lock


class GitSyncError(RuntimeError):
    """Error raised during Git-SSH repository preparation, validation, or apply."""


@dataclass(frozen=True)
class RepoSnapshot:
    project_id: str
    root: Path
    branch: str
    head_sha: str


def _git_env(root: Path | None = None, *, inherit_object_dir: bool = False) -> dict[str, str]:
    """Isolated Git environment with hooks disabled and prompts suppressed."""
    env = gitrepo._environment(root)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    if inherit_object_dir:
        for var in ("GIT_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_QUARANTINE_PATH"):
            if os.environ.get(var):
                env[var] = os.environ[var]
    return env


def _git(
    root: Path,
    *args: str,
    timeout: int = 60,
    check: bool = True,
    inherit_object_dir: bool = False,
    allow_file_protocol: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    file_policy = "always" if allow_file_protocol else "never"
    proc = subprocess.run(
        [
            "git",
            "-c", "core.hooksPath=" + os.devnull,
            "-c", "core.fsmonitor=false",
            "-c", "core.attributesFile=" + os.devnull,
            "-c", f"protocol.file.allow={file_policy}",
            "-c", "core.symlinks=false",
            *args,
        ],
        cwd=root,
        env=_git_env(root if (root / ".git").exists() else None, inherit_object_dir=inherit_object_dir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise GitSyncError(msg or f"git {' '.join(args[:2])} failed")
    return proc


def _is_forbidden_tree_path(relative: str) -> str | None:
    """Return a refusal reason if `relative` may not be pushed into a TexBang project."""
    if not relative or relative.startswith("/") or relative.startswith("\\") or "\x00" in relative:
        return f"Invalid path '{relative}'."
    parts = relative.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return f"Path traversal is not allowed: '{relative}'."
    if parts[0] in (".git", ".nexttex") or parts[0] in BUILD_FOLDERS or parts[0] in IGNORED_DIRS:
        return f"Path '{relative}' is inside a reserved or ignored directory."
    if is_control_path(relative):
        return f"Control file '{relative}' may not be pushed."
    if any(is_ours(part) for part in parts):
        return f"TexBang internal file '{relative}' may not be pushed."
    return None


def validate_pushed_tree(
    bare_repo: Path,
    new_sha: str,
    *,
    max_file_bytes: int = MAX_GIT_PUSH_FILE_BYTES,
    max_total_bytes: int = MAX_GIT_PUSH_TOTAL_BYTES,
) -> None:
    """Inspect every entry in commit `new_sha` inside `bare_repo` before accepting a push."""
    proc = _git(bare_repo, "ls-tree", "-r", "-l", "-z", new_sha, timeout=30, inherit_object_dir=True)
    total = 0
    for raw_entry in proc.stdout.split(b"\x00"):
        if not raw_entry:
            continue
        meta_raw, sep, path_raw = raw_entry.partition(b"\t")
        if not sep:
            raise GitSyncError("Malformed git tree entry.")
        meta_parts = meta_raw.decode("ascii", errors="replace").split()
        if len(meta_parts) < 4:
            raise GitSyncError("Malformed git tree metadata.")
        mode, obj_type, _oid, size_text = meta_parts[0], meta_parts[1], meta_parts[2], meta_parts[3]
        relative = path_raw.decode("utf-8", errors="replace")

        if mode == "120000":
            raise GitSyncError(f"Symbolic links are not allowed in TexBang projects: '{relative}'.")
        if mode == "160000" or obj_type == "commit":
            raise GitSyncError(f"Git submodules are not allowed in TexBang projects: '{relative}'.")
        if obj_type != "blob":
            continue

        reason = _is_forbidden_tree_path(relative)
        if reason:
            raise GitSyncError(reason)

        try:
            size = int(size_text)
        except ValueError as exc:
            raise GitSyncError(f"Could not determine file size for '{relative}'.") from exc
        if size > max_file_bytes:
            raise GitSyncError(
                f"File '{relative}' exceeds the {max_file_bytes // (1024 * 1024)} MB per-file push limit."
            )
        total += size
        if total > max_total_bytes:
            raise GitSyncError(
                f"Repository tree exceeds the {max_total_bytes // (1024 * 1024)} MB total push limit."
            )


def _ensure_repo_ready_sync(root: Path, *, allow_snapshot: bool = True) -> tuple[str, str]:
    """Ensure `root` has a valid Git repo with a commit reflecting current disk contents."""
    if not root.is_dir():
        raise GitSyncError("Project directory does not exist on the server.")
    gitrepo.initialise(root)

    # Handle pre-existing `.git` with zero commits (unborn HEAD).
    head_check = _git(root, "rev-parse", "--verify", "HEAD", check=False)
    if head_check.returncode != 0:
        _git(root, "add", "-A")
        _git(
            root,
            "-c", "user.name=TexBang",
            "-c", "user.email=texbang@local",
            "commit", "--allow-empty", "-m", "Start this writing project",
        )

    sym = _git(root, "symbolic-ref", "--short", "HEAD", check=False)
    branch = sym.stdout.decode("utf-8", errors="replace").strip() if sym.returncode == 0 else ""
    if not branch:
        raise GitSyncError(
            "This project repository is in detached HEAD state. Check out a branch in TexBang first."
        )

    if allow_snapshot:
        porcelain = _git(root, "status", "--porcelain").stdout
        if porcelain.strip():
            _git(root, "add", "-A")
            # Re-check staged diff because ignored files can leave nothing to commit.
            staged = _git(root, "diff", "--cached", "--quiet", check=False)
            if staged.returncode != 0:
                _git(
                    root,
                    "-c", "user.name=TexBang Web",
                    "-c", "user.email=texbang@local",
                    "commit", "-m", "TexBang web snapshot",
                )

    head_sha = _git(root, "rev-parse", "HEAD").stdout.decode("ascii").strip()
    return branch, head_sha


async def prepare_repo_for_ssh(project_id: str) -> RepoSnapshot:
    """Flush any live CRDT buffers and snapshot web edits so Git sees the true latest project state.

    Must execute on the main asyncio event loop (call via `run_coroutine_threadsafe`).
    """
    async with project_git_lock(project_id):
        ctx = get_context()
        record = ctx.projects.get_project(project_id)
        if record is None:
            raise GitSyncError(f"Project '{project_id}' was not found.")
        root = Path(record.root_path)
        session = rt.SESSIONS.get(project_id)
        if session is not None:
            session.collab.flush()
        branch, head_sha = await asyncio.to_thread(_ensure_repo_ready_sync, root, allow_snapshot=True)
        return RepoSnapshot(project_id=project_id, root=root, branch=branch, head_sha=head_sha)


class StagingBareRepo:
    """Short-lived bare clone used to receive and validate a `git push` safely off the live tree."""

    def __init__(self, snapshot: RepoSnapshot) -> None:
        self.snapshot = snapshot
        self._tmpdir = tempfile.TemporaryDirectory(prefix="texbang-git-ssh-")
        self.root = Path(self._tmpdir.name)
        self.bare_dir = self.root / "repo.git"
        self.hooks_dir = self.root / "hooks"
        self.hooks_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._prepare()

    def _prepare(self) -> None:
        # Clone locally from the project repo into an isolated bare staging repository.
        subprocess.run(
            [
                "git",
                "-c", "core.hooksPath=" + os.devnull,
                "-c", "core.fsmonitor=false",
                "-c", "core.attributesFile=" + os.devnull,
                "-c", "core.symlinks=false",
                "clone", "--bare", "--local", "--no-hardlinks",
                str(self.snapshot.root),
                str(self.bare_dir),
            ],
            env=_git_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
            check=True,
        )
        # Ensure HEAD points at the active project branch.
        _git(self.bare_dir, "symbolic-ref", "HEAD", f"refs/heads/{self.snapshot.branch}")
        # Install our server-controlled pre-receive verifier (never user-writable).
        hook_path = self.hooks_dir / "pre-receive"
        python_posix = Path(sys.executable).as_posix()
        script = f"#!/bin/sh\nexec {shlex.quote(python_posix)} -m server.git_ssh_hook\n"
        hook_path.write_text(script, encoding="utf-8", newline="\n")
        if os.name == "posix":
            os.chmod(hook_path, 0o700)

    def receive_pack_env(self) -> dict[str, str]:
        env = _git_env()
        install_root = str(rt.INSTALL_ROOT)
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{install_root}{os.pathsep}{existing_pp}" if existing_pp else install_root
        env["TEXBANG_GIT_EXPECTED_BRANCH"] = self.snapshot.branch
        env["TEXBANG_GIT_EXPECTED_HEAD"] = self.snapshot.head_sha
        env["TEXBANG_GIT_MAX_FILE_BYTES"] = str(MAX_GIT_PUSH_FILE_BYTES)
        env["TEXBANG_GIT_MAX_TOTAL_BYTES"] = str(MAX_GIT_PUSH_TOTAL_BYTES)
        return env

    def current_branch_head(self) -> str:
        proc = _git(self.bare_dir, "rev-parse", f"refs/heads/{self.snapshot.branch}")
        return proc.stdout.decode("ascii").strip()

    def close(self) -> None:
        with suppress(OSError):
            self._tmpdir.cleanup()


def _diff_between(bare_dir: Path, base_sha: str, new_sha: str) -> list[tuple[str, str]]:
    """Return `(status, rel_path)` pairs (`A`/`M`/`D`) between two commits without renames."""
    proc = _git(bare_dir, "diff", "--no-renames", "--name-status", "-z", base_sha, new_sha)
    tokens = [t.decode("utf-8", errors="replace") for t in proc.stdout.split(b"\x00") if t]
    changes: list[tuple[str, str]] = []
    idx = 0
    while idx + 1 < len(tokens):
        status = tokens[idx][:1]
        rel = tokens[idx + 1]
        changes.append((status, rel))
        idx += 2
    return changes


def _read_blob_from_repo(repo_dir: Path, commit_sha: str, relative: str) -> bytes:
    proc = _git(repo_dir, "cat-file", "blob", f"{commit_sha}:{relative}", timeout=30)
    return proc.stdout


def _fetch_and_update_git_ref(root: Path, bare_dir: Path, branch: str, new_head: str) -> None:
    """Bring `new_head` into `root/.git`, advance `refs/heads/<branch>`, and refresh index."""
    _git(
        root,
        "fetch",
        "--no-tags",
        str(bare_dir),
        f"refs/heads/{branch}",
        allow_file_protocol=True,
    )
    _git(root, "update-ref", f"refs/heads/{branch}", new_head)
    _git(root, "read-tree", new_head)


def _prune_empty_parents(root: Path, deleted_file: Path) -> None:
    parent = deleted_file.parent
    resolved_root = root.resolve()
    while parent != resolved_root and resolved_root in parent.parents:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def _write_binary_atomically(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.nexttex-tmp-{os.getpid()}-{id(data)}")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, target)
    finally:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)


def _is_utf8_text_blob(relative: str, data: bytes) -> str | None:
    if len(data) > rt.MAX_TEXT_BYTES or b"\x00" in data:
        return None
    if kind_of_file(Path(relative)) != "text":
        return None
    try:
        return data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return None


async def apply_pushed_commit(
    snapshot: RepoSnapshot,
    staging: StagingBareRepo,
    actor: Principal,
) -> dict:
    """Apply a validated commit from `staging` into the live project and fold edits into CRDT.

    Must execute on the main asyncio event loop (call via `run_coroutine_threadsafe`).
    """
    new_head = await asyncio.to_thread(staging.current_branch_head)
    if new_head == snapshot.head_sha:
        return {"changed": False, "head": new_head, "paths": []}

    # Defense-in-depth tree re-validation before touching the project working tree.
    await asyncio.to_thread(
        validate_pushed_tree,
        staging.bare_dir,
        new_head,
        max_file_bytes=MAX_GIT_PUSH_FILE_BYTES,
        max_total_bytes=MAX_GIT_PUSH_TOTAL_BYTES,
    )
    changes = await asyncio.to_thread(_diff_between, staging.bare_dir, snapshot.head_sha, new_head)

    async with project_git_lock(snapshot.project_id):
        root = snapshot.root
        session = rt.SESSIONS.get(snapshot.project_id)
        if session is not None:
            session.collab.flush()

        # Verify HEAD has not moved while receiving pack data.
        current_head = await asyncio.to_thread(
            lambda: _git(root, "rev-parse", "HEAD").stdout.decode("ascii").strip()
        )
        if current_head != snapshot.head_sha:
            raise GitSyncError(
                "The project advanced on TexBang during your push. Run 'git pull' and push again."
            )

        # Advance `.git` ref + index cleanly without resetting unrelated dirty web files.
        await asyncio.to_thread(_fetch_and_update_git_ref, root, staging.bare_dir, snapshot.branch, new_head)

        changed_paths: list[str] = []
        structural = False
        resolved_root = root.resolve()

        for status, rel in changes:
            reason = _is_forbidden_tree_path(rel)
            if reason:
                raise GitSyncError(reason)
            target = (resolved_root / rel).resolve()
            if resolved_root not in target.parents:
                raise GitSyncError(f"Refused path outside project root: '{rel}'.")

            if status == "D":
                structural = True
                if target.is_file() or target.is_symlink():
                    await asyncio.to_thread(target.unlink)
                    if session is not None:
                        session.mark_written(target)
                    await asyncio.to_thread(_prune_empty_parents, resolved_root, target)
                changed_paths.append(rel)
                continue

            if status == "A":
                structural = True

            data = await asyncio.to_thread(_read_blob_from_repo, staging.bare_dir, new_head, rel)
            text = _is_utf8_text_blob(rel, data)
            if text is not None:
                target.parent.mkdir(parents=True, exist_ok=True)
                if session is not None:
                    await rt.save_text(
                        session,
                        target,
                        text,
                        source=f"git-ssh:{actor.id}",
                        why="git push",
                        principal=actor,
                    )
                else:
                    await asyncio.to_thread(write_atomically, target, text)
            else:
                await asyncio.to_thread(_write_binary_atomically, target, data)
                if session is not None:
                    session.mark_written(target)
            changed_paths.append(rel)

        # Bump project recency activity for edits arriving via Git push.
        rt.REGISTRY.touch(root)

        if session is not None and changed_paths:
            session.schedule_compile()
            await session.events.publish({
                "type": "files_changed",
                "paths": sorted(changed_paths),
                "origin": f"git-ssh:{actor.id}",
                "structural": structural,
            })

        return {"changed": True, "head": new_head, "paths": sorted(changed_paths)}
