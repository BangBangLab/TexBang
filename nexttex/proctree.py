"""Ending a process and everything it started, on either platform.

A build is latexmk, which starts the engine and biber; a figure is a
Python that may start more. On POSIX each runs in its own session and the
group is signalled. Windows has no process groups to signal and no
`os.killpg`, and calling it there raised AttributeError out of a build's
timeout: the route answered a 500 and latexmk was left running, which the
owner's laptop showed on 24 September 2026 with a build stuck behind a
MiKTeX dialog. There, `taskkill /T` ends the tree and `/F` does not ask.

A group is not the whole tree. A script can start a child that calls
`setsid` and forks again, and that grandchild is in no group the stop
signals (Q-007). On Linux the script runner makes itself a child
subreaper, so such an orphan stays its descendant rather than going to
init, and `end_tree` walks `/proc` from the root down, freezes what it
finds, walks again for anything forked meanwhile, and ends the lot. On
Windows the runner puts itself in a job object that ends every member when
its last handle closes. macOS has neither, and the group is what it gets.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
from typing import Any


def _parents(proc: str) -> dict[int, list[int]]:
    """Each running pid's children, read from every `/proc/<pid>/stat`."""
    children: dict[int, list[int]] = {}
    try:
        names = os.listdir(proc)
    except OSError:
        return children
    for name in sorted(names, key=lambda n: (len(n), n)):
        if not name.isdigit():
            continue
        try:
            with open(os.path.join(proc, name, "stat"), encoding="utf-8", errors="replace") as stat:
                # The name in brackets may hold spaces and brackets itself,
                # so the fields are counted from the last closing one.
                fields = stat.read().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if len(fields) > 1 and fields[1].isdigit():
            children.setdefault(int(fields[1]), []).append(int(name))
    return children


def _listed_children(pid: int, proc: str) -> list[int] | None:
    """`pid`'s children as the kernel lists them, one file per thread, or
    None where it keeps no such list and the whole table has to be read.

    An empty list for a process that has gone: it has no children left
    to find. A thread that ends between the listing and the read is
    skipped; a thread whose directory is there with no `children` file is
    a kernel built without it."""
    task = os.path.join(proc, str(pid), "task")
    try:
        threads = os.listdir(task)
    except OSError:
        return None if os.path.isdir(os.path.join(proc, str(pid))) else []
    found: list[int] = []
    # In order, the process's own thread first, so a walk is the same walk
    # however the directory happens to list them.
    for thread in sorted(threads, key=lambda name: (len(name), name)):
        try:
            with open(os.path.join(task, thread, "children"), encoding="ascii") as listed:
                found.extend(int(child) for child in listed.read().split())
        except FileNotFoundError:
            if os.path.isdir(os.path.join(task, thread)):
                return None
        except (OSError, ValueError):
            return None
    return found


def descendants(pid: int, *, proc: str = "/proc") -> list[int]:
    """Every process below `pid`, nearest first; empty where there is no
    `/proc` to read.

    From the kernel's own lists of each process's children where it keeps
    them, which is reading the few processes in the build's tree. Reading
    every `/proc/<pid>/stat` instead is a file per process on the machine,
    about 2,500 on the host the diagnostics log comes from, and on 29
    November 2026, at a load average of 184, a cancel spent 4.5 s of the
    event loop doing it. The whole table is still read where the lists
    are missing, and for a tree in which one is."""
    if not pid or pid <= 0:
        return []
    found: list[int] = []
    queue = [pid]
    while queue:
        parent = queue.pop(0)
        listed = _listed_children(parent, proc)
        if listed is None:
            return _descendants_from_table(pid, proc)
        for child in listed:
            if child in found or child == pid:
                continue
            found.append(child)
            queue.append(child)
    return found


def _descendants_from_table(pid: int, proc: str) -> list[int]:
    children = _parents(proc)
    found: list[int] = []
    queue = list(children.get(pid, []))
    while queue:
        child = queue.pop(0)
        if child in found or child == pid:
            continue
        found.append(child)
        queue.extend(children.get(child, []))
    return found


def _signal_each(pids, sig) -> None:
    for pid in pids:
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def signal_tree(pid: int, sig: int, *, platform: str | None = None) -> None:
    """Deliver a POSIX signal (such as `SIGWINCH`) to `pid`, its process group
    when separate from ours, and its Linux `/proc` descendants.

    Bubblewrap runs interactive CLIs under `--new-session --unshare-pid`, so
    `ioctl(TIOCSWINSZ)` updates the PTY window size without delivering
    `SIGWINCH` to the sandboxed child. Signaling descendant host PIDs wakes
    sandboxed TUIs without weakening `--new-session` terminal isolation.
    """
    if not pid or pid <= 0:
        return
    plat = platform or sys.platform
    if plat == "win32":
        return
    below = descendants(pid) if plat.startswith("linux") else []
    signaled_pgid: int | None = None
    try:
        pgid = os.getpgid(pid)
        if pgid != os.getpgrp():
            os.killpg(pgid, sig)
            signaled_pgid = pgid
        else:
            os.kill(pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    if not below:
        return
    extra: list[int] = []
    for child in below:
        if signaled_pgid is not None:
            try:
                if os.getpgid(child) == signaled_pgid:
                    continue
            except (ProcessLookupError, PermissionError, OSError):
                continue
        extra.append(child)
    if extra:
        _signal_each(extra, sig)


def end_tree(pid: int, *, hard: bool = False, platform: str | None = None, run=None) -> None:
    """Ask the tree rooted at `pid` to end, or make it, quietly if it has
    already gone. On Windows it is always made to: a console program there
    has no polite signal from outside its console."""
    if not pid or pid <= 0:
        return
    if (platform or sys.platform) == "win32":
        try:
            (run or subprocess.run)(
                ["taskkill", "/T", "/F", "/PID", str(int(pid))],
                capture_output=True, timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        return
    sig = signal.SIGKILL if hard else signal.SIGTERM
    below: list[int] = []
    if (platform or sys.platform).startswith("linux"):
        # Frozen first, so nothing forks between the walk and the signal;
        # a stopped process still dies of SIGKILL, and one asked to end
        # politely is woken to hear it.
        below = descendants(pid)
        _signal_each(below, signal.SIGSTOP)
        below += [extra for extra in descendants(pid) if extra not in below]
        _signal_each(below, signal.SIGSTOP)
    try:
        pgid = os.getpgid(pid)
        if pgid != os.getpgrp():
            os.killpg(pgid, sig)
        else:
            os.kill(pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    _signal_each(below, sig)
    if not hard:
        _signal_each(below, signal.SIGCONT)


def terminate_process_sync(
    proc: subprocess.Popen,
    *,
    graceful_timeout: float = 3.0,
    hard_timeout: float = 2.0,
    hard_only: bool = False,
) -> int | None:
    """Synchronously terminate a `subprocess.Popen` process tree and wait for exit."""
    if proc.poll() is not None:
        return proc.returncode
    pid = proc.pid
    if not hard_only:
        if pid:
            end_tree(pid, hard=False)
        else:
            try:
                proc.terminate()
            except OSError:
                pass
        try:
            return proc.wait(timeout=graceful_timeout)
        except (subprocess.TimeoutExpired, OSError):
            pass
    if pid:
        end_tree(pid, hard=True)
    else:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        return proc.wait(timeout=hard_timeout)
    except (subprocess.TimeoutExpired, OSError):
        return proc.poll()


async def terminate_tree(
    proc: Any,
    *,
    graceful_timeout: float = 3.0,
    hard_timeout: float = 2.0,
    hard_only: bool = False,
) -> int | None:
    """Asynchronously terminate an `asyncio.subprocess.Process` or `subprocess.Popen` tree."""
    if proc is None:
        return None
    is_popen = isinstance(proc, subprocess.Popen)
    if is_popen:
        if proc.poll() is not None:
            return proc.returncode
    else:
        if proc.returncode is not None:
            return proc.returncode

    pid = getattr(proc, "pid", None)

    async def _wait(timeout: float) -> int | None:
        if is_popen:
            return await asyncio.to_thread(proc.wait, timeout)
        return await asyncio.wait_for(proc.wait(), timeout=timeout)

    if not hard_only:
        if pid:
            end_tree(pid, hard=False)
        else:
            try:
                proc.terminate()
            except (ProcessLookupError, OSError):
                pass
        try:
            return await _wait(graceful_timeout)
        except (asyncio.TimeoutError, subprocess.TimeoutExpired, OSError):
            pass

    if pid:
        end_tree(pid, hard=True)
    else:
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass
    try:
        return await _wait(hard_timeout)
    except (asyncio.TimeoutError, subprocess.TimeoutExpired, OSError):
        return proc.poll() if is_popen else proc.returncode
