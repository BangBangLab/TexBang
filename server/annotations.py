"""Shared annotation lifecycle, access checks and import of manifest threads."""
from __future__ import annotations

import re
import secrets
from pathlib import Path

from nexttex import sshpaths, webmap
from server.collab.comments import CommentError, Comments, _clean, _decode, _now as now
from server.collab.highlights import describe, legacy_anchor, resolve, saved_anchors
from server.context import get_context
from texbang.highlights import Conflict, Highlights


def manuscript(path):
    return bool(path) and webmap.source_candidate(Path(path))


def identity(principal):
    if principal is None:
        return {"name": "Unnamed", "peer": "system"}
    return {"name": principal.display_name or principal.email or "Unnamed", "peer": principal.id}


def fresh(doc, person, purpose="revision"):
    return dict(documentId=doc, creator=person["peer"], owner=person["peer"], created=now(),
                purpose=purpose, status="open", author="user", comment=None, round=1,
                messages=[], resolved={}, suggestion="")


def message(person, body, turn, role="reply", agent=False):
    return dict(person, id="m" + secrets.token_hex(6), at=now(), body=_clean(body),
                agent=agent, role=role, round=turn)


def _from_thread(session, thread):
    path = thread["path"]
    root = session.deps.root_of(path, list(session.documents)) if manuscript(path) else None
    doc = (root and session.collab.file_id_for(root)) or thread["file_id"]
    messages = []
    for i, item in enumerate(thread["messages"]):
        messages.append(dict(id=str(item.get("id") or "m" + secrets.token_hex(6)),
                             name=item["name"], peer=item["peer"], body=item["body"],
                             at=item.get("at") if isinstance(item.get("at"), (int, float)) else 0,
                             agent=item.get("agent") is True, round=1,
                             role="reply" if i or item.get("agent") else "instruction"))
    first = messages[0] if messages else {}
    data = fresh(doc, {"peer": first.get("peer", "")}, "discussion")
    item = legacy_anchor(session.collab, thread)
    data.update(id=thread["id"], created=thread["created"], messages=messages,
                resolved=thread["resolved"], status="resolved" if thread["resolved"] else "open",
                anchors=[item], comment=first.get("body") if not first.get("agent") else None,
                suggestion=thread["suggestion"], suggestionQuote=thread["quote"])
    return data


def _legacy(session):
    for thread in Comments(session.collab, dict).listing():
        # Manifest keys were supplied by peers. They must not collide with
        # a highlight or become an unaddressable URL in the new collection.
        if not re.fullmatch(r"c[0-9a-f]{12}", thread["id"]):
            thread["id"] = "c" + secrets.token_hex(6)
        yield _from_thread(session, thread)


def records(session):
    pid = session.project.id
    ctx = get_context()
    if ctx.projects.get_project(pid) is None:
        # Disk-only projects can predate the lab registry.
        root = session.project.root
        ctx.projects.register_project(pid, session.project.config.name or root.name, root,
                                      source_kind="ssh" if sshpaths.origin(root) else "local")
    db = Highlights(ctx.db, pid)
    db.import_once(lambda: _legacy(session))
    return db


def archive(mark, person, **extra):
    return dict(mark, status="resolved", resolved=dict(person, at=now(), **extra))


def next_round(mark, person):
    history = mark.get("history", [])
    if mark["author"] != "agent":
        history = [*history, dict(round=mark["round"], anchors=mark["anchors"], by=person,
                                  at=now(), suggestion=mark["suggestion"])]
    return dict(mark, status="open", resolved={}, owner=person["peer"], author="user",
                round=mark["round"] + 1, comment=None, suggestion="", history=history)


def instruction(mark, person, body):
    """Only the author of this round may edit its instruction in place."""
    if mark["owner"] and mark["owner"] != person["peer"]:
        raise Conflict("Reply to this annotation instead.")
    messages = list(mark["messages"])
    index = next((i for i, m in enumerate(messages)
                  if m["round"] == mark["round"] and m["role"] == "instruction"), None)
    body = body.strip()
    if index is None:
        if body:
            messages.append(message(person, body, mark["round"], "instruction"))
    elif body:
        messages[index] = dict(messages[index], body=_clean(body))
    else:
        del messages[index]
    return dict(mark, comment=body or None, messages=messages, owner=person["peer"])


def reply(mark, person, body, agent=False):
    if mark["status"] == "resolved":
        raise CommentError("Reopen the annotation before replying.")
    return dict(mark, messages=[*mark["messages"], message(person, body, mark["round"], agent=agent)])


def deletion(mark, person, manager):
    creator = mark["creator"]
    shared = any(not m["agent"] and m["peer"] != (creator or person["peer"]) for m in mark["messages"])
    return (manager or creator == person["peer"] or (not creator and not shared)), shared


def manager(session, principal):
    return bool(principal and principal.is_user and (principal.is_admin or
                get_context().projects.role_for(session.project.id, principal.id) == "owner"))


def check_delete(mark, person, manage, confirmed):
    allowed, shared = deletion(mark, person, manage)
    if not allowed:
        raise PermissionError("Only the author or a project owner can delete this annotation.")
    if shared and not confirmed:
        raise Conflict("Confirm deletion of the conversation with other writers.")


def public(mark, person=None, manage=False):
    """A view of a thread. Never serialize anchors, saved layouts or undo data."""
    result = {k: mark[k] for k in ("id", "revision", "author", "comment", "created", "purpose",
                                   "status", "round", "suggestion")}
    result["messages"] = [dict(m) for m in mark["messages"]]
    result["resolved"] = dict(mark["resolved"])
    if person is not None:
        first = saved_anchors(mark)[0]
        result["quote"] = first.get("originalQuote", first["quote"])
        result["history"] = [dict(round=h["round"], at=h["at"], by=h["by"],
                                  quotes=[a["quote"] for a in h["anchors"]], suggestion=h["suggestion"])
                             for h in mark.get("history", [])]
        peer = person["peer"]
        for m in result["messages"]:
            m["mine"] = m["peer"] == peer
        if result["resolved"]:
            result["resolved"]["mine"] = mark["resolved"].get("peer") == peer
        result["mine"] = mark["creator"] == peer
        result["canInstruct"] = not mark["owner"] or mark["owner"] == peer
        result["canDelete"], result["needsConfirmation"] = deletion(mark, person, manage)
        anchors = mark["anchors"]
        result["canSuggest"] = (len(anchors) == 1 and bool(anchors[0].get("exactSelection"))
                                and not anchors[0].get("detached") and not mark["suggestion"])
        result["canRevise"] = all(manuscript(a["path"]) for a in anchors)
    return result


class Threads:
    """Compatibility API for collaborative comments, the drawer and reply letters."""

    def __init__(self, session, principal=None, *, agent=None):
        self.session = session
        self.person = agent or identity(principal)
        self.agent = bool(agent or (principal and principal.is_agent))
        self.manage = manager(session, principal)
        self.db = records(session)

    def _get(self, key):
        try:
            return self.db.get(key)
        except Conflict:
            raise CommentError("there is no such thread, somebody may have deleted it") from None

    def _write(self, old, new):
        self.db.change(old, new)
        self.session.note_comments()

    def listing(self):
        result = []
        store = self.session.collab
        for mark in self.db.listing():
            anchors = saved_anchors(mark)
            first = anchors[0]
            thread = public(mark, None if self.agent else self.person, self.manage)
            ranges = [describe(store, a, agent=self.agent) for a in anchors]
            front = ranges[0]
            root = store.files.get(mark["documentId"])
            thread.update(path=front["file"], line=front.get("startLine", first.get("line", 1)),
                          quote=first.get("originalQuote", first["quote"]), file_id=first["fileId"], ranges=ranges,
                          document=(root or {}).get("path") or front["file"],
                          detached=any(r["location"] == "detached" for r in ranges))
            result.append(thread)
        return sorted(result, key=lambda t: (t["path"], t["line"], t["created"]))

    def open_threads(self, relative=""):
        return [t for t in self.listing() if not t["resolved"] and (not relative or t["path"] == relative)]

    def create(self, relative, start, end, quote, line, body, suggestion=""):
        file_id = self.session.collab.file_id_for(relative)
        if not file_id:
            raise CommentError("This file is not shared.")
        if _decode(start) is None or _decode(end) is None:
            raise CommentError("The comment's position could not be read.")
        first = message(self.person, body, 1, agent=self.agent)
        thread = _from_thread(self.session, dict(
            id="c" + secrets.token_hex(6), file_id=file_id, path=relative, line=max(1, line),
            start=start, end=end, quote=quote, created=first["at"], resolved={},
            messages=[first], suggestion=_clean(suggestion) if suggestion else ""))
        if not self.agent and manuscript(relative):
            thread["purpose"] = "revision"
        self._write(None, thread)
        return thread["id"]

    def reply(self, key, body, *, agent=False):
        old = self._get(key)
        self._write(old, reply(old, self.person, body, agent or self.agent))

    def resolve(self, key, resolved):
        old = self._get(key)
        if self.agent and old["purpose"] == "revision":
            raise CommentError("Revision requests must be completed by the revision tool.")
        if bool(old["resolved"]) != resolved:
            self._write(old, archive(old, self.person) if resolved else next_round(old, self.person))

    def delete(self, key, confirmed=False):
        old = self._get(key)
        check_delete(old, self.person, self.manage, confirmed)
        self._write(old, None)

    def suggested_change(self, key, revision=None):
        mark = self._get(key)
        if revision is not None and revision != mark["revision"]:
            raise Conflict("The suggestion has changed.")
        if not mark["suggestion"] or mark["resolved"] or len(mark["anchors"]) != 1:
            raise CommentError("that thread suggests no change")
        path, source, span = resolve(self.session.collab, mark["anchors"][0])
        if not span or source.text[span.a:span.b] != mark["suggestionQuote"]:
            raise CommentError("the text it suggests a change to has changed since")
        return path, span.a, span.b, mark["suggestion"], source.text, mark

    def accepted(self, mark):
        self._write(mark, archive(mark, self.person, accepted=True))
