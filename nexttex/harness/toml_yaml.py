"""Safe, structure-preserving TOML and DSH YAML configuration editing helpers.

Pure string-level helpers with zero filesystem I/O so `config_store.py` stays
focused on per-harness storage paths and security invariants.
"""

from __future__ import annotations

import json
import re
from typing import Sequence

_TOML_SECTION_RE = re.compile(r"^\s*\[(.+)\]\s*$")
_TOML_KV_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*=\s*(.*)$")
_TOP_YAML_ID_RE = re.compile(r"^-\s+id:\s*(['\"]?)([^'\"\s#]+)\1\s*(?:#.*)?$")
_TOP_YAML_ITEM_RE = re.compile(r"^-\s+")


def toml_quote(value: str) -> str:
    return json.dumps(value)


def _scan_toml_delimiters(line: str, in_multiline: str | None, bracket_depth: int) -> tuple[str | None, int]:
    """Track triple-quoted strings and array/inline-table bracket depth across TOML lines."""
    i = 0
    n = len(line)
    in_single_line: str | None = None
    while i < n:
        if in_multiline is not None:
            if line.startswith(in_multiline, i):
                in_multiline = None
                i += 3
                continue
            if in_multiline == '"""' and line[i] == "\\":
                i += 2
                continue
            i += 1
            continue
        ch = line[i]
        if in_single_line is not None:
            if in_single_line == '"' and ch == "\\":
                i += 2
                continue
            if ch == in_single_line:
                in_single_line = None
            i += 1
            continue
        if ch == "#":
            break
        if line.startswith('"""', i) or line.startswith("'''", i):
            in_multiline = line[i : i + 3]
            i += 3
            continue
        if ch in ('"', "'"):
            in_single_line = ch
            i += 1
            continue
        if ch in ("[", "{"):
            bracket_depth += 1
        elif ch in ("]", "}") and bracket_depth > 0:
            bracket_depth -= 1
        i += 1
    return in_multiline, bracket_depth


def split_toml_sections(raw: str) -> tuple[list[str], list[tuple[str, list[str]]]]:
    """Split TOML text into top-level lines and ordered `(section_header, lines)` pairs.

    Multi-line strings and multi-line arrays (`[` ... `]`) are tracked so a line
    like `["a"]` inside an array is never mistaken for a `[section]` header.
    """
    top: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    current_name: str | None = None
    current_lines: list[str] = []
    in_multiline: str | None = None
    bracket_depth = 0

    for line in raw.splitlines():
        if in_multiline is None and bracket_depth == 0:
            match = _TOML_SECTION_RE.match(line)
            if match:
                if current_name is not None:
                    sections.append((current_name, current_lines))
                current_name = match.group(1).strip()
                current_lines = []
                continue
        if current_name is None:
            top.append(line)
        else:
            current_lines.append(line)
        in_multiline, bracket_depth = _scan_toml_delimiters(line, in_multiline, bracket_depth)

    if current_name is not None:
        sections.append((current_name, current_lines))
    return top, sections


def _iter_toml_entries(lines: list[str]) -> list[tuple[str | None, str, list[str]]]:
    """Group TOML section lines into `(key_or_none, first_rhs, raw_lines)` entries."""
    entries: list[tuple[str | None, str, list[str]]] = []
    idx = 0
    total = len(lines)
    while idx < total:
        line = lines[idx]
        m = _TOML_KV_RE.match(line)
        if not m:
            entries.append((None, "", [line]))
            idx += 1
            continue
        key = m.group(1)
        rhs = m.group(2)
        chunk = [line]
        in_ml, depth = _scan_toml_delimiters(rhs, None, 0)
        idx += 1
        while idx < total and (in_ml is not None or depth > 0):
            nxt = lines[idx]
            chunk.append(nxt)
            in_ml, depth = _scan_toml_delimiters(nxt, in_ml, depth)
            idx += 1
        entries.append((key, rhs.strip(), chunk))
    return entries


def toml_has_key(lines: list[str], key: str) -> bool:
    return any(k == key for k, _rhs, _chunk in _iter_toml_entries(lines))


def toml_set_key(lines: list[str], key: str, raw_value: str) -> list[str]:
    out: list[str] = []
    replaced = False
    for k, _rhs, chunk in _iter_toml_entries(lines):
        if k == key:
            if not replaced:
                out.append(f"{key} = {raw_value}")
                replaced = True
            continue
        out.extend(chunk)
    if not replaced:
        out.append(f"{key} = {raw_value}")
    return out


def toml_remove_key(
    lines: list[str],
    key: str,
    *,
    only_if_value: str | None = None,
) -> list[str]:
    out: list[str] = []
    for k, rhs, chunk in _iter_toml_entries(lines):
        if k == key and (only_if_value is None or (len(chunk) == 1 and rhs == only_if_value)):
            continue
        out.extend(chunk)
    return out


def render_toml(top: list[str], sections: list[tuple[str, list[str]]]) -> str:
    chunks: list[str] = []
    clean_top = [l for l in top if l.strip()]
    if clean_top:
        chunks.append("\n".join(clean_top))
    for name, body in sections:
        clean_body = [l for l in body if l.strip()]
        block = [f"[{name}]", *clean_body]
        chunks.append("\n".join(block))
    return ("\n\n".join(chunks) + "\n") if chunks else ""


def _parse_yaml_scalar(raw_val: str) -> str:
    val = raw_val.strip()
    if not val:
        return ""
    try:
        parsed = json.loads(val)
        if isinstance(parsed, str):
            return parsed.strip()
    except ValueError:
        pass
    return val.strip("'\"")


def read_yaml_plugin_field(text: str, plugin_id: str, field_name: str) -> str:
    """Read a scalar field under a top-level `- id: <plugin_id>` YAML list entry."""
    in_target = False
    prefix = f"{field_name}:"
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        top_match = _TOP_YAML_ID_RE.match(line)
        if top_match:
            in_target = top_match.group(2) == plugin_id
            continue
        if _TOP_YAML_ITEM_RE.match(line):
            in_target = False
            continue
        if in_target:
            stripped = line.strip()
            if stripped.startswith(prefix):
                return _parse_yaml_scalar(stripped[len(prefix) :])
    return ""


def upsert_dsh_patch_yaml(
    raw: str,
    entries: Sequence[tuple[str, list[str]]],
) -> str:
    """Update or append top-level `- id: ...` blocks in `cordis.patch.yml`.

    Preserves every other user-configured plugin entry and safely handles
    indented nested lists (`  - ...`) inside `config:` blocks because only
    column-0 `- ` lines start a new top-level YAML list element.
    """
    stripped_noncomment = "\n".join(
        line
        for line in raw.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ).strip()

    if not stripped_noncomment or stripped_noncomment == "[]":
        blocks = ["\n".join(block_lines) for _pid, block_lines in entries]
        return ("\n\n".join(blocks) + "\n") if blocks else ""

    lines = raw.splitlines()
    # Split into `(header_lines, [(id_or_none, item_lines), ...])`.
    preamble: list[str] = []
    items: list[tuple[str | None, list[str]]] = []
    idx = 0
    while idx < len(lines) and not _TOP_YAML_ITEM_RE.match(lines[idx]):
        preamble.append(lines[idx])
        idx += 1

    while idx < len(lines):
        start = idx
        top_match = _TOP_YAML_ID_RE.match(lines[start])
        item_id = top_match.group(2) if top_match else None
        idx += 1
        while idx < len(lines) and not _TOP_YAML_ITEM_RE.match(lines[idx]):
            idx += 1
        block = list(lines[start:idx])
        while block and not block[-1].strip():
            block.pop()
        items.append((item_id, block))

    by_id = {pid: list(block_lines) for pid, block_lines in entries}
    seen_ids: set[str] = set()
    updated_items: list[list[str]] = []
    for item_id, block in items:
        if item_id is not None and item_id in by_id:
            if item_id not in seen_ids:
                updated_items.append(by_id[item_id])
                seen_ids.add(item_id)
        else:
            updated_items.append(block)

    for pid, block_lines in entries:
        if pid not in seen_ids:
            updated_items.append(list(block_lines))
            seen_ids.add(pid)

    while preamble and not preamble[-1].strip():
        preamble.pop()

    parts: list[str] = []
    if preamble:
        parts.append("\n".join(preamble))
    for block in updated_items:
        parts.append("\n".join(block))
    return ("\n\n".join(parts) + "\n") if parts else ""
