"""Shared helpers for server-hosted CRDT and comments tests."""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

if "XDG_DATA_HOME" not in os.environ:
    _MADE = tempfile.mkdtemp(prefix="nexttex-collab-tests-")
    os.environ["XDG_DATA_HOME"] = _MADE
    atexit.register(shutil.rmtree, _MADE, ignore_errors=True)

from nexttex.history import History                              # noqa: E402
from nexttex.project import Project                              # noqa: E402
from nexttex.trash import Trash                                  # noqa: E402
from server.collab.store import CollabStore                      # noqa: E402


class Peer:
    """Lightweight local project + CollabStore harness standing in for a ProjectSession."""

    def __init__(self, root: Path, files: dict[str, str] | None = None):
        root.mkdir(parents=True, exist_ok=True)
        if files is None:
            files = {"main.tex": "The chapter.\n"}
        for name, text in files.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        self.project = Project.open(root)
        self.name = root.name.title()
        self.notices: list[str] = []
        self.history = History(self.project.state_dir / "history")
        self.trash = Trash(
            self.project.state_dir / "trash", self.history, self.project.root,
        )
        self.store = CollabStore(self.project, self)
        self.store.adopt()

    def open_documents(self) -> None:
        for file_id, record in self.store.files.items():
            if record.get("kind") == "text":
                self.store.body(file_id)

    def versions(self, relative: str) -> list:
        return self.history.versions(relative)

    def mark_written(self, path) -> None:
        pass

    def note_edit(self, *args) -> None:
        pass

    def schedule_compile(self) -> None:
        pass

    def record_version(
        self, path, text, *, previous=None, by: str = "you",
        why: str = "", op: str = "edit", source: str = "",
    ) -> None:
        relative = self.project.relative(path)
        if previous is not None and not self.history.versions(relative):
            self.history.record(
                relative, previous, by="you", op="create",
                why="as it was when NextTex first saw it",
            )
        self.history.record(
            relative, text, by=by, why=why, op=op, source=source,
        )

    def close(self) -> None:
        self.store.close()
