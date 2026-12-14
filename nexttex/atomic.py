"""Writing a file without ever leaving it half-written.

The idiom -- write a sibling temp file, then rename it over the target --
appeared eight times across three modules, each copy slightly different and
none of them cleaning up after itself.  When the target turned out to be a
directory, the rename raised, the request became a 500, and the temp file
stayed in the project where the file tree would show it.
"""

from __future__ import annotations

from contextlib import contextmanager
from collections.abc import Iterator
import os
from pathlib import Path
import secrets

SUFFIX = ".nexttex-tmp"
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)
_REAL_PATH_OPEN = Path.open


class NotAFile(Exception):
    """The target exists and is not something we can write over."""


def _flush_to_disk(handle) -> None:
    """Get what has been written all the way onto the disk.

    Renaming over a target is atomic against this process dying, which is
    what the rest of this module is about, and it says nothing at all about
    the machine losing power.  Without this the rename can be on disk while
    the bytes it points at are still in the page cache, and the file comes
    back afterwards existing, the right length, and full of zeroes.
    """
    handle.flush()
    os.fsync(handle.fileno())


def _flush_directory(directory: Path) -> None:
    """Make the rename itself survive a power loss, where that is possible.

    Flushing the file covers its contents; this covers the directory entry
    that points at it.  Allowed to fail quietly, because failing means the
    target comes back as it was *before* the write, which is a safe outcome
    rather than a corrupt one, and because a directory cannot be opened for
    reading on Windows at all.
    """
    if not hasattr(os, "O_DIRECTORY"):
        return
    try:
        handle = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(handle)
    except OSError:
        pass
    finally:
        os.close(handle)


def write_atomically(
    target: Path,
    data: str | bytes,
    *,
    encoding: str = "utf-8",
    mode: int | None = None,
    durable: bool = True,
) -> None:
    """Replace `target` with `data`, or leave it exactly as it was.

    `durable=False` skips the flushes to disk, for a cache that is
    rebuilt when it is lost: still atomic against this process dying, not
    against the machine losing power. An fsync per file was most of what
    a Windows laptop spent noting thousands of sync checkpoints.

    `mode` is applied to the temporary file *before* the rename, so a file
    that holds a credential is never readable by anyone else, not even for
    the instant between being written and being chmod'ed.
    """
    if target.is_symlink():
        raise NotAFile(f"{target.name} is a symbolic link, not a plain file")
    if target.is_dir():
        raise NotAFile(f"{target.name} is a folder, not a file")
    target.parent.mkdir(parents=True, exist_ok=True)
    create_mode = 0o666 if mode is None else mode

    def _safe_opener(path: str, _flags: int) -> int:
        return os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_BINARY,
            create_mode,
        )

    temp: Path | None = None
    path_open_patched = Path.open is not _REAL_PATH_OPEN
    for _ in range(16):
        candidate = target.with_name(f".{target.name}.{secrets.token_hex(6)}{SUFFIX}")
        try:
            # Always create the scratch file with `O_CREAT | O_EXCL | O_NOFOLLOW`
            # so a planted symlink can never be followed or overwritten.
            if path_open_patched:
                fd = _safe_opener(str(candidate), 0)
                os.close(fd)
                try:
                    if isinstance(data, str):
                        handle = candidate.open("w", encoding=encoding)
                    else:
                        handle = candidate.open("wb")
                except BaseException:
                    candidate.unlink(missing_ok=True)
                    raise
            elif isinstance(data, str):
                handle = open(candidate, "w", encoding=encoding, opener=_safe_opener)
            else:
                handle = open(candidate, "wb", opener=_safe_opener)
            temp = candidate
            break
        except FileExistsError:
            continue
    if temp is None:
        raise OSError(f"could not allocate temporary file beside {target}")

    try:
        with handle:
            if mode is not None and hasattr(os, "fchmod"):
                try:
                    os.fchmod(handle.fileno(), mode)
                except OSError:
                    pass
            handle.write(data)
            if durable:
                _flush_to_disk(handle)
        if mode is not None and not hasattr(os, "fchmod"):
            temp.chmod(mode)
        # `os.replace` by name rather than `Path.replace`: on 3.10 pathlib
        # bound the function at import, so a test watching the order of
        # the rename against the two fsyncs could not see it there.
        os.replace(temp, target)
        if durable:
            _flush_directory(target.parent)
    except BaseException:
        # Never leave the scratch file behind: the tree would show it, and
        # the next save would trip over it.
        temp.unlink(missing_ok=True)
        raise


@contextmanager
def atomic_temp_path(
    target: Path,
    *,
    mode: int | None = None,
    durable: bool = False,
) -> Iterator[Path]:
    """Yield a sibling scratch file and atomically replace `target` on exit.

    Use this when the caller streams bytes or hands a path to an external
    writer (`zipfile.ZipFile`, `sqlite3.Connection.backup`, `fontTools`, or
    `shutil.copyfile`) instead of buffering the full payload in memory.
    """
    if target.is_symlink():
        raise NotAFile(f"{target.name} is a symbolic link, not a plain file")
    if target.is_dir():
        raise NotAFile(f"{target.name} is a folder, not a file")
    target.parent.mkdir(parents=True, exist_ok=True)
    create_mode = 0o666 if mode is None else mode
    temp: Path | None = None
    for _ in range(16):
        candidate = target.with_name(f".{target.name}.{secrets.token_hex(6)}{SUFFIX}")
        try:
            fd = os.open(
                candidate,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_BINARY,
                create_mode,
            )
            try:
                if mode is not None and hasattr(os, "fchmod"):
                    try:
                        os.fchmod(fd, mode)
                    except OSError:
                        pass
            finally:
                os.close(fd)
            temp = candidate
            break
        except FileExistsError:
            continue
    if temp is None:
        raise OSError(f"could not allocate temporary file beside {target}")

    try:
        yield temp
        if mode is not None:
            try:
                temp.chmod(mode)
            except OSError:
                pass
        if durable:
            try:
                with temp.open("rb") as handle:
                    os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(temp, target)
        if durable:
            _flush_directory(target.parent)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def read_text(target: Path) -> str | None:
    """The file's text, or None if it cannot be read as text."""
    try:
        return target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def read_bytes(target: Path) -> bytes | None:
    """The file's exact bytes, or None if it cannot be read at all.

    What `read_text` is for a chapter, this is for a figure: a version of
    a PNG that has been through a UTF-8 decode is not that PNG any more.
    """
    try:
        return target.read_bytes()
    except OSError:
        return None


def unique_name(target: Path, tag: str = "", *, directory: bool | None = None) -> Path:
    """A path beside `target` that nothing occupies yet.

    One rule, in one place, because the string it produces is quoted back
    to the user before the file is written -- the upload chooser says "the
    new one comes in as plot (2).png" and then the server has to actually
    call it that.  Two implementations of this would drift, and the drift
    would be a sentence that lies.

    `tag` names why the copy exists: the trash restores as
    `plot (restored).png`, an upload that keeps both writes `plot (2).png`.

    A folder's name is not a stem and a suffix: `v1.2` is the whole name,
    and splitting it the way a file's is split gave `v1 (copy).2`.  So
    `directory` says which rule applies; left unsaid, the path on disk is
    asked, which is right for a copy beside something that exists and
    wrong for a restore into a name something else now occupies, where
    the caller knows and says.
    """
    if directory is None:
        directory = target.is_dir()
    if directory:
        stem, suffix = target.name, ""
    else:
        stem, suffix = target.stem, target.suffix
    inside = f" ({tag})" if tag else " (2)"
    candidate = target.with_name(f"{stem}{inside}{suffix}")
    index = 2 if tag else 3
    while candidate.exists():
        inside = f" ({tag} {index})" if tag else f" ({index})"
        candidate = target.with_name(f"{stem}{inside}{suffix}")
        index += 1
    return candidate
