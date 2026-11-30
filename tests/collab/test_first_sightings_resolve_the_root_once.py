"""Fencing every file a store sees for the first time resolves the
project's root once, not twice a file.

The diagnostics log of 18 and 29 November 2026 has four stalls of 3.5 to
5 s, at a load average near 200, inside `flush -> settle_paths ->
resolve_for_write -> realpath`. `resolve_for_write` resolved the root
twice beside the path itself, so a store fencing a hundred files resolved
the same root two hundred times on the event loop.
"""

import pathlib

from nexttex.project import Project
from server.collab.store import CollabStore


def test_a_pass_of_first_sightings_resolves_the_root_once(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / "chapters").mkdir(parents=True)
    (root / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    for n in range(40):
        (root / "chapters" / f"c{n}.tex").write_text(f"Chapter {n}.\n", encoding="utf-8")
    store = CollabStore(Project.open(root))
    store.adopt()
    store.flush()
    live = [r.get("path") for r in store.files.values() if not r.get("trashed")]
    assert len(live) >= 41

    resolved: list[str] = []
    real = pathlib.Path.resolve

    def counting(self, *args, **kwargs):
        resolved.append(str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "resolve", counting)
    store._named.clear()
    store.settle_paths()
    monkeypatch.undo()

    # Every file is a baseline again, each fenced...
    assert set(store._named.values()) == set(live)
    # ...with one resolve of its own and one of the root for the pass.
    assert resolved.count(str(root)) == 1, resolved.count(str(root))
    assert len(resolved) == len(live) + 1
    store.close()
