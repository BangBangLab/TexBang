r"""Mechanical repairs for a `.bib` file, each one a row's verb.

`bibcheck` reports; this repairs what has one right answer. Every repair
edits the text it was given by span, never by writing an entry back out
from parsed fields, so the writer's own layout, comments, field order and
the entries around it are left exactly as they were. Nothing here invents
a value: capitals are braced, fields are taken away, a key is made from
the entry's own author and year, and of two entries with one DOI the
fuller is kept.

The four repairs:

- `title-caps`: a title word with a capital after its first letter,
  `BERT`, `DNA`, `LaTeX`, `McDonald`, not already inside braces, is
  wrapped in them, since most styles lowercase a title.
- `bulky-fields`: every `abstract` field, and a `url` in an entry that
  has a `doi`, is taken out of the file.
- `key-style`: an entry's key becomes its first author's surname and its
  year, in the case the file's other author-year keys use, with a letter
  after it when that is taken; every citation follows.
- `duplicate-doi`: of two entries with one DOI, the one with more filled
  fields stays, the first in the file on a tie; the other is deleted and
  every citation of it points at the one kept.
"""

from __future__ import annotations

import re

from . import bibtex, rename
from .bibtex import (
    DIRECTIVES,
    Entry,
    FIELD,
    Field,
    HEAD,
    WORD,
    fold_ascii_word as _fold,
    needs_capital_protection as _shielded,
    normalize_doi as _normal_doi,
    parse_entries as entries,
    protect_title_caps,
    unprotected_capitals,
)
from .texscan import is_live

#: A key in author and year form: a surname, four digits, and at most a
#: letter or a word after them, `lee2019`, `Lee2019b`, `lee2019hopping`.
AUTHOR_YEAR = re.compile(r"^[A-Za-z][A-Za-z-]*\d{4}[A-Za-z]*$")
FIX_KINDS = ("title-caps", "bulky-fields", "key-style", "duplicate-doi")


# ---------------------------------------------------------------------------
# What a row needs to know: whether its repair applies.


def bulky(entry: Entry) -> list[Field]:
    """The fields `bulky-fields` takes out of this entry."""
    has_doi = bool((entry.get("doi") or Field("", "", 0, 0, 0, 0)).value.strip())
    return [
        item for item in entry.fields
        if item.name == "abstract" or (item.name == "url" and has_doi)
    ]


def _surname(author: str) -> str:
    return bibtex.surname_from_author(author, alpha_only=True)


def styled_keys(all_entries: list[Entry]) -> tuple[int, int, bool]:
    """How many of the file's keys are in author and year form, out of how
    many, and whether most of those start with a capital."""
    real = [entry for entry in all_entries if entry.kind not in DIRECTIVES]
    styled = [entry.key for entry in real if AUTHOR_YEAR.match(entry.key)]
    capital = sum(1 for key in styled if key[0].isupper())
    return len(styled), len(real), capital * 2 > len(styled)


def proposed_key(entry: Entry, all_entries: list[Entry]) -> str | None:
    """The author and year key for an entry, or None when it has no author
    or no four-digit year to make one from."""
    author = entry.get("author") or entry.get("editor")
    year_field = entry.get("year")
    surname = _surname(author.value) if author else ""
    year = re.search(r"\d{4}", year_field.value) if year_field else None
    if not surname or not year:
        return None
    _, _, capital = styled_keys(all_entries)
    base = (surname[0].upper() + surname[1:].lower()) if capital else surname.lower()
    base += year.group(0)
    taken = {other.key for other in all_entries if other is not entry}
    if base not in taken:
        return base
    for letter in "abcdefghijklmnopqrstuvwxyz":
        if base + letter not in taken:
            return base + letter
    return None


def wants_key_style(entry: Entry, all_entries: list[Entry]) -> bool:
    """Whether to raise `key-style` on an entry: its key is not in author
    and year form while at least half the file's keys are, and one can be
    made for it."""
    if entry.kind in DIRECTIVES or AUTHOR_YEAR.match(entry.key):
        return False
    styled, total, _ = styled_keys(all_entries)
    return total >= 2 and styled * 2 >= total and proposed_key(entry, all_entries) is not None


def merge_pair(all_entries: list[Entry], key: str) -> tuple[Entry, Entry] | None:
    """For the entry `key`, which shares a DOI with an earlier one: the
    entry kept and the entry dropped."""
    target = next((entry for entry in all_entries if entry.key == key), None)
    if target is None or target.kind in DIRECTIVES:
        return None
    doi_field = target.get("doi")
    doi = _normal_doi(doi_field.value) if doi_field else ""
    if not doi:
        return None
    for other in all_entries:
        if other is target:
            break
        theirs = other.get("doi")
        if theirs and _normal_doi(theirs.value) == doi:
            # The fuller one stays; on a tie, the first in the file.
            if target.filled() > other.filled():
                return target, other
            return other, target
    return None


# ---------------------------------------------------------------------------
# The repairs. Each takes every text in the project, path to text, and
# gives back the ones that change.


class NotApplicable(ValueError):
    """The row's repair no longer applies: the entry changed or went."""


def _entry(text: str, key: str) -> Entry:
    for entry in entries(text):
        if entry.key == key and entry.kind not in DIRECTIVES:
            return entry
    raise NotApplicable(f"there is no entry {key}")


def protect_capitals(text: str, key: str) -> str:
    entry = _entry(text, key)
    title = entry.get("title")
    if not title or not unprotected_capitals(title.value):
        raise NotApplicable(f"{key}'s title has nothing to protect")
    value = protect_title_caps(title.value)
    return text[:title.value_start] + value + text[title.value_end:]


def drop_bulky(text: str) -> str:
    spans = [(item.start, item.end) for entry in entries(text) for item in bulky(entry)]
    if not spans:
        raise NotApplicable("no entry carries an abstract, or a url beside its DOI")
    for start, end in sorted(spans, reverse=True):
        # The whole line when the field had it to itself.
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        line_end = len(text) if line_end == -1 else line_end
        if not text[line_start:start].strip() and not text[end:line_end].strip():
            start, end = line_start, min(line_end + 1, len(text))
        text = text[:start] + text[end:]
    # A field taken from the end of an entry leaves the one before it with
    # a trailing comma, which BibTeX accepts; nothing more to tidy.
    return text


def _dedupe_cites(text: str, key: str) -> str:
    """`\\cite{lee2019,lee2019}` after a merge, said once, ignoring comments."""
    def once(match: re.Match) -> str:
        start = match.start()
        if not is_live(text, text.rfind("\n", 0, start) + 1, start):
            return match.group(0)
        parts = match.group(1).split(",")
        seen, kept = False, []
        for part in parts:
            if part.strip() == key:
                if seen:
                    continue
                seen = True
            kept.append(part)
        rel_start = match.start(1) - start
        rel_end = match.end(1) - start
        raw = match.group(0)
        return raw[:rel_start] + ",".join(kept) + raw[rel_end:]

    return rename.CITE_CALL_MULTILINE.sub(once, text)


def repair(texts: dict[str, str], path: str, kind: str, key: str = "") -> dict[str, str]:
    """The files `kind`'s repair changes, with their new text.

    `path` is the `.bib` file the row is on and `key` the entry it names;
    `bulky-fields` is the whole file's and takes no key. Raises
    `NotApplicable` when the repair no longer applies."""
    text = texts.get(path)
    if text is None:
        raise NotApplicable(f"{path} is not in the project")
    if kind == "title-caps":
        return {path: protect_capitals(text, key)}
    if kind == "bulky-fields":
        return {path: drop_bulky(text)}
    if kind == "key-style":
        all_entries = entries(text)
        entry = _entry(text, key)
        if not wants_key_style(entry, all_entries):
            raise NotApplicable(f"{key} needs no new key")
        to = proposed_key(entry, all_entries)
        if not to or not rename.valid("cite", to):
            raise NotApplicable(f"no author and year key can be made for {key}")
        return rename.rename(texts, "cite", key, to)
    if kind == "duplicate-doi":
        pair = merge_pair(entries(text), key)
        if pair is None:
            raise NotApplicable(f"{key} shares its DOI with no earlier entry")
        kept, dropped = pair
        start, end = dropped.start, dropped.end
        # The entry and the blank line after it.
        while end < len(text) and text[end] in " \t":
            end += 1
        if text[end:end + 1] == "\n":
            end += 1
            if text[end:end + 1] == "\n":
                end += 1
        without = dict(texts)
        without[path] = text[:start] + text[end:]
        changed = rename.rename(
            {name: body for name, body in without.items() if not name.lower().endswith(".bib")},
            "cite", dropped.key, kept.key,
        )
        changed = {name: _dedupe_cites(body, kept.key) for name, body in changed.items()}
        changed[path] = without[path]
        return changed
    raise NotApplicable(f"no repair for {kind}")
