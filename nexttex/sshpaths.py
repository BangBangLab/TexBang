"""Identify an SSH working tree without trusting files supplied by the project."""

import hashlib
import json
import os
import re
from pathlib import Path


def workspace() -> Path:
    return Path(os.environ.get("OMNITEX_ROOT") or Path(__file__).resolve().parents[2])


def projects_root() -> Path:
    return workspace() / ".omnitex" / "ssh-projects"


def directory_for(alias: str, path: str) -> Path:
    key = hashlib.sha256((alias + "\0" + path).encode()).hexdigest()
    return projects_root() / key


def container(root: Path) -> Path | None:
    parent = root.parent
    if root.name == "source" and re.fullmatch(r"[a-f0-9]{64}", parent.name) and parent.parent == projects_root():
        return parent
    return None


def origin(root: Path) -> dict:
    parent = container(root)
    if parent is None:
        return {}
    try:
        data = json.loads((parent / "origin.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return {"source": {"kind": "ssh", "alias": data["alias"], "path": data["path"]}}
