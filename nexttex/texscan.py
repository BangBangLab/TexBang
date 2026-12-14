"""Shared low-level LaTeX source scanning primitives.

Centralizes escape-aware comment detection/stripping, balanced brace/bracket
scanning, environment indexing, canonical environment families, and NFKC
alphanumeric folding so every engine analyzer agrees on TeX lexical rules.
"""

from __future__ import annotations

import re
import unicodedata

TABLE_ENVS: frozenset[str] = frozenset({
    "tabular", "tabular*", "tabularx", "longtable", "array",
})
FLOAT_TABLE_ENVS: frozenset[str] = frozenset({
    "table", "table*", "sidewaystable", "subtable", "wraptable",
})
FLOAT_FIGURE_ENVS: frozenset[str] = frozenset({
    "figure", "figure*", "sidewaysfigure", "subfigure", "wrapfigure", "SCfigure",
})
DISPLAY_MATH_ENVS: frozenset[str] = frozenset({
    "equation", "equation*", "align", "align*", "gather", "gather*",
    "multline", "multline*", "flalign", "flalign*", "alignat", "alignat*",
    "eqnarray", "eqnarray*", "displaymath",
})
MATH_ENVS: frozenset[str] = DISPLAY_MATH_ENVS | frozenset({"math"})
STRUCTURAL_FLOAT_ENVS: frozenset[str] = (
    FLOAT_TABLE_ENVS | FLOAT_FIGURE_ENVS | frozenset({"tikzpicture"})
)

ENV_EDGE = re.compile(r"\\(begin|end)\s*\{([A-Za-z@]+\*?)\}")
_GROUP_TOKEN = re.compile(r"\\.|%[^\n]*|[{}\[\]]")
_GROUP_TOKEN_LITERAL = re.compile(r"\\.|[{}\[\]]")


def is_escaped(text: str, pos: int, line_start: int = 0) -> bool:
    """Whether the character at `pos` is preceded by an odd run of backslashes."""
    slashes = 0
    back = pos - 1
    while back >= line_start and text[back] == "\\":
        slashes += 1
        back -= 1
    return slashes % 2 == 1


def comment_start(line: str) -> int | None:
    """Index of the first unescaped `%` in `line`, or None if none."""
    index = line.find("%")
    while index != -1:
        if not is_escaped(line, index, 0):
            return index
        index = line.find("%", index + 1)
    return None


def is_live(text: str, line_start: int, at: int) -> bool:
    """Whether `at` has no unescaped `%` between `line_start` and `at`."""
    index = text.find("%", line_start, at)
    while index != -1:
        if not is_escaped(text, index, line_start):
            return False
        index = text.find("%", index + 1, at)
    return True


def strip_comments(text: str, *, preserve_length: bool = True) -> str:
    """Blank or remove unescaped `%` comments on every line, preserving newlines."""
    lines = text.split("\n")
    for idx, line in enumerate(lines):
        cut = comment_start(line)
        if cut is not None:
            lines[idx] = (
                line[:cut] + " " * (len(line) - cut)
                if preserve_length
                else line[:cut]
            )
    return "\n".join(lines)


def strip_comments_bytes(data: bytes) -> bytes:
    """Remove unescaped `%` comments from each line in raw TeX bytes."""
    out: list[bytes] = []
    for raw_line in data.splitlines(keepends=True):
        ending = b""
        body = raw_line
        if body.endswith(b"\r\n"):
            body, ending = body[:-2], b"\r\n"
        elif body.endswith((b"\n", b"\r")):
            body, ending = body[:-1], body[-1:]
        pos = body.find(b"%")
        while pos != -1:
            slashes = 0
            back = pos - 1
            while back >= 0 and body[back] == 0x5C:
                slashes += 1
                back -= 1
            if slashes % 2 == 0:
                body = body[:pos]
                break
            pos = body.find(b"%", pos + 1)
        out.append(body + ending)
    return b"".join(out)


def group_end(
    text: str,
    at: int,
    *,
    limit: int | None = None,
    not_found: int | None = None,
    skip_comments: bool = True,
) -> int:
    """Return the index one past the `{...}` or `[...]` group opening at `at`.

    Honors arbitrary backslash escapes (so `\\}` closes the group while `\\}`
    with an odd backslash count does not). Skips `%` line comments unless
    `skip_comments=False` (used for verbatim/URL groups like `\\url{...%20...}`).
    Returns `at` (or `not_found` when specified) if `at` does not open a group
    or never closes within `limit`.
    """
    fallback = at if not_found is None else not_found
    opener = text[at : at + 1]
    if opener not in ("{", "["):
        return fallback
    closer = "}" if opener == "{" else "]"
    stop = len(text) if limit is None else min(len(text), at + limit)
    depth = 0
    brace_depth = 0
    pattern = _GROUP_TOKEN if skip_comments else _GROUP_TOKEN_LITERAL
    for token in pattern.finditer(text, at, stop):
        sym = token[0]
        if opener == "[":
            if sym == "{":
                brace_depth += 1
                continue
            if sym == "}":
                brace_depth = max(0, brace_depth - 1)
                continue
            if brace_depth > 0:
                continue
        if sym == opener:
            depth += 1
        elif sym == closer:
            depth -= 1
            if depth == 0:
                return token.end()
    return fallback


def balanced_group(text: str, start: int, *, limit: int = 500) -> str:
    """Return the inner text of the `{...}` group opening at `start`, or `""`."""
    if start < 0 or start >= len(text) or text[start] != "{":
        return ""
    end = group_end(text, start, limit=limit)
    if end <= start + 1:
        return ""
    return text[start + 1 : end - 1]


def read_braced_groups(text: str, start: int) -> list[str]:
    """Read top-level `{...}` children inside the `{...}` block opening at `start`."""
    out: list[str] = []
    depth = 0
    i = start + 1
    begin = -1
    length = len(text)
    while i < length:
        char = text[i]
        if char == "\\":
            i += 2
            continue
        if char == "{":
            if depth == 0:
                begin = i + 1
            depth += 1
        elif char == "}":
            if depth == 0:
                break
            depth -= 1
            if depth == 0:
                out.append(text[begin:i])
        elif depth == 0 and char == "\n":
            break
        i += 1
    return out


def index_environments(text: str) -> list[dict]:
    """Index every balanced `\\begin{...}` / `\\end{...}` environment in `text`."""
    stack: list[tuple[str, int, int]] = []
    found: list[dict] = []
    for match in ENV_EDGE.finditer(text):
        edge, name = match.group(1), match.group(2)
        if edge == "begin":
            stack.append((name, match.start(), match.end()))
            continue
        for depth in range(len(stack) - 1, -1, -1):
            if stack[depth][0] == name:
                open_name, start, inner_start = stack[depth]
                del stack[depth:]
                found.append({
                    "name": open_name,
                    "start": start,
                    "inner_start": inner_start,
                    "inner_end": match.start(),
                    "end": match.end(),
                })
                break
    found.sort(key=lambda entry: entry["start"])
    return found


def fold_alnum(text: str) -> str:
    """NFKC-normalize, casefold, and keep only alphanumeric characters."""
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())
