"""Create and verify relative text positions on the collaboration event loop."""
from __future__ import annotations

import base64

from pycrdt import Assoc, StickyIndex

from nexttex.highlights.inline import recover_selection
from nexttex.highlights.source import Span, source_index
from .comments import MAX_QUOTE, likeness


def _position(text, whole: str, at: int, assoc):
    # Yrs clocks count UTF-16 code units inside an item. A shared Text
    # may contain several items. Quotes and structure verify every decode.
    if at == len(whole) and assoc == Assoc.AFTER:
        assoc = Assoc.BEFORE
    index = len(whole[:at].encode("utf-16-le")) // 2
    try:
        return base64.b64encode(text.sticky_index(index, assoc).encode()).decode()
    except BaseException as error:
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            raise
        return ""


def _offset(encoded: str, text):
    return StickyIndex.decode(base64.b64decode(encoded), text).get_index()


def anchor(store, path: str, span: Span, original=None) -> dict:
    file_id = store.file_id_for(path)
    text = store.body(file_id) if file_id else None
    if text is None:
        raise ValueError("No editable source for this selection")
    current = source_index(str(text))
    if original and original.sha != current.sha:
        span = current.locate(original.identity(span))
        if not span:
            raise ValueError("Source changed. Select the content in the latest preview.")
    return dict(current.identity(span), fileId=file_id, path=path, line=current.line(span.a),
                start=_position(text, current.text, span.a, Assoc.AFTER),
                end=_position(text, current.text, span.b, Assoc.BEFORE))


def _positions(item, text, whole):
    candidates = []
    if item["start"] and item["end"]:
        try:
            a, b = (_offset(item[k], text) for k in ("start", "end"))
            # pycrdt reports preceding integrated chunks in UTF-8 bytes.
            for encoding, size in (("utf-8", 1), ("utf-16-le", 2)):
                raw = whole.encode(encoding)
                # Slicing silently clamps an incompatible offset to EOF.
                if not 0 <= a <= b <= len(raw)//size:
                    continue
                try:
                    pair = tuple(len(raw[:i*size].decode(encoding)) for i in (a, b))
                except UnicodeError:
                    continue
                candidates.append(pair)
        except BaseException as error:
            if isinstance(error, (KeyboardInterrupt, SystemExit)):
                raise
    return candidates


def resolve(store, item):
    file_id = item["fileId"]
    entry = store.files.get(file_id)
    if not entry or entry.get("trashed"):
        return item["path"], None, None
    path = entry["path"]
    text = store.body(file_id)
    if text is None:
        return path, None, None
    source = source_index(str(text))
    if item.get("detached"):
        return path, source, None
    candidates = _positions(item, text, source.text) if source.sha != item["sha"] else []
    sticky = max(candidates, key=lambda p: source._context(item, *p), default=None)
    return path, source, source.locate(item, sticky)


def describe(store, item, layout=None, *, agent=False):
    path, source, span = resolve(store, item)
    info = {"file": path, "location": "exact" if span else "detached",
            "element": {"type": item["kind"], **item["element"]}}
    if not span:
        info["selectedText"] = item["quote"][:1000]
        return info
    info["element"] = {"type": span.kind, **span.meta}
    exact = item.get("exactSelection", False)
    if not agent and (exact or item.get("optionalPreview")):
        info["optionalPreview"] = True
    start, end = source.line(span.a), source.line(max(span.a, span.b-1))
    info.update(startLine=start, endLine=end, startColumn=span.a-source.lines[start-1]+1,
                endColumn=span.b-source.lines[end-1]+1)
    if layout and path in layout.sources:
        original = layout.sources[path]
        view = original.locate(source.identity(span)) if original.sha != item["sha"] else original.locate(item)
        if view and (not exact or original.text[view.a:view.b] == source.text[span.a:span.b]):
            info["hits"] = layout.project(path, view, contained=exact)
    if agent:
        def numbered(n):
            return f"{n} | {source.text[slice(*source.bounds(n))]}"
        info["selectedText"] = source.text[span.a:span.b] if end-start < 10 else None
        info["head"] = [numbered(n) for n in range(start, min(end+1, start+5))]
        info["tail"] = [numbered(n) for n in range(max(start+5, end-4), end+1)]
    return info


def _saved_gap(left, right):
    """Accept only text attested by both original anchor contexts."""
    if (left["kind"] != "text" or right["kind"] != "text" or left["element"] or right["element"]
            or left["fileId"] != right["fileId"] or left["sha"] != right["sha"]
            or left.get("exactSelection") or right.get("exactSelection")):
        return None
    n = right["a"] - left["b"]
    if 0 < n <= len(left["after"]):
        gap = left["after"][:n]
        if right["before"].endswith(gap) and ("\\" in gap or "}" in gap) and "\n" not in gap:
            return gap
    return None


def saved_anchors(mark):
    """Recover syntax omitted by older drags without touching their CRDT endpoints."""
    items = mark["anchors"]
    saved = mark.get("placement", {}).get("layout", "")
    if len(items) < 2 or mark["author"] != "user" or not saved or (":" in saved and not saved.startswith("2:")):
        return items
    result = []
    i = 0
    while i < len(items):
        j = i+1
        pieces = [items[i]["quote"]]
        while j < len(items) and (gap := _saved_gap(items[j-1], items[j])) is not None:
            pieces.extend((gap, items[j]["quote"]))
            j += 1
        if j == i+1:
            result.append(items[i])
        else:
            text = "".join(pieces)
            for first, last in recover_selection(text, tuple(map(len, pieces)), ":" not in saved):
                left, right = items[i+first], items[i+last]
                if first == last:
                    result.append(left)
                    continue
                offset = items[i]["a"]
                result.append(dict(left, b=right["b"], end=right["end"], after=right["after"],
                                   quote=text[left["a"]-offset:right["b"]-offset],
                                   repeated=all(a["repeated"] for a in items[i+first:i+last+1])))
        i = j
    return result


def legacy_anchor(store, thread):
    """Read an old browser range only when its endpoints and quote agree."""
    file_id, path = thread["file_id"], thread["path"]
    text = store.body(file_id) if path and not store.files.get(file_id).get("trashed") else None
    quote = thread["quote"]
    if text is not None and thread.get("start") and thread.get("end"):
        whole = str(text)
        candidates = []
        for a, b in _positions(thread, text, whole):
            held = whole[a:b]
            if held and (held == quote or (len(quote) == MAX_QUOTE and held.startswith(quote))):
                return dict(anchor(store, path, Span(a, b)), exactSelection=True)
            if len(quote) >= 3 and held:
                candidates.append((likeness(quote, held[:MAX_QUOTE]), a, b))
        # An old quote may have been lightly edited before the upgrade.
        # Keep both the current anchor and the original words for review.
        if candidates and not thread.get("detached", True):
            score, a, b = max(candidates)
            if score >= .5:
                return dict(anchor(store, path, Span(a, b)), exactSelection=True, originalQuote=quote)
    return dict(fileId=file_id, path=path, quote=quote, line=thread["line"], kind="text",
                element={}, detached=True, exactSelection=True, start="", end="")
