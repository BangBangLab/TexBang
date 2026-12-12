"""Git-over-SSH synchronization bridge between isolated Git pushes and TexBang projects.

Keeps all `ProjectSession` / `CollabStore` (`pycrdt`) interactions strictly on the
main asyncio event loop while delegating pure Git subprocess operations to threads.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import os
import shutil
import stat
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from typing import TYPE_CHECKING, Callable

from nexttex import gitrepo
from nexttex.atomic import read_text, write_atomically
from nexttex.harness.workspace_sync import sync_project_commands
from nexttex.project import (
    BUILD_FOLDERS,
    CONTROL_DIRS,
    IGNORED_DIRS,
    is_control_path,
    is_ours,
    kind_of_file,
)
from nexttex.safepath import has_symlink_component
from server.context import get_context
from server.project_writes import MAX_TEXT_BYTES, project_write_lock
from texbang.models import Principal

if TYPE_CHECKING:
    from server.session import ProjectSession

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


@dataclass(frozen=True)
class GitSyncContext:
    """Runtime capabilities shared by the SSH listener and its sync operations."""

    session_for: Callable[[str], ProjectSession | None]
    touch: Callable[[Path], object]
    install_root: Path


class GitSyncError(RuntimeError):
    """Error raised during Git-SSH repository preparation, validation, or apply."""


@dataclass
class RepoSnapshot:
    project_id: str
    root: Path
    branch: str
    head_sha: str
    ephemeral_dir: tempfile.TemporaryDirectory | None = None

    def close(self) -> None:
        if self.ephemeral_dir is not None:
            with suppress(OSError):
                self.ephemeral_dir.cleanup()
            self.ephemeral_dir = None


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


_EXCLUDED_STAGE_DIRS: tuple[str, ...] = tuple(
    sorted(set(IGNORED_DIRS) | set(BUILD_FOLDERS) | set(CONTROL_DIRS) | {".agents", ".claude"})
)


def _stage_safe_working_tree(root: Path) -> None:
    """Stage project files while strictly excluding control, build, and harness mirror dirs."""
    _git(root, "add", "-A")
    # Self-heal and strip any reserved/control/ignored paths from the index so
    # generated `.agents/`, `.claude/`, `.nexttex/`, or control files are never
    # committed into user repositories.
    staged = _git(root, "ls-files", "-z", check=False).stdout
    forbidden = [
        rel
        for rel in (t.decode("utf-8", errors="replace") for t in staged.split(b"\x00") if t)
        if _is_forbidden_tree_path(rel)
    ]
    if forbidden:
        for idx in range(0, len(forbidden), 100):
            batch = forbidden[idx : idx + 100]
            _git(root, "rm", "--cached", "--ignore-unmatch", "--", *batch, check=False)


def _copy_project_tree_for_readonly_clone(src: Path, dst: Path) -> None:
    """Copy non-reserved regular project files into an ephemeral folder for read-only cloning."""
    resolved_src = src.resolve()
    for parent, dirnames, filenames in os.walk(resolved_src, followlinks=False):
        here = Path(parent)
        rel_dir = here.relative_to(resolved_src)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            child = here / d
            if child.is_symlink():
                continue
            if not rel_dir.parts and (d in _EXCLUDED_STAGE_DIRS or d == ".git"):
                continue
            if d in IGNORED_DIRS or d in CONTROL_DIRS:
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            child = here / fname
            if child.is_symlink() or not child.is_file():
                continue
            rel = child.relative_to(resolved_src).as_posix()
            if _is_forbidden_tree_path(rel):
                continue
            out = dst / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(child, out)


def _ensure_repo_ready_sync(root: Path, *, allow_snapshot: bool = True) -> tuple[str, str]:
    """Ensure `root` has a valid Git repo with a commit reflecting current disk contents."""
    if not root.is_dir():
        raise GitSyncError("Project directory does not exist on the server.")
    if (root / ".git" / "MERGE_HEAD").exists():
        raise GitSyncError(
            "A Git merge is in progress in this project. Resolve conflicts in TexBang first."
        )
    gitrepo.initialise(root)

    # Handle pre-existing `.git` with zero commits (unborn HEAD).
    head_check = _git(root, "rev-parse", "--verify", "HEAD", check=False)
    if head_check.returncode != 0:
        _stage_safe_working_tree(root)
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
            _stage_safe_working_tree(root)
            # Re-check staged diff because ignored/excluded files can leave nothing to commit.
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


def _prepare_readonly_repo_sync(root: Path) -> tuple[Path, str, str, tempfile.TemporaryDirectory | None]:
    """Return a clean repository view without mutating `root` or its `.git` directory."""
    if not root.is_dir():
        raise GitSyncError("Project directory does not exist on the server.")
    if (root / ".git").is_dir():
        head_ok = _git(root, "rev-parse", "--verify", "HEAD", check=False)
        sym = _git(root, "symbolic-ref", "--short", "HEAD", check=False)
        porcelain = _git(root, "status", "--porcelain", check=False)
        if (
            head_ok.returncode == 0
            and sym.returncode == 0
            and sym.stdout.strip()
            and porcelain.returncode == 0
            and not porcelain.stdout.strip()
        ):
            branch = sym.stdout.decode("utf-8", errors="replace").strip()
            head_sha = head_ok.stdout.decode("ascii").strip()
            return root, branch, head_sha, None

    # Build an ephemeral read-only repository snapshot so viewers never mutate
    # the live project's working tree, `.gitignore`, or `.git` history.
    tmpdir = tempfile.TemporaryDirectory(prefix="texbang-git-ro-")
    try:
        ephemeral_root = Path(tmpdir.name) / "repo"
        ephemeral_root.mkdir(mode=0o700)
        _copy_project_tree_for_readonly_clone(root, ephemeral_root)
        branch, head_sha = _ensure_repo_ready_sync(ephemeral_root, allow_snapshot=True)
        return ephemeral_root, branch, head_sha, tmpdir
    except BaseException:
        with suppress(OSError):
            tmpdir.cleanup()
        raise


async def prepare_repo_for_ssh(project_id: str, sync: GitSyncContext, *, allow_mutate: bool = True) -> RepoSnapshot:
    """Flush live CRDT buffers and prepare a consistent Git view for SSH clone/pull/push.

    When `allow_mutate=False` (read-only viewer), the live project `.git` and
    working tree are never modified.
    Must execute on the main asyncio event loop (call via `run_coroutine_threadsafe`).
    """
    async with project_git_lock(project_id), project_write_lock(project_id):
        ctx = get_context()
        record = ctx.projects.get_project(project_id)
        if record is None:
            raise GitSyncError(f"Project '{project_id}' was not found.")
        root = Path(record.root_path)
        session = sync.session_for(project_id)
        if session is not None:
            session.collab.flush()
        if allow_mutate:
            branch, head_sha = await asyncio.to_thread(
                _ensure_repo_ready_sync, root, allow_snapshot=True
            )
            return RepoSnapshot(project_id=project_id, root=root, branch=branch, head_sha=head_sha)
        repo_root, branch, head_sha, tmpdir = await asyncio.to_thread(
            _prepare_readonly_repo_sync, root
        )
        return RepoSnapshot(
            project_id=project_id,
            root=repo_root,
            branch=branch,
            head_sha=head_sha,
            ephemeral_dir=tmpdir,
        )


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

    def receive_pack_env(self, root: Path) -> dict[str, str]:
        env = _git_env()
        install_root = str(root)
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


@dataclass
class _Change:
    relative: str
    status: str
    mode: int
    data: bytes | None
    previous: str | None = None


def _read_changes(bare_dir: Path, old: str, new: str) -> list[_Change]:
    validate_pushed_tree(bare_dir, new)
    delta = _git(bare_dir, "diff", "--raw", "--no-renames", "-z", old, new)
    fields = iter(delta.stdout.split(b"\0"))
    changes = []
    for header in fields:
        if not header:
            break
        _, mode, _, _, status = header.decode("ascii").split()
        rel = next(fields).decode("utf-8")
        reason = _is_forbidden_tree_path(rel)
        if reason or status not in ("A", "M", "D"):
            raise GitSyncError(reason or f"Unsupported change: {rel}")
        data = None if status == "D" else _read_blob_from_repo(bare_dir, new, rel)
        changes.append(_Change(rel, status, int(mode, 8) & 0o777, data))
    return changes


def _read_blob_from_repo(repo_dir: Path, commit_sha: str, relative: str) -> bytes:
    return _git(repo_dir, "cat-file", "blob", f"{commit_sha}:{relative}", timeout=30).stdout


def _prune_empty_parents(root: Path, deleted_file: Path) -> None:
    parent = deleted_file.parent
    resolved_root = root.resolve()
    while parent != resolved_root and resolved_root in parent.parents:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def _is_utf8_text_blob(relative: str, data: bytes) -> str | None:
    if len(data) > MAX_TEXT_BYTES or b"\x00" in data:
        return None
    if kind_of_file(Path(relative)) != "text":
        return None
    try:
        return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        return None


def _changed(current: os.stat_result, before: os.stat_result) -> bool:
    return (current.st_ino, current.st_mode, current.st_ctime_ns, current.st_size) != (
        before.st_ino, before.st_mode, before.st_ctime_ns, before.st_size
    )


def _install(snapshot: RepoSnapshot, new: str, changes: list[_Change]) -> None:
    """Commit disk and index before publishing anything to a live document."""
    root = snapshot.root.resolve()
    branch = f"refs/heads/{snapshot.branch}"
    conflict = "The project was edited on TexBang during your push. Run 'git pull' and push again."
    deletes = {root / change.relative for change in changes if change.status == "D"}
    old = {}
    for change in changes:
        target = root / change.relative
        if has_symlink_component(target, stop_at=root):
            raise GitSyncError(f"Refused symlink path in project: {change.relative}")
        if change.status == "A":
            # A tracked subtree can turn into a file only if deletion of
            # tracked descendants actually empties it. Never remove it recursively.
            if target.exists() and not (target.is_dir() and any(target in d.parents for d in deletes)):
                raise GitSyncError(f"{change.relative}: {conflict}")
        else:
            info = target.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise GitSyncError(conflict)
            old[target] = info
            if change.data is not None and _is_utf8_text_blob(change.relative, change.data) is not None:
                change.previous = read_text(target)

    # Capture identities first. Changes before the diff are caught by Git,
    # those after it by the identity check immediately before each move.
    if (_git(root, "symbolic-ref", "HEAD").stdout.decode().strip() != branch
            or _git(root, "rev-parse", "HEAD").stdout.decode().strip() != snapshot.head_sha
            or _git(root, "diff", "--quiet", "HEAD", check=False).returncode
            or _git(root, "diff", "--cached", "--quiet", check=False).returncode):
        raise GitSyncError(conflict)

    # Both staged files and backups live on the same filesystem as the tree.
    # Link only into absent names, including after a file/directory transition.
    with tempfile.TemporaryDirectory(dir=root / ".git", prefix="texbang-push-") as tmp:
        staged = {}
        for index, change in enumerate(changes):
            if change.data is not None:
                src = Path(tmp) / f"new-{index}"
                write_atomically(src, change.data, mode=change.mode)
                staged[root / change.relative] = src
        moved: dict[Path, Path] = {}
        installed: dict[Path, Path] = {}
        created_dirs: list[Path] = []
        index_changed = False
        try:
            for index, (target, before) in enumerate(old.items()):
                if has_symlink_component(target, stop_at=root) or _changed(target.lstat(), before):
                    raise GitSyncError(conflict)
                backup = Path(tmp) / f"old-{index}"
                os.replace(target, backup)
                moved[target] = backup
                if target in deletes:
                    _prune_empty_parents(root, target)
            for target, src in staged.items():
                if has_symlink_component(target, stop_at=root):
                    raise GitSyncError(conflict)
                missing = []
                for parent in target.parents:
                    if parent == root or parent.exists():
                        break
                    missing.append(parent)
                for parent in reversed(missing):
                    parent.mkdir()
                    created_dirs.append(parent)
                os.link(src, target)
                installed[target] = src
            _git(root, "read-tree", new)
            index_changed = True
            _git(root, "update-ref", branch, new, snapshot.head_sha)
        except Exception:
            for target, src in reversed(installed.items()):
                if not target.is_symlink() and target.is_file() and target.samefile(src):
                    target.unlink()
            for folder in reversed(created_dirs):
                with suppress(OSError):
                    folder.rmdir()
            for target, backup in moved.items():
                try:
                    if has_symlink_component(target, stop_at=root):
                        raise FileExistsError
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.link(backup, target)
                except OSError:
                    # An outside writer owns this name now. Preserve both versions.
                    recovery = root / ".git" / f"recovered-{Path(tmp).name}" / target.relative_to(root)
                    recovery.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(backup, recovery)
            if index_changed:
                _git(root, "read-tree", snapshot.head_sha)
            raise


async def apply_pushed_commit(
    snapshot: RepoSnapshot, staging: StagingBareRepo, actor: Principal, sync: GitSyncContext,
) -> dict:
    new = await asyncio.to_thread(staging.current_branch_head)
    if new == snapshot.head_sha:
        return {"changed": False, "head": new, "paths": []}
    changes = await asyncio.to_thread(_read_changes, staging.bare_dir, snapshot.head_sha, new)
    paths = sorted(c.relative for c in changes)
    project_id = snapshot.project_id
    async with project_git_lock(project_id):
        await asyncio.to_thread(
            _git, snapshot.root, "fetch", "--no-tags", str(staging.bare_dir),
            f"refs/heads/{snapshot.branch}", allow_file_protocol=True,
        )
        async with project_write_lock(project_id):
            session = sync.session_for(project_id)
            if session is not None:
                session.collab.flush()
                if session.collab.pending_projection:
                    raise GitSyncError("There are pending edits on TexBang. Retry after saving.")
                session.collab.holding = True
            try:
                try:
                    await asyncio.to_thread(_install, snapshot, new, changes)
                except OSError as exc:
                    raise GitSyncError(f"Could not apply push: {exc}. Pull and retry.") from exc
                if session is not None:
                    deleted = []
                    for change in sorted(changes, key=lambda c: c.status != "D"):
                        rel = change.relative
                        target = snapshot.root / rel
                        session.mark_written(target)
                        if change.data is None:
                            session.collab.note_gone(rel)
                            deleted.append(rel)
                            continue
                        text = _is_utf8_text_blob(rel, change.data)
                        session.collab.ingest(rel, text)
                        if text is not None:
                            await asyncio.to_thread(
                                session.record_version, target, text, by="you",
                                previous=change.previous, source=f"git-ssh:{actor.id}",
                                why="git push", peer=actor.id, who=actor.display_name,
                            )
                        await asyncio.to_thread(session.note_edit, target, text, change.previous)
                    if deleted:
                        await session.reconcile_documents(gone=deleted)
            finally:
                if session is not None:
                    session.collab.holding = False
                    session.collab.flush()

        if any(p.startswith("prompts/") for p in paths):
            await asyncio.to_thread(sync_project_commands, snapshot.root)
        sync.touch(snapshot.root)
        if session is not None and paths:
            session.schedule_compile()
            await session.events.publish({
                "type": "files_changed", "paths": paths, "origin": f"git-ssh:{actor.id}",
                "structural": any(c.status != "M" for c in changes),
            })
        return {"changed": True, "head": new, "paths": paths}
