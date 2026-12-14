"""Conversion-only support for the bilingual XJTU thesis class."""

from __future__ import annotations

import re
from contextlib import contextmanager
from html import escape, unescape
from pathlib import Path

from .texscan import strip_comments_bytes

_CLASS = re.compile(rb"\\documentclass\s*(?:\[[^]]*\]\s*)?\{\s*XJTU-thesis\s*\}")
# Use same-width names so source coordinates also match on the edited lines.
_FIELDS = {b"title": b"nxttl", b"author": b"nxauth"}
_DECLARATION = re.compile(rb"(?m)^([ \t]*)\\(title|author)(?=\s*\{)")
_HEADING = re.compile(
    r'<section id="([\w.:-]+)" class="ltx_(?:chapter|section|subsection|appendix|bibliography)\b[^"]*"[^>]*>'
    r'\s*<h([234])\b[^>]*>(.*?)</h\2>', re.S,
)
_EMPTY_TOC = re.compile(r'\s*<div\b[^>]*>\s*<p\b[^>]*>(声明|Declarations)</p>')
_TRANSLATION = re.compile(
    r'^\s*\\x(?:chapter|section|subsection)\s*\{([^{}%\\]+)\}\s*\{([^{}%\\]+)\}', re.M,
)


@contextmanager
def prepare(main: Path, root: Path, digests: dict[Path, bytes]):
    """Let the class expand its own two-argument title and author commands.

    Oxide reserves the standard names for one-argument article metadata.
    Only change copies in a private snapshot. Restore before map validation.
    """
    cls = main.with_name("XJTU-thesis.cls")
    if not cls.is_file():
        cls = root / cls.name
    if not cls.is_file():
        yield False
        return
    source = main.read_bytes()
    preamble, begin, body = source.partition(br"\begin{document}")
    if not begin or not _CLASS.search(strip_comments_bytes(preamble)):
        yield False
        return
    original = cls.read_bytes()
    patched = original
    for name, alias in _FIELDS.items():
        definition = br"\renewcommand{\%s}[2]" % name
        if definition not in original or b"\\" + alias in original + source:
            yield False
            return
        patched = patched.replace(definition, br"\newcommand{\%s}[2]" % alias)
    renamed = _DECLARATION.sub(lambda m: m[1] + b"\\" + _FIELDS[m[2]], preamble)
    try:
        for path in (main, cls):
            digests.pop(path.relative_to(root), None)
        cls.write_bytes(patched)
        main.write_bytes(renamed + begin + body)
        yield True
    finally:
        main.write_bytes(source)
        cls.write_bytes(original)


def _translations(sources: list[Path]) -> dict[str, str]:
    # Only use unambiguous literal pairs from the converter's verified inputs.
    names: dict[str, str] = {}
    for path in sources:
        for match in _TRANSLATION.finditer(path.read_text(encoding="utf-8")):
            name, translation = (s.strip() for s in match.groups())
            if names.setdefault(name, translation) != translation:
                names[name] = ""
    return names


def present(html: str, sources: list[Path]) -> str:
    """Fill only oxide's empty contents lists, preserving the surrounding markup."""
    html = html.replace('<article class="ltx_document"', '<article class="ltx_document texbang-thesis"', 1)
    entries = []
    placeholders = []
    for heading in _HEADING.finditer(html):
        anchor, level, markup = heading.groups()
        label = " ".join(unescape(re.sub(r"<[^>]*>", "", markup)).split())
        if label.replace(" ", "") in {"目录", "CONTENTS"}:
            empty = _EMPTY_TOC.match(html, heading.end())
            if empty:
                placeholders.append(empty)
        elif label and (level == "2" or re.match(r"\d+\.\d+", label)):
            entries.append((anchor, level, label))
    if not placeholders or not entries:
        return html
    translations = _translations(sources)
    for empty in reversed(placeholders):
        links = []
        for anchor, level, label in entries:
            if empty[1] == "Declarations":
                number, _, title = label.partition(" ")
                if number[:1].isdigit() and translations.get(title):
                    label = f"{number} {translations[title]}"
            links.append(f'<a class="thesis-level-{level}" href="#{anchor}">{escape(label)}</a>')
        a, b = empty.span(1)
        html = html[:a] + '<span class="thesis-contents">' + "\n".join(links) + "</span>" + html[b:]
    return html
