"""Glue between project manifests, immutable build maps and review transactions."""
from __future__ import annotations

import secrets

from nexttex.highlights.source import Span, inline_code, plain, source_index
from server import annotations as notes, runtime as rt
from server.annotations import records
from server.collab.highlights import anchor, describe, resolve
from server.highlight_layouts import HIT_VERSION, manuscript, view
from texbang.highlights import Conflict


def document_id(session, document):
    _, name = rt.safe_rel_user_path(session, document)
    key = session.collab.file_id_for(name)
    if not key or session.collab.files[key].get("trashed"):
        raise ValueError("Unknown manuscript")
    return key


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


def _present(session, mark, document, key, layout, *, agent=False, person=None, manage=False):
    return notes.public(mark, person, manage) | {
        "document": document,
        **({"placement": mark["placement"]["box"]} if not agent and key and
           mark.get("placement", {}).get("layout") in (key, key.removeprefix(HIT_VERSION)) else {}),
        "ranges": [describe(session.collab, a, layout, agent=agent) for a in _anchors(mark)]}


def listing(session, document="", key="", *, agent=False, author="", mark_id="", principal=None):
    doc = document_id(session, document) if document else ""
    layout = view(session, doc, key)
    result = []
    person = None if agent else notes.identity(principal)
    manage = notes.manager(session, principal)
    for mark in records(session).listing(doc):
        if mark["status"] == "resolved" or agent and mark["purpose"] != "revision":
            continue
        if author and mark["author"] != author or mark_id and mark["id"] != mark_id:
            continue
        root = session.collab.files.get(mark["documentId"])
        if root and not root.get("trashed"):
            result.append(_present(session, mark, root["path"], key, layout, agent=agent, person=person, manage=manage))
    return result


async def changed(session):
    await session.events.publish({"type": "comments_changed"})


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
    if request.file == request.document:
        _, path = rt.safe_rel_user_path(session, request.file)
    else:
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


def _undo(history, db, who, doc, token):
    step = history.get(token)
    if not step or step[:2] != (who, doc):
        raise Conflict("Undo is no longer available")
    restored = []
    with db.db.transaction():
        for prior, current in step[2]:
            made = db.change(current, prior)
            if made:
                restored.append((made, prior["revision"]))
    del history[token]
    for made, revision in restored:
        _advance(history, who, made, revision)
    return {"id": restored[0][0]["id"] if len(restored) == 1 else None}


def _advance(history, who, mark, revision):
    # Native input undo owns typing. Advance the same writer's gesture only.
    for user, _, changes in reversed(history.values()):
        if user != who:
            continue
        for i, (previous, current) in enumerate(changes):
            if current and current["id"] == mark["id"] and current["revision"] == revision:
                changes[i] = (previous, mark)
                return


def _record(history, who, doc, changes):
    token = secrets.token_urlsafe(18)
    history[token] = (who, doc, changes)
    while len(history) > 200:
        history.pop(next(iter(history)))
    return token


def _preview_anchors(session, doc, request, old):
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
    return layout, list({(a["fileId"], a["a"], a["b"], a["element"].get("appearance")): a
                         for a in anchors}.values())


def apply_user(session, principal, request):
    db = records(session)
    who = principal.session_id or principal.id
    person = notes.identity(principal)
    manage = notes.manager(session, principal)
    doc = document_id(session, request.document)
    history = session.highlight_undo
    op = request.op
    if op == "undo":
        return _undo(history, db, who, doc, request.undo)
    if op == "acceptAll":
        changes = []
        with db.db.transaction():
            for key, rev in request.visible.items():
                mark = db.get(key, rev, doc)
                if mark["status"] != "modified":
                    raise Conflict("Only modified annotations can be accepted.")
                changes.append((mark, db.change(mark, notes.archive(mark, person))))
        return {"undo": _record(history, who, doc, changes)} if changes else {}
    old = None if op in ("create", "source") else db.get(request.id, request.revision, doc)
    if old and (old["status"] == "resolved") != (op == "reopen") and op != "delete":
        raise Conflict("The annotation status changed.")
    if old and old["status"] == "modified" and op not in ("accept", "return"):
        raise Conflict("Accept or return the Agent change first.")
    if op in ("accept", "return") and old["status"] != "modified":
        raise Conflict("Only Agent changes can be accepted or returned.")
    new = dict(old) if old else notes.fresh(doc, person)
    layout = None
    if op in ("source", "relocate"):
        if old and old["suggestion"]:
            raise Conflict("A proposed replacement cannot be moved.")
        new["anchors"] = _source_anchors(session, doc, request)
        new.pop("placement", None)
        if not notes.manuscript(request.file):
            new["purpose"] = "discussion"
    elif op in ("create", "resize"):
        if new["suggestion"]:
            raise Conflict("A proposed replacement cannot be resized.")
        layout, new["anchors"] = _preview_anchors(session, doc, request, old)
        new.pop("placement", None)
        if request.placement and not request.side:
            new["placement"] = {"layout": request.layout, "box": request.placement.model_dump()}
    elif op == "delete":
        notes.check_delete(old, person, manage, request.confirmed)
        new = None
    elif op in ("accept", "resolve"):
        new = notes.archive(old, person)
    elif op in ("reopen", "return"):
        new = notes.next_round(old, person)
        if request.comment:
            new = notes.instruction(new, person, request.comment)
    elif op == "purpose":
        if request.purpose == "revision" and not all(notes.manuscript(a["path"]) for a in old["anchors"]):
            raise ValueError("Only LaTeX content can be revised.")
        new["purpose"] = request.purpose
    elif op in ("comment", "clear"):
        new = notes.instruction(old, person, request.comment if op == "comment" else "")
    elif op == "reply":
        new = notes.reply(old, person, request.comment)
    elif op == "suggest":
        if not notes.public(old, person)["canSuggest"] or not request.suggestion.strip():
            raise ValueError("Select one continuous source range to suggest a change.")
        _, source, span = resolve(session.collab, old["anchors"][0])
        if not span or source.text[span.a:span.b] != old["anchors"][0]["quote"]:
            raise Conflict("The selected text has changed.")
        new.update(suggestion=request.suggestion, suggestionQuote=old["anchors"][0]["quote"])
    else:
        raise ValueError("Unknown annotation operation")
    made = db.change(old, new)
    result = {"id": made["id"] if made else None, "revision": made["revision"] if made else None}
    if op == "comment":
        _advance(history, who, made, old["revision"])
    else:
        result["undo"] = _record(history, who, doc, [(old, made)])
    if op in ("create", "source", "resize", "relocate"):
        result["mark"] = _present(session, made, request.document, request.layout if layout else "",
                                  layout, person=person, manage=manage)
    return result


def complete(session, args, principal):
    db = records(session)
    if not isinstance(args.get("highlightId"), str) or type(args.get("expectedRevision")) is not int:
        raise ValueError("Specify the highlight id and its integer revision")
    old = db.get(args["highlightId"], args["expectedRevision"])
    if old["purpose"] != "revision" or old["status"] != "open":
        raise Conflict("Only open revision requests can be completed.")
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
    person = notes.identity(principal)
    messages = list(old["messages"])
    if comment:
        messages.append(notes.message(person, comment, old["round"], "completion", agent=True))
    previous = dict(round=old["round"], anchors=old["anchors"], suggestion=old["suggestion"],
                    by=person, at=notes.now())
    new = dict(old, author="agent", status="modified", anchors=anchors, comment=comment,
               messages=messages, suggestion="", history=[*old.get("history", []), previous])
    new.pop("placement", None)
    made = db.change(old, new)
    return {"id": made["id"], "revision": made["revision"]}
