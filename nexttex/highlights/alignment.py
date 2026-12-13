"""Ordered matches between rendered tokens and a bounded source neighbourhood."""
from __future__ import annotations

from difflib import SequenceMatcher


def align(rendered: list[str], source: list[str], hint: int = 0) -> dict[int, int]:
    """Use the locator to break ties, never to truncate a matching phrase.

    Common case: a contiguous run, including a line wrapped by the renderer.
    Around generated text keep only ordered matches. In particular, the first
    repeated character must not consume the only match for a later phrase.
    """
    if not rendered or not source:
        return {}
    # Keep token boundaries while finding overlapping exact matches in
    # linear time, even on long paragraphs with repeated words.
    prefix = [0] * len(rendered)
    for i in range(1, len(rendered)):
        j = prefix[i-1]
        while j and rendered[i] != rendered[j]:
            j = prefix[j-1]
        prefix[i] = j + (rendered[i] == rendered[j])

    start = None
    j = 0
    for i, word in enumerate(source):
        while j and word != rendered[j]:
            j = prefix[j-1]
        j += word == rendered[j]
        if j == len(rendered):
            at = i+1-j
            if start is None or abs(at-hint) < abs(start-hint):
                start = at
            if at >= hint:
                break
            j = prefix[j-1]
    if start is not None:
        return {i: start+i for i in range(len(rendered))}

    # Avoid quadratic behaviour on long inputs with many identical symbols.
    # Exact runs above are linear, even for a long unwrapped CJK paragraph.
    matcher = SequenceMatcher(None, rendered, source, autojunk=len(rendered)*len(source) > 250_000)
    return {a+i: b+i for a, b, size in matcher.get_matching_blocks() for i in range(size)}
