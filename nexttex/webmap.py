"""Project-local source locations for one immutable HTML build."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .project import is_control_path


SOURCE_RECORD = re.compile(r"Info:source-map:source \[([0-9]+)\] (.+)")


def source_candidate(relative: Path) -> bool:
    # TeX also accepts extensionless chapter files and explicit .inc includes.
    return (relative.suffix.lower() in {"", ".tex", ".ltx", ".inc"}
            and not any(part.startswith(".") for part in relative.parts)
            and not is_control_path(relative))


def private_map(build: Path, document: str) -> Path:
    # Lookups for a different main document cannot address this file, even if
    # both documents include the same chapter. No path from the request is joined.
    key = hashlib.sha256(document.encode("utf-8")).hexdigest()
    return build / f"source-map-{key}.json"


def _line_fingerprint(line: bytes) -> str:
    value = 0xCBF29CE484222325
    for octet in line:
        value = ((value ^ octet) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{value:016x}"


def publish(stage: Path, published: Path, build_id: str, document: str,
            inputs: dict[Path, bytes], *, indirect: tuple[Path, ...] = ()) -> None:
    """Decode oxide's private file table against the inputs copied before conversion."""
    snapshot = (stage / "source").resolve()
    records: dict[str, str | None] = {}
    with (stage / "source-map.log").open(encoding="utf-8", errors="replace") as log:
        for line in log:
            row = SOURCE_RECORD.fullmatch(line.rstrip("\n"))
            if row:
                tag, name = row.groups()
                records[tag] = name if records.get(tag, name) == name else None

    # Some classes load editable definitions without emitting a source
    # tag for them. Verify these just like tagged inputs, but keep them
    # separate from the converter's public navigation targets.
    for i, relative in enumerate(indirect):
        records[f"indirect-{i}"] = str(snapshot / relative)
    sources = {}
    for tag, name in records.items():
        if not name:
            continue
        path = Path(name)
        if not path.is_relative_to(snapshot):
            continue
        relative = path.relative_to(snapshot)
        original = inputs.get(relative)
        if original is None or not path.is_file() or path.resolve() != path:
            continue
        raw = path.read_bytes()
        if hashlib.sha256(raw).digest() != original:
            continue
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        # Match the editor's LF buffer, including its final empty line.
        content = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        sources[tag] = {
            "path": relative.as_posix(),
            "sha256": hashlib.sha256(content).hexdigest(),
            "lines": [_line_fingerprint(line) for line in content.split(b"\n")],
        }
    data = {"version": 1, "build": build_id, "document": document, "sources": sources}
    if indirect:
        data["indirect"] = [sources.pop(k) for k in list(sources) if k.startswith("indirect-")]
    private_map(published, document).write_text(
        json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
