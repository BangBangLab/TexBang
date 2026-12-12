"""Dependencies recorded by TeX for a single, isolated run."""

from __future__ import annotations

from collections.abc import Iterable
import hashlib
import os
from pathlib import Path


def recorded_inputs(recorder: Path, root: Path, workdir: Path, entry: Path) -> set[Path]:
    """Return project-relative inputs. Incomplete evidence cannot validate a cache."""
    root = root.resolve()
    base = workdir
    inputs: set[Path] = set()
    found = False
    for line in recorder.read_text(encoding="utf-8").splitlines():
        if line.startswith("PWD "):
            base = Path(line[4:].strip('"'))
            if not base.is_absolute():
                raise ValueError("Invalid recorder working directory")
        elif line.startswith("INPUT "):
            raw = base / line[6:].strip('"')
            path = raw.resolve()
            if path == entry:
                found = True
            elif path.is_relative_to(root):
                if not path.is_file() or path != Path(os.path.abspath(raw)):
                    raise ValueError("Unstable local input")
                inputs.add(path.relative_to(root))
            elif raw.is_relative_to(root):
                raise ValueError("Unresolved project input")
    if not found:
        raise ValueError("Recorder did not see the temporary entry")
    return inputs


def names_digest(paths: Iterable[Path]) -> str:
    """A new name may shadow an input, or satisfy a conditional TeX lookup."""
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(os.fsencode(path) + b"\0")
    return digest.hexdigest()
