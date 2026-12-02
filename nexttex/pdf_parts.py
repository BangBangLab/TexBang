"""Split a pinned, successfully typeset paper. All public page numbers are physical and 1-based."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from operator import eq, ge, gt, le, lt
from pathlib import Path

MAX_CUTS = 64
KEY = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
PRESETS = {"references", "appendix"}
CHECK_TERM = re.compile(r"\s*(?:([0-9]{1,9})\s*~\s*([0-9]{1,9})|(<=|>=|<|>|=)?\s*([0-9]{1,9}))\s*")
COMPARISON = {None: eq, "=": eq, "<": lt, "<=": le, ">": gt, ">=": ge}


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


def table_settings(value):
    if not isinstance(value, dict):
        return False
    cuts = value.get("cuts", [])
    return "checks" in value or isinstance(cuts, list) and any(
        isinstance(cut, dict) and ("enabled" in cut or cut.get("kind") in ("references", "appendix"))
        for cut in cuts)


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
                raise SplitError("invalid_marker", "Enter a single TeX marker.", cutId=key, field="split")
            clean.append({"id": key, "kind": "marker", "marker": marker})
        elif cut.get("kind") in ("references", "appendix"):
            clean.append({"id": key, "kind": cut["kind"]})
        else:
            raise SplitError("invalid_cut", "Use a physical page number or a TeX marker.", cutId=key, field="split")
        enabled = cut.get("enabled", cut.get("after") != 0)
        if type(enabled) is not bool:
            raise SplitError("invalid_cut", "The Cut checkbox must be true or false.", cutId=key, field="cut")
        clean[-1]["enabled"] = enabled
    kept = {}
    for key, name in names.items():
        if key not in keys or not isinstance(name, str):
            raise SplitError("invalid_name", "The filename must belong to a listed cut.", cutId=key, field="name")
        if name.strip():
            try:
                filename(name)
            except SplitError as error:
                error.detail.update(cutId=key, field="name")
                raise
            kept[key] = name.strip()
    checks = value.get("checks", {"first": f"<={limit}"} if limit else {})
    if not isinstance(checks, dict):
        raise SplitError("invalid_check", "Page checks must belong to table rows.")
    expressions = {}
    for key, expression in checks.items():
        if key not in keys or not isinstance(expression, str) or len(expression.strip()) > 256:
            raise SplitError("invalid_check", "Use a listed row and a page check of at most 256 characters.",
                             cutId=key, field="check")
        if expression.strip():
            expressions[key] = expression.strip()
    cap = re.fullmatch(r"<=\s*([0-9]{1,9})", expressions.get("first", ""))
    limit = int(cap[1]) if cap and number(int(cap[1])) else 0
    return {"cuts": clean, "names": kept, "bodyLimit": limit, "checks": expressions}


def legacy_cut(cut):
    if cut["kind"] in PRESETS:
        return {"id": cut["id"], "kind": "marker", "marker": "/" + cut["kind"]}
    return {key: value for key, value in cut.items() if key != "enabled"}


def legacy_settings(rules):
    cuts = [legacy_cut(cut) for cut in rules["cuts"] if cut["enabled"] or cut.get("after") == 0]
    visible = {"first", *(cut["id"] for cut in cuts)}
    return {"cuts": cuts, "names": {k: n for k, n in rules["names"].items() if k in visible},
            "bodyLimit": rules["bodyLimit"]}


def merge_legacy(value, previous):
    """Apply an old editor's projected form without erasing hidden rows or new checks."""
    incoming = settings(value)
    visible = legacy_settings(previous)
    old = {cut["id"]: cut for cut in previous["cuts"]}
    visible_ids = {cut["id"] for cut in visible["cuts"]}
    hidden = old.keys() - visible_ids
    new = []
    for cut in incoming["cuts"]:
        key = cut["id"]
        if key in hidden:
            raise SplitError("settings_changed", "This row belongs to a newer table. Reload with the current editor.", 409)
        original = old.get(key)
        if original and legacy_cut(original) == legacy_cut(cut):
            cut = original
        new.append(cut)
    remaining = iter(new)
    merged = []
    for cut in previous["cuts"]:
        entry = cut if cut["id"] in hidden else next(remaining, None)
        if entry:
            merged.append(entry)
    merged.extend(remaining)
    keys = {"first", *(cut["id"] for cut in merged)}
    checks = {key: expr for key, expr in previous["checks"].items() if key in keys}
    if visible["bodyLimit"] != incoming["bodyLimit"]:
        checks.pop("first", None)
        checks.update(incoming["checks"])
    names = {key: name for key, name in previous["names"].items() if key in hidden}
    return settings({"cuts": merged, "names": {**names, **incoming["names"]}, "checks": checks})


def check_status(expression, pages):
    if not expression:
        return "off"
    matches = False
    for alternative in expression.split(","):
        accepted = True
        for condition in alternative.split("&"):
            term = CHECK_TERM.fullmatch(condition)
            if not term:
                return "invalid"
            if term[1] is not None:
                low, high = int(term[1]), int(term[2])
                if low > high:
                    return "invalid"
                accepted = accepted and pages is not None and low <= pages <= high
            elif pages is not None:
                accepted = accepted and COMPARISON[term[3]](pages, int(term[4]))
        matches |= accepted
    return ("pass" if matches else "fail") if pages is not None else "unknown"


def decisions(raw, rules):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or set(raw) - {"occurrences", "sharedPages", "lastBodyPage"}:
        raise SplitError("invalid_choice", "Unrecognized snapshot choices.")
    chosen = {}
    keys = {cut["id"] for cut in rules["cuts"] if cut["kind"] != "page"}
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
    if cut["kind"] in PRESETS:
        return cut["kind"]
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


@dataclass
class _Boundary:
    cut: dict
    # The source may put material on both sides of the boundary on one page.
    start: int | None = None
    previous_end: int | None = None
    edge: int | None = None
    position: tuple[int, int] | None = None
    possible: tuple[int, int] | None = None


def issue(cut, kind, message, candidates=(), *, blocking=None):
    return {"cutId": cut["id"], "kind": kind, "message": message, "candidates": list(candidates),
            "blocking": cut["enabled"] if blocking is None else blocking}


def resolve_boundary(analysis, cut, choices, total, issues):
    bound = _Boundary(cut)
    if cut["kind"] == "page":
        after = cut["after"]
        if after >= total:
            issues.append(issue(cut, "range", "This cut is outside the PDF or leaves an empty part."))
        else:
            bound.start, bound.previous_end, bound.edge = after + 1, after, after
            bound.position = (2 * bound.start, -1)
        return bound

    found = (analysis.locate_preset(cut["kind"]) if cut["kind"] in PRESETS
             else analysis.locate(cut["marker"]))
    candidates = found["candidates"]
    selected = choices.get("occurrences", {}).get(cut["id"])
    if selected is not None:
        candidates = [candidate for candidate in candidates if candidate["key"] == selected]
        if len(candidates) != 1:
            raise SplitError("invalid_choice", "The selected occurrence does not belong to this PDF.")
    elif found["status"] != "found" or len(candidates) != 1:
        if candidates and all(number(c.get("page"), 1, total) for c in candidates):
            bound.possible = (min(2*c["page"] for c in candidates), max(2*c["page"]+1 for c in candidates))
        if found["status"] == "choose":
            issues.append(issue(cut, "occurrence", "Choose the source occurrence for this PDF.", candidates))
        else:
            issues.append(issue(cut, "unresolved", "This marker has no confirmed physical page.", candidates))
        return bound
    candidate = candidates[0]
    page, shared = candidate.get("page"), candidate.get("shared")
    if not number(page, 1, total):
        issues.append(issue(cut, "unresolved", "This occurrence could not be placed on a physical page.", candidates))
        return bound
    bound.start = page
    # Printed source order distinguishes different sections beginning on the same shared page.
    bound.position = (2*page + int(shared is not False), candidate.get("sourceOrder", -1) if shared is not False else -1)
    bound.previous_end = None if shared is None else page if shared else page - 1
    side = choices.get("sharedPages", {}).get(cut["id"])
    if shared is False:
        bound.edge = page - 1
    elif side:
        bound.edge = page if side == "previous" else page - 1
    elif cut["enabled"]:
        issues.append(issue(cut, "shared", "Choose which part includes this physical page.", candidates))
    return bound


def physical_parts(ordered, document, rules, total, issues):
    edges = {}
    for bound in ordered:
        if not bound.cut["enabled"] or bound.edge is None:
            continue
        edge = bound.edge
        if not 1 <= edge < total or edge in edges:
            issues.append(issue(bound.cut, "range", "These cuts overlap, repeat a boundary, or leave an empty part."))
        edges[edge] = bound
    if any(item["blocking"] for item in issues):
        return []
    parts, names = [], set()
    start, previous = 1, None
    stem = Path(document).stem
    for ordinal, stop in enumerate([*sorted(edges), total], start=1):
        cut_id = previous["id"] if previous is not None else None
        name = rules["names"].get(cut_id or "first") or default_name(stem, previous, ordinal)
        try:
            name = filename(name)
        except SplitError as error:
            issues.append(issue(previous or {"id": "first", "enabled": True}, "name", str(error)))
            return []
        if name.casefold() in names:
            issues.append(issue(previous or {"id": "first", "enabled": True}, "name", "Give each output a different filename."))
            return []
        names.add(name.casefold())
        parts.append({"id": f"p{ordinal}", "cutId": cut_id, "name": name, "from": start, "to": stop})
        if stop in edges:
            previous = edges[stop].cut
        start = stop + 1
    return parts


def in_document(cut, total):
    return cut["kind"] != "page" or 0 < cut["after"] < total


def table_plan(analysis, document, rules, choices):
    body = dict(analysis.body())
    total = body["total"]
    issues = []
    bounds = [resolve_boundary(analysis, cut, choices, total, issues) for cut in rules["cuts"] if cut.get("after") != 0]
    # A known page outside this edition cannot split any of its logical sections.
    active = [b for b in bounds if in_document(b.cut, total)]
    if not active and "lastBodyPage" in choices:
        page = choices["lastBodyPage"]
        if not number(page, maximum=total) or body["basis"] != "ambiguous":
            raise SplitError("invalid_choice", "That body-page confirmation does not apply to this PDF.")
        body.update(lastBodyPage=page, basis="manual")
    limit, last = rules["bodyLimit"], body["lastBodyPage"]
    body.update(mode="section" if active else "automatic", limit=limit,
                overBy=max(0, last - limit) if limit and last is not None else None)

    ordered = sorted((b for b in active if b.position is not None), key=lambda b: (b.position, b.cut["id"]))
    uncertain = [b for b in active if b.position is None]
    parts = physical_parts(ordered, document, rules, total, issues)
    owner = {part["cutId"] or "first": part["id"] for part in parts}

    def row(key, start=None, end=None, part=None):
        pages = max(0, end - start + 1) if start is not None and end is not None else None
        expression = rules["checks"].get(key, "")
        return {"id": key, "from": start, "to": end, "pages": pages, "check": expression,
                "status": check_status(expression, pages), "partId": part}

    first_part = owner.get("first")
    rows = {"first": row("first", 1, last if not active else None, first_part)}
    selected = [b for b in ordered if b.cut["enabled"]]

    def preceding_part(before):
        if not before:
            return first_part
        return owner[max(before, key=lambda b: b.edge).cut["id"]]

    def containing_part(bound):
        if not parts or bound is None:
            return first_part
        if bound.cut["enabled"]:
            return owner[bound.cut["id"]]
        at = [b for b in selected if b.position == bound.position]
        if at:
            return owner[at[0].cut["id"]] if len(at) == 1 else None
        return preceding_part([b for b in selected if b.position < bound.position])
    # Body starts at physical page 1. Each logical interval then runs to the next
    # source boundary; a truly shared page belongs to both neighboring intervals.
    for index in range(-1, len(ordered)):
        here = ordered[index] if index >= 0 else None
        following = ordered[index+1] if index+1 < len(ordered) else None
        key = here.cut["id"] if here else "first"
        start = here.start if here else 1
        end = following.previous_end if following else total
        low = here.position[0] if here else 0
        high = following.position[0] if following else 2*total+2
        if any(b.possible is None or b.possible[0] <= high and b.possible[1] >= low for b in uncertain):
            end = None
        # Two identical logical starts cannot identify two independent page counts.
        if here and ((index > 0 and here.position == ordered[index-1].position)
                     or following and here.position == following.position):
            end = None
            if rules["checks"].get(key):
                issues.append(issue(here.cut, "range", "Overlapping starts cannot identify this logical section's length.",
                                    blocking=False))
        if active:
            rows[key] = row(key, start, end, containing_part(here))

    # A row with an unresolved position may still have a known merged download.
    # Compare its possible locations with enabled boundaries, never table order.
    for bound in uncertain:
        part = first_part if len(parts) == 1 else None
        if parts and bound.possible:
            low, high = bound.possible
            before_low = [b for b in selected if b.position[0] < low]
            before_high = [b for b in selected if b.position[0] <= high]
            if before_low == before_high:
                part = preceding_part(before_low)
        rows[bound.cut["id"]] = row(bound.cut["id"], part=part)
    result = [rows["first"], *(rows.get(cut["id"]) or row(cut["id"]) for cut in rules["cuts"])]
    return parts, issues, body, result


def bounded(analysis, document, rules, choices):
    """Compatibility for callers consuming the physical downloads and automatic body count."""
    return table_plan(analysis, document, rules, choices)[:3]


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
