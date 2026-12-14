"""Keep printed words separate from the TeX syntax enclosing a selection."""
from __future__ import annotations

import re
from functools import lru_cache

from nexttex.figures import SIGNS, SWITCHES
from .alignment import align
from .source import COMMAND, HIDE, TOKEN, Source, Span, fold, group_end, inline_code, plain

# The argument's shape works for both standard and user-defined commands.
# Skip non-printing metadata before the visible argument of multi-argument
# commands. A one-argument wrapper needs no entry here.
_PREFIX = (r"\\(?:textcolor|colorbox|href|foreignlanguage)\*?"
           r"[ \t]*(?:\[[^\]\n]*\][ \t]*)?\{[^{}\n]*\}[ \t]*(?=\{)")
_OPEN = re.compile(r"(?:" + _PREFIX + "|" + COMMAND.pattern + r"[ \t]*(?:\[[^\]\n]*\][ \t]*)?)\{|\\.|[{}]")
_WORD = re.compile(r"(?P<skip>" + HIDE.pattern + "|" + _PREFIX + r")|(?P<cmd>" +
                   COMMAND.pattern + r")(?:\{\}|[ \t]*\[[^\]\n]*\](?=[ \t]*\{))?|\\.|" + TOKEN.pattern)
_SPACE = re.compile(r"[ \t]*")
_BODY = re.compile(r"[ \t]*\{")
_ESCAPES = frozenset("%&#$_{}")
_SIGNS = SIGNS | {"textbackslash": "\\", "textunderscore": "_", "textasciitilde": "~",
                  "textasciicircum": "^", "textbraceleft": "{", "textbraceright": "}",
                  "copyright": "©", "textregistered": "®", "texttrademark": "™"}
_NON_TEXT = SWITCHES | {"par", "item", "begin", "end", "label", "input", "include", "bibliography",
                       "usepackage", "documentclass", "newcommand", "renewcommand", "providecommand"}


def prose_words(text: str, offset: int):
    """Keep a printed sign or command name attached to its full source range."""
    pattern = _WORD if "\\" in text else TOKEN
    for m in pattern.finditer(text):
        word = m[0]
        if m.lastgroup == "skip" or word in "{}$&^_\\":
            continue
        if m.lastgroup == "cmd":
            name = m["cmd"][1:].rstrip("*")
            if name in _NON_TEXT or _BODY.match(text, m.end()):
                continue
            word = _SIGNS.get(name, name)
        elif word.startswith("\\"):
            if word[1] not in _ESCAPES:
                continue
            word = word[1]
        yield fold(word) or word, Span(offset+m.start(), offset+m.end())


def _expansion(source: Source, before: Span, after: Span, printed: list[str]) -> Span | None:
    """Require one complete inline call between independently matched neighbours."""
    if before.kind != "text" or after.kind != "text" or before.b >= after.a:
        return None
    gap = source.text[before.b:after.a]
    raw = gap.strip(" \t")
    command = COMMAND.match(raw)
    if not command or "\n" in raw or "%" in raw:
        return None
    name = command[0][1:].rstrip("*")
    if name in _NON_TEXT or name in _SIGNS or next(inline_code(raw), None):
        return None
    # Unresolved cross-references and unrelated words beside a reference
    # are not evidence that the generated number has been located.
    if name.endswith(("ref", "refrange")) and not any(c.isdigit() for w in printed for c in w):
        return None
    at = command.end()
    # TeX macros can have at most nine parameters. Keep a malformed run
    # of unrelated groups from becoming an unbounded scan.
    for _ in range(10):
        if at == len(raw):
            left = before.b + gap.index(raw)
            return Span(left, left+len(raw))
        start = _SPACE.match(raw, at).end()
        at = group_end(raw, start)
        if at == start:
            break
    return None


def match_words(source: Source, rendered: list[str], words, hint: int):
    """Yield the rendered index, source cursor and verified target for each hit.

    A user-defined command can print several words unrelated to its name
    or arguments. Map only the actual unmatched glyphs, so selecting the
    text on either side alone leaves the command out.
    """
    pairs = align(rendered, [word[0] for word in words], hint)
    previous = None
    for k, j in pairs.items():
        span = words[j][-1]
        if previous is not None and k > previous+1:
            before = words[pairs[previous]][-1]
            call = _expansion(source, before, span, rendered[previous+1:k])
            if call:
                for i in range(previous+1, k):
                    yield i, j-1, call
        yield k, j, span
        previous = k


@lru_cache(maxsize=32)
def wrappers(clean: str) -> dict[Span, Span]:
    """Index balanced arguments, inner first. Verbatim bodies are already masked."""
    stack = []
    result = {}
    for token in _OPEN.finditer(clean):
        value = token[0]
        if value == "}" and stack:
            opening = stack.pop()
            if opening is None:
                continue
            a, b = opening.end(), token.start()
            while a < b and clean[a].isspace():
                a += 1
            while b > a and clean[b-1].isspace():
                b -= 1
            if a < b:
                result[Span(a, b)] = Span(opening.start(), token.end())
        elif value == "{":
            stack.append(None)
        elif len(value) > 2 and value.endswith("{"):
            name = COMMAND.match(value)[0][1:].rstrip("*")
            stack.append(None if name in _NON_TEXT else token)
    return result


def selected_prose(source: Source, ordered: list[Span]) -> list[Span]:
    """Reduce selected tokens to runs, closing a call only on its whole body.

    A closing brace can complete several nested arguments, then connect the
    new run to the prose before the command. Never bridge missing words.
    """
    groups = wrappers(source.clean) if "\\" in source.clean else {}
    result = []
    for span in ordered:
        if result and result[-1].contains(span):
            continue
        while True:
            if span in groups:
                span = groups[span]
                continue
            if not result:
                break
            prev = result[-1]
            gap = source.text[prev.b:span.a]
            if (gap.strip() or gap.count("\n") >= 2 or
                    not (prev.kind == "text" or source.inline(prev)) or
                    not (span.kind == "text" or source.inline(span))):
                break
            result.pop()
            span = Span(prev.a, span.b)
        result.append(span)
    return result


@lru_cache(maxsize=128)
def recover_selection(text: str, lengths: tuple[int, ...], legacy_code: bool):
    """Replay verified pieces of one old gesture against its saved text.

    Even when a wrapper can be reconstructed, a merge must begin and end
    at original anchors. In particular, preserve gaps from partial drags.
    """
    source = Source(text)
    selected = []
    starts, ends = {}, {}
    at = 0
    for i, n in enumerate(lengths):
        if i % 2 == 0:
            starts[at] = ends[at+n] = i//2
            selected.append(Span(at, at+n))
        else:
            gap = text[at:at+n].strip(" \t")
            call = next(inline_code(gap), None) if legacy_code else None
            if (call and call[0] == Span(0, len(gap)) and not plain(gap)) or (
                    COMMAND.fullmatch(gap.removesuffix("{}")) and list(prose_words(gap, 0))):
                selected.append(Span(at, at+n))
        at += n
    merged = {starts[s.a]: ends[s.b] for s in selected_prose(source, selected)
              if s.a in starts and s.b in ends}
    pairs = []
    i = 0
    while i < len(starts):
        last = merged.get(i, i)
        pairs.append((i, last))
        i = last+1
    return tuple(pairs)
