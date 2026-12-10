"""Controlled Git `pre-receive` hook invoked by TexBang's temporary staging bare repo.

Reads `<old_sha> <new_sha> <refname>` lines from stdin, enforces single active branch
updates, fast-forward only pushes, no branch deletes, and validates every tree entry
through `server.git_ssh_sync.validate_pushed_tree`.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from server.git_ssh_sync import (
    GitSyncError,
    MAX_GIT_PUSH_FILE_BYTES,
    MAX_GIT_PUSH_TOTAL_BYTES,
    ZERO_SHA,
    validate_pushed_tree,
)


def _fail(message: str) -> int:
    sys.stderr.write(f"TexBang rejected push: {message}\n")
    sys.stderr.flush()
    return 1


def main() -> int:
    expected_branch = os.environ.get("TEXBANG_GIT_EXPECTED_BRANCH", "").strip()
    expected_head = os.environ.get("TEXBANG_GIT_EXPECTED_HEAD", "").strip()
    max_file = int(os.environ.get("TEXBANG_GIT_MAX_FILE_BYTES", str(MAX_GIT_PUSH_FILE_BYTES)))
    max_total = int(os.environ.get("TEXBANG_GIT_MAX_TOTAL_BYTES", str(MAX_GIT_PUSH_TOTAL_BYTES)))

    if not expected_branch or not expected_head:
        return _fail("Missing TexBang pre-receive verification context.")

    expected_ref = f"refs/heads/{expected_branch}"
    bare_dir = Path.cwd()
    lines = [line.strip() for line in sys.stdin.read().splitlines() if line.strip()]
    if not lines:
        return 0
    if len(lines) != 1:
        return _fail(f"Push only the active branch '{expected_branch}' (multiple ref updates are not allowed).")

    parts = lines[0].split()
    if len(parts) != 3:
        return _fail("Malformed ref update line.")
    old_sha, new_sha, refname = parts

    if refname != expected_ref:
        return _fail(
            f"Only branch '{expected_branch}' is accepted. Run: git push origin HEAD:{expected_branch}"
        )
    if new_sha == ZERO_SHA:
        return _fail(f"Deleting branch '{expected_branch}' is not allowed.")
    if old_sha != expected_head:
        return _fail("Remote project has newer edits. Run 'git pull' to merge them before pushing.")

    ff = subprocess.run(
        ["git", "merge-base", "--is-ancestor", expected_head, new_sha],
        cwd=bare_dir,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
    )
    if ff.returncode != 0:
        return _fail("Non-fast-forward push rejected. Run 'git pull' to merge TexBang edits first.")

    try:
        validate_pushed_tree(bare_dir, new_sha, max_file_bytes=max_file, max_total_bytes=max_total)
    except GitSyncError as exc:
        return _fail(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
