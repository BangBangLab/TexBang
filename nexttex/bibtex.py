"""Shared BibTeX parsing, DOI normalization, LaTeX name folding, and title protection.

Centralizes the `.bib` scanning and normalization logic that used to be
reimplemented across `bibcheck`, `bibfix`, `published`, `paperpdfs`,
`vendor/verify_bib`, and `vendor/bib_from_doi`. Pure standard library so
every caller can depend on it without pulling in network or font packages.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterator

#: An entry head, `@type{key,`.
HEAD = re.compile(r"@(\w+)\s*\{\s*([^,\s]+)\s*,")
FIELD = re.compile(r"(\w[\w-]*)\s*=\s*")
#: BibTeX directives that are not bibliographic entries.
DIRECTIVES = frozenset({"comment", "string", "preamble"})
#: A word of a title: ASCII letters and digits.
WORD = re.compile(r"[A-Za-z0-9]+")
_ACRONYM = re.compile(r"\b[A-Z][A-Z0-9]+[A-Z]\b|\b[A-Z]{2,}\b")

_DOI_URL_PREFIX = re.compile(r"^(?:https?://)?(?:dx\.)?doi\.org/", re.I)
_DOI_SCHEME_PREFIX = re.compile(r"^doi:\s*", re.I)

# LaTeX accents and special letters folded to plain Latin for comparisons and keys.
_SYMBOL_ACCENT = re.compile(r"\\['`^\"~=.]\s*\{?\s*\\?([A-Za-z])\s*\}?")
_LETTER_ACCENT = re.compile(r"\\[uvHckrdbt](?:\s*\{\s*\\?([A-Za-z])\s*\}|\s+\\?([A-Za-z]))")
_LATEX_LETTER = re.compile(r"\\(ss|ae|AE|oe|OE|aa|AA|o|O|l|L|i|j)(?![A-Za-z])\s*")
_LATEX_LETTERS = {
    "ss": "ss", "ae": "ae", "AE": "AE", "oe": "oe", "OE": "OE",
    "aa": "a", "AA": "A", "o": "o", "O": "O", "l": "l", "L": "L",
    "i": "i", "j": "j",
}
_WHOLE_LETTERS = str.maketrans({
    "ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "ß": "ss", "æ": "ae", "Æ": "AE",
    "œ": "oe", "Œ": "OE", "đ": "d", "Đ": "D", "ı": "i", "þ": "th", "Þ": "Th",
    "ð": "d", "Ð": "D",
})


@dataclass
class Field:
    name: str
    value: str
    #: The field from its name through the trailing comma (or value end when last).
    start: int
    end: int
    #: The value span inside its outer braces or quotes (or bare value span).
    value_start: int
    value_end: int


@dataclass
class Entry:
    kind: str
    key: str
    start: int          # index of `@`
    end: int            # one past closing `}`
    line: int           # 1-based line number of `@`
    key_start: int
    fields: list[Field] = field(default_factory=list)

    def get(self, name: str) -> Field | None:
        for item in self.fields:
            if item.name == name:
                return item
        return None

    def filled(self) -> int:
        return sum(1 for item in self.fields if item.value.strip())

    def field_map(self) -> dict[str, str]:
        return {item.name: item.value.strip() for item in self.fields}


def _scan_quoted_end(text: str, quote_pos: int, stop: int) -> int:
    """Find the closing `"` for a BibTeX quoted value without crashing on unclosed quotes."""
    depth = 0
    k = quote_pos + 1
    while k < stop:
        ch = text[k]
        if ch == "\\" and k + 1 < stop:
            k += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        elif ch == '"' and depth == 0:
            return k
        k += 1
    return stop


def _scan_braced_end(text: str, open_pos: int, stop: int) -> int:
    """Find the matching `}` for `{` at `open_pos`, respecting backslash escapes."""
    depth = 0
    k = open_pos
    while k < stop:
        ch = text[k]
        if ch == "\\" and k + 1 < stop:
            k += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return k
        k += 1
    return stop


def _parse_fields(text: str, start: int, stop: int) -> list[Field]:
    fields: list[Field] = []
    pos = start
    while pos < stop:
        match = FIELD.search(text, pos, stop)
        if not match:
            break
        j = match.end()
        if j < stop and text[j] == "{":
            k = _scan_braced_end(text, j, stop)
            value_start, value_end, after = j + 1, k, min(k + 1, stop)
        elif j < stop and text[j] == '"':
            k = _scan_quoted_end(text, j, stop)
            value_start, value_end, after = j + 1, k, min(k + 1, stop)
        else:
            k = text.find(",", j, stop)
            k = stop if k == -1 else k
            value_start, value_end, after = j, k, k
        end = after
        comma = text.find(",", after, stop)
        if comma != -1 and not text[after:comma].strip():
            end = comma + 1
        fields.append(Field(
            name=match.group(1).lower(),
            value=text[value_start:value_end],
            start=match.start(),
            end=end,
            value_start=value_start,
            value_end=value_end,
        ))
        pos = max(end, after, match.end() + 1)
    return fields


def parse_entries(text: str) -> list[Entry]:
    """Parse every top-level BibTeX entry with exact source spans, in file order."""
    found: list[Entry] = []
    size = len(text)
    pos = 0
    while pos < size:
        head = HEAD.search(text, pos)
        if not head:
            break
        # Ignore `@type{key,` sitting behind a `%` comment on the same line.
        line_start = text.rfind("\n", 0, head.start()) + 1
        if "%" in text[line_start : head.start()]:
            next_nl = text.find("\n", head.start())
            pos = size if next_nl == -1 else next_nl + 1
            continue
        kind, key = head.group(1).lower(), head.group(2)
        open_at = text.index("{", head.start())
        i = _scan_braced_end(text, open_at, size)
        close = min(i, size - 1) if size else 0
        stop = i if i < size else size
        entry = Entry(
            kind=kind,
            key=key,
            start=head.start(),
            end=min(close + 1, size),
            line=text.count("\n", 0, head.start()) + 1,
            key_start=head.start(2),
        )
        if kind not in DIRECTIVES:
            entry.fields = _parse_fields(text, head.end(), stop)
        found.append(entry)
        pos = max(entry.end, head.end())
    return found


def parse_bib_dicts(text: str) -> list[dict]:
    """Parse `.bib` text into `{type, key, fields, line}` dicts."""
    return [
        {
            "type": entry.kind,
            "key": entry.key,
            "fields": entry.field_map(),
            "line": entry.line,
        }
        for entry in parse_entries(text)
    ]


def normalize_doi(raw: str, *, lower: bool = True, strip_trailing: str = ".") -> str:
    """Strip DOI resolver URLs, `doi:` prefixes, and trailing punctuation."""
    value = (raw or "").strip()
    while True:
        updated = _DOI_URL_PREFIX.sub("", value)
        updated = _DOI_SCHEME_PREFIX.sub("", updated).strip()
        if updated == value:
            break
        value = updated
    if strip_trailing:
        value = value.rstrip(strip_trailing)
    return value.lower() if lower else value


def unlatex(text: str) -> str:
    """Accented and special Latin letters written in LaTeX, as plain letters."""
    text = _LETTER_ACCENT.sub(lambda m: m.group(1) or m.group(2), text)
    text = _SYMBOL_ACCENT.sub(lambda m: m.group(1), text)
    return _LATEX_LETTER.sub(lambda m: _LATEX_LETTERS[m.group(1)], text)


def fold_latex_text(text: str) -> str:
    """Lowercase ASCII, no accents, no punctuation, for publisher record comparisons."""
    text = html.unescape(re.sub(r"<[^>]+>", "", text or ""))
    text = unlatex(text).translate(_WHOLE_LETTERS)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[\{\}\\$]", "", text)
    return re.sub(r"[^a-z0-9 ]+", " ", text.lower()).strip()


def fold_ascii_word(text: str) -> str:
    """Reduce a name or title token to ASCII letters, preserving LaTeX letters like `\\o` and `\\ss`."""
    folded = unlatex(text or "").translate(_WHOLE_LETTERS)
    decomposed = unicodedata.normalize("NFKD", folded)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"[^A-Za-z]", "", re.sub(r"\\[a-zA-Z]+|[{}\\]", "", stripped))


def surname_from_author(author: str, *, alpha_only: bool = False) -> str:
    """First author's family name from a BibTeX author list."""
    if not author or not author.strip():
        return ""
    first = re.split(r"\s+and\s+", author.strip(), maxsplit=1)[0].strip()
    if not first:
        return ""
    if "," in first:
        name = first.split(",", 1)[0]
    else:
        parts = first.split()
        name = parts[-1] if parts else ""
    return fold_ascii_word(name) if alpha_only else fold_latex_text(name)


def iter_top_words(value: str) -> Iterator[tuple[int, int]]:
    """Yield `(start, end)` spans of top-level words outside braces, skipping `\\commands`."""
    depth = 0
    i = 0
    size = len(value)
    while i < size:
        char = value[i]
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(0, depth - 1)
        elif depth == 0:
            match = WORD.match(value, i)
            if match:
                if not (i and value[i - 1] == "\\"):
                    yield match.start(), match.end()
                i = match.end()
                continue
        i += 1


def needs_capital_protection(word: str) -> bool:
    """Whether `word` contains an uppercase letter after its first character."""
    return any(char.isupper() for char in word[1:])


def unprotected_capitals(title: str) -> list[str]:
    """Words of `title` outside braces that styles lowercase wrongly, each once."""
    words: list[str] = []
    for start, end in iter_top_words(title):
        word = title[start:end]
        if needs_capital_protection(word) and word not in words:
            words.append(word)
    return words


def protect_title_caps(title: str, *, acronyms_only: bool = False) -> str:
    """Brace unprotected capitals (or acronyms only) outside existing braces."""
    if acronyms_only:
        protected: list[str] = []
        depth = 0
        piece: list[str] = []

        def _wrap_acronym(match: re.Match[str]) -> str:
            if match.group(0).startswith("\\"):
                return match.group(0)
            return "{" + match.group(0) + "}"

        cmd_or_acronym = re.compile(r"\\[A-Za-z@]+|\b[A-Z][A-Z0-9]+[A-Z]\b|\b[A-Z]{2,}\b")

        def flush() -> None:
            if piece:
                protected.append(cmd_or_acronym.sub(_wrap_acronym, "".join(piece)))
                piece.clear()

        for char in title:
            if char == "{":
                if depth == 0:
                    flush()
                depth += 1
                protected.append(char)
            elif char == "}":
                depth = max(0, depth - 1)
                protected.append(char)
            elif depth == 0:
                piece.append(char)
            else:
                protected.append(char)
        flush()
        return "".join(protected)

    value = title
    for start, end in reversed(list(iter_top_words(value))):
        if needs_capital_protection(value[start:end]):
            value = value[:start] + "{" + value[start:end] + "}" + value[end:]
    return value
