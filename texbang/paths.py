"""Protected state directories for TexBang multi-user data.

All paths derive from `nexttex.paths.state_home()` so tests redirecting
`XDG_DATA_HOME` automatically isolate every database, key and backup.
"""

from __future__ import annotations

import os
from pathlib import Path

from nexttex.paths import state_home


def _ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def texbang_state_dir() -> Path:
    """Root directory holding TexBang SQLite state, SSH keys and backups."""
    override = os.environ.get("TEXBANG_STATE_DIR", "").strip()
    base = Path(override).expanduser() if override else (state_home() / "texbang")
    return _ensure_private_dir(base)


def db_path() -> Path:
    """Location of the primary SQLite database."""
    return texbang_state_dir() / "texbang.db"


def ssh_dir() -> Path:
    """Private directory for per-user and per-project SSH keys and known_hosts."""
    return _ensure_private_dir(texbang_state_dir() / "ssh")


def ssh_keys_dir() -> Path:
    """Directory holding isolated Ed25519 private keys."""
    return _ensure_private_dir(ssh_dir() / "keys")


def ssh_known_hosts_dir() -> Path:
    """Directory holding isolated per-user known_hosts files."""
    return _ensure_private_dir(ssh_dir() / "known_hosts")


def backups_dir() -> Path:
    """Directory for online SQLite backup snapshots."""
    return _ensure_private_dir(texbang_state_dir() / "backups")
