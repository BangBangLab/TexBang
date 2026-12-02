"""Split a pinned, successfully typeset paper. All public page numbers are physical and 1-based."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

MAX_CUTS = 64
KEY = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


class SplitError(ValueError):
    def __init__(self, code, message, status=422, **extra):
        super().__init__(message)
        self.status = status
        self.detail = {"code": code, "message": message, **extra}


def number(value, minimum=0, maximum=100000):
    return type(value) is int and minimum <= value <= maximum


def filename(value):
    """One portable UTF-8 filename, regardless of the client's OS."""
    if not isinstance(value, str):
        raise SplitError("invalid_name", "A PDF name must be text.")
    name = unicodedata.normalize("NFC", value.strip())
    if not name or name.startswith(".") or name.endswith((".", " ")) or re.search(r'[/\\:*?"<>|\x00-\x1f\x7f]', name):
        raise SplitError("invalid_name", "Use a filename without folders, control characters or reserved punctuation.")
    if re.fullmatch(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", name, re.I):
        raise SplitError("invalid_name", "That filename is reserved.")
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    if len(name.encode("utf-8")) > 240:
        raise SplitError("invalid_name", "The PDF filename is too long.")
    return name


def settings(value):
    if not isinstance(value, dict):
        raise SplitError("invalid_settings", "Expected PDF split settings.")
    cuts, names, limit = value.get("cuts", []), value.get("names", {}), value.get("bodyLimit", 0)
    if not isinstance(cuts, list) or len(cuts) > MAX_CUTS or not isinstance(names, dict) or not number(limit):
        raise SplitError("invalid_settings", f"Use up to {MAX_CUTS} cuts and a nonnegative body page limit.")
    clean, keys = [], {"first"}
    for cut in cuts:
        if not isinstance(cut, dict):
            raise SplitError("invalid_cut", "Expected a page or a TeX marker cut.")
        key = cut.get("id")
        if not isinstance(key, str) or not KEY.fullmatch(key) or key in keys:
            raise SplitError("invalid_cut", "Each cut needs its own valid identifier.")
        keys.add(key)
        if cut.get("kind") == "page" and number(cut.get("after")):
            clean.append({"id": key, "kind": "page", "after": cut["after"]})
        elif cut.get("kind") == "marker" and isinstance(cut.get("marker"), str):
            marker = cut["marker"].strip()
            if not marker or len(marker) > 350 or any(ord(c) < 32 for c in marker):
                raise SplitError("invalid_marker", "Enter a single TeX marker.")
            clean.append({"id": key, "kind": "marker", "marker": marker})
        else:
            raise SplitError("invalid_cut", "Use a physical page number or a TeX marker.")
    kept = {}
    for key, name in names.items():
        if key not in keys or not isinstance(name, str):
            raise SplitError("invalid_name", "The filename must belong to a listed cut.")
        if name.strip():
            filename(name)
            kept[key] = name.strip()
    return {"cuts": clean, "names": kept, "bodyLimit": limit}


def decisions(raw, rules):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or set(raw) - {"occurrences", "sharedPages", "lastBodyPage"}:
        raise SplitError("invalid_choice", "Unrecognized snapshot choices.")
    chosen = {}
    keys = {cut["id"] for cut in rules["cuts"] if cut["kind"] == "marker"}
    for field in ("occurrences", "sharedPages"):
        values = raw.get(field, {})
        if not isinstance(values, dict) or not set(values) <= keys:
            raise SplitError("invalid_choice", "A choice refers to an unknown cut.")
        for value in values.values():
            if not isinstance(value, str) or len(value) > 1024 or (field == "sharedPages" and value not in ("previous", "next")):
                raise SplitError("invalid_choice", "Invalid marker choice.")
        if values:
            chosen[field] = values
    if raw.get("lastBodyPage") is not None:
        if not number(raw["lastBodyPage"]):
            raise SplitError("invalid_choice", "Use a physical last body page.")
        chosen["lastBodyPage"] = raw["lastBodyPage"]
    return chosen


def default_name(stem, cut, ordinal):
    if cut is None:
        return stem
    if cut["kind"] == "marker":
        text = cut["marker"].strip().lstrip("\\/")
        label = re.fullmatch(r"label\s*\{([^{}]+)\}", text)
        command = re.fullmatch(r"([a-zA-Z]+)(?:\*|\s*\{.*\})?", text)
        name = label[1] if label else (command[1] if command else "")
        if name:
            try:
                return filename(name)
            except SplitError:
                pass
    return f"{stem}.part{ordinal}"


def bounded(analysis, document, rules, choices):
    """Resolve all boundaries against the same analysis; ambiguous edges require user input."""
    body = dict(analysis.body())
    total = body["total"]
    if "lastBodyPage" in choices:
        page = choices["lastBodyPage"]
        if not number(page, maximum=total) or body["basis"] != "ambiguous":
            raise SplitError("invalid_choice", "That body-page confirmation does not apply to this PDF.")
        body.update(lastBodyPage=page, basis="manual")
    limit, last = rules["bodyLimit"], body["lastBodyPage"]
    body.update(limit=limit, overBy=max(0, last - limit) if limit and last is not None else None)
    issues, edges = [], {}

    def issue(cut, kind, message, candidates=None):
        issues.append({"cutId": cut["id"], "kind": kind, "message": message, "candidates": candidates or []})

    for cut in rules["cuts"]:
        if cut["kind"] == "page":
            edge = cut["after"]
            if edge == 0:
                continue
        else:
            found = analysis.locate(cut["marker"])
            candidates = found["candidates"]
            key = choices.get("occurrences", {}).get(cut["id"])
            if key is not None:
                active = [c for c in candidates if c["key"] == key]
                if len(active) != 1:
                    raise SplitError("invalid_choice", "The selected occurrence does not belong to this PDF.")
                candidate = active[0]
            elif found["status"] == "found" and len(candidates) == 1:
                candidate = candidates[0]
            elif found["status"] == "choose" and candidates:
                issue(cut, "occurrence", "Choose the source occurrence for this PDF.", candidates)
                continue
            else:
                issue(cut, "unresolved", "This marker has no confirmed physical page.", candidates)
                continue
            page = candidate.get("page")
            if not number(page, 1, total):
                issue(cut, "unresolved", "This occurrence could not be placed on a physical page.", [candidate])
                continue
            edge = page - 1
            if candidate.get("shared") is not False:
                side = choices.get("sharedPages", {}).get(cut["id"])
                if side is None:
                    issue(cut, "shared", "Choose which part includes this physical page.", [candidate])
                    continue
                if side == "previous":
                    edge = page
        if edge < 1 or edge >= total:
            issue(cut, "range", "This cut would put a page outside the PDF or leave a part empty.")
        elif edge in edges:
            issue(cut, "range", "Two cuts would make the same physical boundary.")
        else:
            edges[edge] = cut

    parts, used = [], set()
    if not issues:
        start, previous = 1, None
        stem = Path(document).stem
        for ordinal, stop in enumerate([*sorted(edges), total], start=1):
            cut_id = previous["id"] if previous else None
            name = rules["names"].get(cut_id or "first") or default_name(stem, previous, ordinal)
            try:
                name = filename(name)
            except SplitError as error:
                issue(previous or {"id": "first"}, "name", str(error))
                break
            if name.casefold() in used:
                issue(previous or {"id": "first"}, "name", "Give every PDF a different filename.")
                break
            used.add(name.casefold())
            parts.append({"id": f"p{ordinal}", "cutId": cut_id, "name": name, "from": start, "to": stop})
            start, previous = stop + 1, edges.get(stop)
    return ([] if issues else parts), issues, body


def keep_link_appearance(reader, writer, first, last):
    """Keep the visible border of a link whose destination is in a different file.

    append() already remaps retained destinations and URL annotations. A PDF link
    may also draw a border even when the page stream does not. For an omitted
    target copy just the appearance so this page still prints and looks alike.
    """
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject
    by_ref = {p.indirect_reference.idnum: i for i, p in enumerate(reader.pages)}
    names = reader.named_destinations
    for original in range(first - 1, last):
        for ref in reader.pages[original].get("/Annots", []):
            link = ref.get_object()
            if link.get("/Subtype") != "/Link":
                continue
            action = link.get("/A")
            dest = link.get("/Dest")
            if dest is None and action and action.get_object().get("/S") == "/GoTo":
                dest = action.get_object().get("/D")
            if dest is None:
                continue
            if isinstance(dest, str):
                named = names.get(dest)
                target = reader.get_destination_page_number(named) if named else None
            elif isinstance(dest, ArrayObject) and dest:
                target = by_ref.get(getattr(dest[0], "idnum", None))
            else:
                continue
            if target is not None and first - 1 <= target < last:
                continue
            border = link.get("/Border")
            style = link.get("/BS")
            width = style.get_object().get("/W", 1) if style else (border[2] if border and len(border) >= 3 else 1)
            if not width and not link.get("/AP"):
                continue
            appearance = DictionaryObject()
            for key in ("/Type", "/Subtype", "/Rect", "/C", "/Border", "/BS", "/AP", "/F", "/QuadPoints"):
                if key in link:
                    appearance[NameObject(key)] = link.raw_get(key).clone(writer)
            writer.add_annotation(original - first + 1, appearance)


def write_part(source, output, first, last):
    from pypdf import PdfReader, PdfWriter
    with source.open("rb") as stream:
        reader = PdfReader(stream)
        writer = PdfWriter()
        writer.append(reader, pages=(first - 1, last))
        keep_link_appearance(reader, writer, first, last)
        writer.write(output)
