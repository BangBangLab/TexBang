"""Symlink-safe filesystem primitives for untrusted or sandbox-writable paths.

Every host-side operation that inspects, creates, chmods, reads, or writes
files inside a directory writable by a sandboxed process (project roots,
per-user harness homes, ephemeral staging homes) must use these helpers so a
planted symlink can never escape to host files or directories.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import stat

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)


def has_symlink_component(path: Path, *, stop_at: Path | None = None) -> bool:
    """Return True if `path` or any ancestor below `stop_at` is a symbolic link."""
    stop = stop_at.resolve() if stop_at is not None else None
    cur = path
    visited: set[str] = set()
    while True:
        key = str(cur)
        if key in visited:
            break
        visited.add(key)
        if stop is not None:
            try:
                if cur == stop_at or cur.resolve() == stop:
                    # Only stop if `cur` itself is not a symlink pointing to `stop`.
                    if not cur.is_symlink():
                        break
            except OSError:
                pass
        if cur.is_symlink():
            return True
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def safe_archive_relpath(name: str) -> PurePosixPath | None:
    """Normalize an archive or untrusted relative path to a safe `PurePosixPath`, or None.

    Refuses empty strings, NUL bytes, absolute POSIX or Windows paths, Windows
    drive-prefixed paths (`C:foo`, `C:\\foo`), and any `..` traversal segment.
    """
    if not name or "\x00" in name:
        return None
    if name.startswith(("/", "\\")):
        return None
    win = PureWindowsPath(name)
    if win.drive or win.root:
        return None
    posix = PurePosixPath(name.replace("\\", "/"))
    if posix.is_absolute() or not posix.parts or ".." in posix.parts:
        return None
    cleaned = [part for part in posix.parts if part not in ("", ".")]
    if not cleaned:
        return None
    if len(cleaned[0]) >= 2 and cleaned[0][1] == ":":
        return None
    return PurePosixPath(*cleaned)


def safe_subpath(root: Path, *parts: str, must_exist: bool = False) -> Path | None:
    """Resolve `root / parts...` guaranteeing no symlink traversal or `..` escape.

    Returns None if any segment is empty, `.`, `..`, absolute, contains NUL,
    is a symbolic link, or resolves outside `root.resolve()`.
    """
    try:
        resolved_root = root.resolve()
    except OSError:
        return None
    if root.is_symlink():
        return None

    cur = root
    for raw in parts:
        if not raw or "\x00" in raw:
            return None
        sub = Path(raw)
        if sub.is_absolute() or not sub.parts:
            return None
        for piece in sub.parts:
            if piece in ("", ".", ".."):
                return None
            cur = cur / piece
            try:
                if cur.is_symlink():
                    return None
            except OSError:
                return None

    if must_exist:
        try:
            st = os.lstat(cur)
        except OSError:
            return None
        if stat.S_ISLNK(st.st_mode):
            return None

    try:
        resolved = cur.resolve()
        resolved.relative_to(resolved_root)
    except (OSError, ValueError):
        return None
    return cur


def is_safe_regular_file(path: Path, *, root: Path | None = None) -> bool:
    """Return True iff `path` is a non-symlink regular file strictly inside `root`."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False
    if root is not None:
        if has_symlink_component(path, stop_at=root):
            return False
        try:
            path.resolve().relative_to(root.resolve())
        except (OSError, ValueError):
            return False
    return True


def open_nofollow(path: Path, flags: int, mode: int = 0o600) -> int:
    """Open `path` refusing symbolic links (with `O_NOFOLLOW` where supported)."""
    if path.is_symlink():
        raise PermissionError(f"Refusing to follow symbolic link: {path}")
    return os.open(str(path), flags | _O_NOFOLLOW | _O_BINARY, mode)


def read_bytes_nofollow(
    path: Path,
    *,
    root: Path | None = None,
    max_bytes: int | None = None,
) -> bytes | None:
    """Read a regular file without following symlinks; returns None on refusal or error."""
    if not is_safe_regular_file(path, root=root):
        return None
    try:
        fd = open_nofollow(path, os.O_RDONLY)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        chunks: list[bytes] = []
        remaining = max_bytes
        while True:
            want = 65_536 if remaining is None else min(65_536, remaining)
            if want <= 0:
                break
            chunk = os.read(fd, want)
            if not chunk:
                break
            chunks.append(chunk)
            if remaining is not None:
                remaining -= len(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def read_text_nofollow(
    path: Path,
    *,
    root: Path | None = None,
    encoding: str = "utf-8",
    errors: str = "strict",
    max_bytes: int | None = None,
) -> str | None:
    """Read UTF-8 text from a regular file without following symlinks."""
    raw = read_bytes_nofollow(path, root=root, max_bytes=max_bytes)
    if raw is None:
        return None
    try:
        return raw.decode(encoding, errors=errors)
    except UnicodeDecodeError:
        return None


def ensure_private_dir_nofollow(root: Path, *parts: str, mode: int = 0o700) -> Path:
    """Create nested private directories under `root` without following or chmodding symlinks.

    Raises `PermissionError` if `root` or any traversed segment is a symbolic
    link or resolves outside `root`, or `NotADirectoryError` if a non-directory
    occupies the target path.
    """
    if root.is_symlink():
        raise PermissionError(f"Refusing symlink directory root: {root}")
    root.mkdir(parents=True, exist_ok=True, mode=mode)
    resolved_root = root.resolve()
    try:
        st_root = os.lstat(root)
        if stat.S_ISLNK(st_root.st_mode) or not stat.S_ISDIR(st_root.st_mode):
            raise PermissionError(f"Invalid directory root: {root}")
        os.chmod(root, mode)
    except OSError as exc:
        if isinstance(exc, PermissionError):
            raise

    cur = root
    for raw in parts:
        if not raw or "\x00" in raw:
            raise ValueError(f"Invalid directory segment: {raw!r}")
        sub = Path(raw)
        if sub.is_absolute():
            raise ValueError(f"Absolute segment not allowed: {raw!r}")
        for piece in sub.parts:
            if piece in ("", ".", ".."):
                raise ValueError(f"Unsafe directory segment: {raw!r}")
            cur = cur / piece
            if cur.is_symlink():
                raise PermissionError(f"Refusing to traverse symbolic link: {cur}")
            if cur.exists():
                st = os.lstat(cur)
                if stat.S_ISLNK(st.st_mode):
                    raise PermissionError(f"Refusing to traverse symbolic link: {cur}")
                if not stat.S_ISDIR(st.st_mode):
                    raise NotADirectoryError(f"Not a directory: {cur}")
            else:
                os.mkdir(cur, mode)
            try:
                cur.resolve().relative_to(resolved_root)
            except (OSError, ValueError) as exc:
                raise PermissionError(f"Directory escaped root: {cur}") from exc
            try:
                fd = open_nofollow(cur, os.O_RDONLY)
                try:
                    os.fchmod(fd, mode)
                finally:
                    os.close(fd)
            except (AttributeError, OSError):
                if not cur.is_symlink():
                    try:
                        os.chmod(cur, mode)
                    except OSError:
                        pass
    return cur
