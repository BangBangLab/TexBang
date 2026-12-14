"""Glue between project manifests, immutable build maps and review transactions."""
from __future__ import annotations

import secrets
from pathlib import Path

from nexttex import webmap
from nexttex.highlights.source import Span, inline_code, plain, source_index
from server import runtime as rt
from server.collab.highlights import anchor, describe, resolve
from server.context import get_context
from server.highlight_layouts import HIT_VERSION, manuscript, view
from texbang.highlights import Conflict, Highlights


def document_id(session, document):
    _, name = rt.safe_rel_user_path(session, document)
    key = session.collab.file_id_for(name)
    if not key or not webmap.source_candidate(Path(name)):
        raise ValueError("Unknown manuscript")
    return key


def records(session):
    pid = session.project.id
    rt.ensure_project_in_db(pid)
    return Highlights(get_context().db, pid)


def _anchors(mark):
    """Recover an inline example dropped from an older single drag.

    Both saved contexts must prove the entire gap was one literal call.
    Keep the original endpoints and never infer a join from today's text.
    """
    items = mark["anchors"]
    saved = mark.get("placement", {}).get("layout", "")
    if len(items) < 2 or mark["author"] != "user" or not saved or ":" in saved:
        return items
    result = [items[0]]
    for item in items[1:]:
        left = result[-1]
        length = item["a"] - left["b"]
        if (left["kind"] == item["kind"] == "text" and not left["element"] and not item["element"]
                and left["fileId"] == item["fileId"] and left["sha"] == item["sha"]
                and 0 < length <= len(left["after"])):
            gap = left["after"][:length]
            code = gap.strip(" \t")
            match = next(inline_code(code), None)
            if (match and match[0] == Span(0, len(code)) and not plain(code)
                    and item["before"].endswith(gap)):
                result[-1] = dict(left, b=item["b"], end=item["end"], after=item["after"],
                                  quote=left["quote"] + gap + item["quote"],
                                  repeated=left["repeated"] and item["repeated"])
                continue
        result.append(item)
    return result


def _present(session, mark, document, key, layout, *, agent=False):
    return {k: mark[k] for k in ("id", "revision", "author", "comment")} | {
        "document": document,
        **({"placement": mark["placement"]["box"]} if not agent and key and
           mark.get("placement", {}).get("layout") in (key, key.removeprefix(HIT_VERSION)) else {}),
        "ranges": [describe(session.collab, a, layout, agent=agent) for a in _anchors(mark)]}


def listing(session, document="", key="", *, agent=False, author="", mark_id=""):
    doc = document_id(session, document) if document else ""
    layout = view(session, doc, key)
    result = []
    for mark in records(session).listing(doc):
        if author and mark["author"] != author or mark_id and mark["id"] != mark_id:
            continue
        root = session.collab.files.get(mark["documentId"])
        if root and not root.get("trashed"):
            result.append(_present(session, mark, root["path"], key, layout, agent=agent))
    return result


async def changed(session):
    await session.events.publish({"type": "highlights_changed"})


def _input_file(session, doc, names, name):
    target, path = manuscript(session, name)
    if path not in names and not any(root == doc and path in layout.sources
                                     for root, layout in session.highlight_layouts.values()):
        raise ValueError("The file is not an input of this manuscript")
    return target, path


def _source_anchors(session, doc, request):
    """Validate against the live buffer, even if no build has succeeded yet."""
    if not request.selections:
        raise ValueError("Select some source text")
    _, path = _input_file(session, doc, session.deps.reachable([request.document]), request.file)
    file_id = session.collab.file_id_for(path)
    body = session.collab.body(file_id) if file_id else None
    if body is None:
        raise Conflict("Source file is no longer available")
    source = source_index(str(body))
    anchors = []
    for part in request.selections:
        start, end = source.bounds(part.line)
        at = start + part.column - 1
        if at > end or not source.text.startswith(part.text, at):
            raise Conflict("The selected source changed")
        if anchors and at < anchors[-1]["b"]:
            raise ValueError("Overlapping source ranges")
        span = Span(at, at + len(part.text))
        anchors.append(dict(anchor(session.collab, path, span), exactSelection=True))
    return anchors


def apply_user(session, who, request):
    db = records(session)
    doc = document_id(session, request.document)
    history = session.highlight_undo
    op = request.op
    if op == "undo":
        step = history.get(request.undo)
        if not step or step[:2] != (who, doc):
            raise Conflict("Undo is no longer available")
        _, _, prior, current = step
        restored = db.change(current, prior, replace=bool(prior and current and prior["id"] != current["id"]))
        del history[request.undo]
        if restored:
            _advance(history, who, restored, prior["revision"])
        return {"id": restored["id"] if restored else None}
    if op == "acceptAll":
        db.accept_all(doc, request.visible)
        return {}
    old = None if op in ("create", "source") else db.get(request.id, request.revision, doc)
    new = dict(old) if old else {"documentId": doc, "author": "user", "comment": None}
    if op == "source":
        new["anchors"] = _source_anchors(session, doc, request)
        layout = None
    elif op in ("create", "resize"):
        if new["author"] != "user":
            raise ValueError("Only user highlights can be resized")
        layout = view(session, doc, request.layout)
        if not layout:
            raise ValueError("A preview mapping is required")
        selected = layout.select(request.hits, request.side)
        anchors = [anchor(session.collab, p, s, layout.sources[p]) for p, s in selected]
        if old:
            original = _anchors(old)
            replaced = set(request.fragments or [request.fragment])
            if not replaced <= set(range(len(original))):
                raise Conflict("Fragment no longer exists")
            remaining = [a for i, a in enumerate(original) if i not in replaced]
            remaining[min(replaced):min(replaced)] = anchors
            anchors = remaining
        new["anchors"] = list({(a["fileId"], a["a"], a["b"], a["element"].get("appearance")): a
                               for a in anchors}.values())
        new.pop("placement", None)
        if request.placement and not request.side:
            new["placement"] = {"layout": request.layout, "box": request.placement.model_dump()}
    elif op in ("delete", "accept"):
        if (op == "accept") != (old["author"] == "agent"):
            raise Conflict("Highlight changed")
        new = None
    elif op in ("comment", "return", "clear"):
        if (op == "return") != (old["author"] == "agent"):
            raise Conflict("Highlight changed")
        comment = request.comment.strip() if op != "clear" else ""
        new.update(author="user", comment=comment or None)
    else:
        raise ValueError("Unknown highlight operation")
    made = db.change(old, new, replace=op == "return")
    if op == "comment":
        _advance(history, who, made, old["revision"])
        return {"id": made["id"], "revision": made["revision"]}
    token = secrets.token_urlsafe(18)
    history[token] = (who, doc, old, made)
    while len(history) > 200:
        history.pop(next(iter(history)))
    reply = {"id": made["id"] if made else None, "undo": token}
    if op in ("create", "source", "resize"):
        # The drawing reader can show the committed mark immediately.
        # Other readers still resolve the change in their own layout.
        reply["mark"] = _present(session, made, request.document, request.layout if layout else "", layout)
    return reply


def _advance(history, who, mark, revision):
    # Native input undo owns typing. A save by this editor advances the
    # expected revision of their last gesture but never another peer's.
    for key, (user, doc, previous, current) in reversed(history.items()):
        if user == who and current and current["id"] == mark["id"] and current["revision"] == revision:
            history[key] = (user, doc, previous, mark)
            break


def complete(session, args):
    db = records(session)
    if not isinstance(args.get("highlightId"), str) or type(args.get("expectedRevision")) is not int:
        raise ValueError("Specify the highlight id and its integer revision")
    old = db.get(args["highlightId"], args["expectedRevision"])
    if old["author"] != "user":
        raise Conflict("Already completed")
    replacements = args.get("replacements")
    if not isinstance(replacements, list) or not replacements:
        raise ValueError("Supply the edited source ranges or a deletion point")
    root = session.collab.files.get(old["documentId"])
    if not root or root.get("trashed"):
        raise Conflict("The main document is no longer available")
    names = session.deps.reachable([root["path"]])
    anchors = []
    for item in replacements:
        if not isinstance(item, dict) or not isinstance(item.get("file"), str):
            raise ValueError("Each replacement needs a source file")
        if type(item.get("deleted", False)) is not bool or not isinstance(item.get("text", ""), str):
            raise ValueError("Invalid deletion flag or replacement text")
        target, path = _input_file(session, old["documentId"], names, item["file"])
        file_id = session.collab.file_id_for(path)
        body = session.collab.body(file_id) if file_id else None
        if body is None or str(body) != target.read_text(encoding="utf-8"):
            raise Conflict("Wait for collaboration sync, then verify the edited range")
        source = source_index(str(body))
        if not all(type(item.get(k)) is int for k in ("startLine", "endLine")):
            raise ValueError("Supply the first and last source line")
        span = source.region(item["startLine"], item["endLine"], item.get("startColumn"), item.get("endColumn"))
        if item.get("text") and "startColumn" not in item and "endColumn" not in item:
            body_text = source.text[span.a:span.b]
            if body_text.count(item["text"]) == 1:
                a = span.a + body_text.index(item["text"])
                b = a + len(item["text"])
                span = next((p for p in source.by_line.get(source.line(a), ()) if (p.a, p.b) == (a, b)), Span(a, b))
        if "text" in item and item["text"] != source.text[span.a:span.b]:
            raise Conflict("Edited text has changed")
        if item.get("deleted"):
            span = Span(span.a, span.a, "gap", {"side": "before", "deleted": True})
        elif span.a == span.b:
            raise ValueError("Empty replacement. Use deleted for a deletion point.")
        else:
            # A title can occur on the cover, a committee page and in the
            # contents. Preserve the occurrence if this edit still covers it.
            roles = set()
            for previous in old["anchors"]:
                if previous["fileId"] == file_id:
                    _, _, current = resolve(session.collab, previous)
                    if current and current.a < span.b and span.a < current.b:
                        roles.add(current.meta.get("appearance", ""))
            if len(roles) == 1 and (role := roles.pop()):
                span = span.at_appearance(role)
        revised = anchor(session.collab, path, span)
        if any(a.get("exactSelection") or a.get("optionalPreview") for a in old["anchors"]):
            revised["optionalPreview"] = True
        anchors.append(revised)
    if not isinstance(args.get("comment", ""), str):
        raise ValueError("Comment must be plain text")
    comment = args.get("comment", "").strip() or None
    if any(a["element"].get("deleted") for a in anchors) and not comment:
        comment = "Deleted: " + " ".join(a["quote"] for a in _anchors(old))[:180]
    if comment and len(comment) > 20000:
        raise ValueError("Comment too long")
    made = db.change(old, {"documentId": old["documentId"], "author": "agent", "anchors": anchors,
                           "comment": comment}, replace=True)
    return {"id": made["id"], "revision": made["revision"]}
