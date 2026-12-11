"""Deleted files, kept until somebody says otherwise.

Deleting a chapter is the one action in a writing app that cannot be taken
back by pressing undo, so it is not really a delete: an entry is written
here and the file is moved aside rather than removed.  Restoring puts it
back.

A *text* file also gets a final version recorded in its own history on the
way out, which is what lets the timeline end with the state it was in when
it went.  A figure or a dataset does not -- only files that decode as UTF-8
and come in under two megabytes do -- so for everything else the moved-aside
payload is the only copy there is, and it is the payload that protects it.

Nothing is ever cleaned up automatically.  A trash that empties itself after
thirty days is a trash that loses the thing you went looking for on day
thirty-one; the writer empties it, one entry at a time or all at once.

A deleted *directory* is one entry listing every file beneath it, so
restoring brings the folder back whole rather than as a scatter of files.

The payload is **moved**, not copied.  `.nexttex/` is inside the project, so
a rename is on the same filesystem and therefore instant whatever the size:
deleting a figures folder holding two hundred megabytes of PDFs must not
freeze the server while it compresses them, and restoring it must not do
the same again.  Text files still get a final version recorded in their own
history first, because that is cheap and it keeps the timeline honest.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from collections.abc import Callable

from .atomic import unique_name, write_atomically
from .history import History

#: Named `logger` rather than `log`, which on this class is the ledger.
logger = logging.getLogger("nexttex.trash")

# Directories whose contents are not *listed* in a trash entry: they are
# regenerated, and listing them would make an entry ten times its useful
# size.  They still travel, because the whole folder is moved in one piece.
#
# Matched against the path *inside the project*.  Matched against the whole
# absolute path, as this was, a project living anywhere under a directory
# called `.git` or `node_modules` had every one of its files skipped: no
# final versions, a count of zero, nothing restored and nothing forgotten.
SKIP_DIRS = {".git", "__pycache__", ".nexttex", "node_modules"}

# Above this, a file's text is not worth a final version -- it is a figure
# or a dataset, and the trash keeps its bytes anyway.
MAX_TEXT_VERSION_BYTES = 2_000_000

#: What `delete` makes: "t", the millisecond, and six hex characters.  An id
#: read back out of the ledger is checked against this before it is joined
#: onto a path, and `entries` does that checking so that nothing downstream
#: has to remember to.
_IS_ENTRY_ID = re.compile(r"t[0-9a-f]{1,20}")


@dataclass
class TrashedFile:
    path: str
    bytes: int
    #: The key the file's history is filed under, taken as it went: the
    #: collaboration file id, so a restore records under the same key
    #: whatever the file is called when it comes back and whatever has
    #: taken its name meanwhile.  Empty for an entry written before the
    #: history was keyed this way; those resolve by path on the way back.
    file_id: str = ""

    def as_dict(self) -> dict:
        data = {"path": self.path, "bytes": self.bytes}
        if self.file_id:
            data["file_id"] = self.file_id
        return data


@dataclass
class TrashEntry:
    id: str
    at: float
    by: str
    path: str
    kind: str                       # "file" or "dir"
    files: list[TrashedFile] = field(default_factory=list)
    dirs: list[str] = field(default_factory=list)
    #: What put this here, when it was not the writer asking.  Empty for
    #: the ordinary case, which is somebody pressing Delete, and the only
    #: case an entry written before this field existed can be.
    #:
    #: Every entry used to say `by: "you"` and nothing else, including the
    #: ones nobody asked for: a collaborator's deletion followed onto this
    #: disk, and a file replaced while rejoining a share.  A person whose
    #: figure has gone looks exactly here, and the record told them they
    #: had done it themselves.  The history one module over has carried
    #: `op`, `why` and a `source` token for this reason all along; this is
    #: the same idea in the same words.
    source: str = ""
    #: The same thing in a sentence, for anything that shows it.
    why: str = ""

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "at": self.at,
            "by": self.by,
            "path": self.path,
            "name": self.path.rsplit("/", 1)[-1],
            "kind": self.kind,
            "files": [f.as_dict() for f in self.files],
            "dirs": self.dirs,
            "count": len(self.files),
            "bytes": sum(f.bytes for f in self.files),
            "source": self.source,
            "why": self.why,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "TrashEntry":
        return cls(
            id=str(data.get("id") or ""),
            at=float(data.get("at") or 0.0),
            by=str(data.get("by") or "you"),
            path=str(data.get("path") or ""),
            kind=str(data.get("kind") or "file"),
            files=[
                TrashedFile(
                    path=str(item.get("path") or ""),
                    bytes=int(item.get("bytes") or 0),
                    file_id=str(item.get("file_id") or ""),
                )
                for item in (data.get("files") or [])
            ],
            dirs=[str(item) for item in (data.get("dirs") or [])],
            # Absent on every entry written before this field existed, and
            # read as the writer's own, so nothing already in anybody's
            # trash changes meaning.
            source=str(data.get("source") or ""),
            why=str(data.get("why") or ""),
        )


class Trash:
    """What has been deleted from one project, and how to get it back."""

    def __init__(
        self,
        root: Path,
        history: History,
        project_root: Path,
        *,
        identity: Callable[[], dict] | None = None,
    ):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.log = self.root / "entries.jsonl"
        self.history = history
        self.project_root = project_root
        #: Who this install is, for the versions written from here.  The
        #: trash records straight onto the history rather than through the
        #: session, so without this a delete or a restore on a shared
        #: project went out unstamped while every other record carried an
        #: id -- and unstamped means "written here" to whoever receives it.
        self._identity = identity
        self._lock = threading.RLock()

    def _who(self) -> dict:
        if self._identity is None:
            return {}
        try:
            return self._identity() or {}
        except Exception:
            return {}

    # -- reading -----------------------------------------------------------
    def entries(self) -> list[TrashEntry]:
        with self._lock:
            return self._entries_locked()

    def _entries_locked(self) -> list[TrashEntry]:
        try:
            lines = self.log.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out: list[TrashEntry] = []
        for line in lines:
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            # Every reader joins an entry's id onto a path and one of them
            # hands the result to `rmtree`, so an id that `delete` could not
            # have written is dropped here rather than at each use.  Nothing
            # is lost by dropping it: the payloads on disk are named by ids
            # this module made, so a line naming anything else names nothing.
            if not _IS_ENTRY_ID.fullmatch(str(data.get("id") or "")):
                logger.warning("ignoring a trash entry whose id is not one of ours")
                continue
            if data.get("removed"):
                out = [entry for entry in out if entry.id != data.get("id")]
                continue
            out.append(TrashEntry.from_dict(data))
        out.sort(key=lambda entry: entry.at, reverse=True)
        return out

    def find(self, entry_id: str) -> TrashEntry | None:
        return next((e for e in self.entries() if e.id == entry_id), None)

    def _holding(self, entry: TrashEntry) -> Path:
        """The directory one deleted thing is sitting in.

        The id is checked rather than trusted.  It is joined onto a path, and
        it comes out of `entries.jsonl`, which is a file on disk: the ids this
        module writes are `t<hex><hex>` and could never be anything else, but
        the ledger is a file and a file is whatever is in it.

        `entries` already refuses a line whose id is not one of ours, so this
        is the second lock on the same door.  It is worth having, because the
        caller below hands what this returns to `rmtree`.
        """
        if not _IS_ENTRY_ID.fullmatch(entry.id):
            raise PermissionError(f"not a trash entry id: {entry.id[:40]!r}")
        return self.root / entry.id

    def payload_of(self, entry: TrashEntry) -> Path:
        """Where a deleted file or folder is actually sitting."""
        return self._holding(entry) / Path(entry.path).name

    def _restore_target(self, relative: str) -> Path:
        """Where a restore is allowed to put something back.

        The path in a trash entry names where the file came from, and it is
        read back out of `entries.jsonl` rather than remembered, so it gets
        the same treatment every other path from outside this process gets:
        resolved, and then checked against the project root.

        The check that was here compared `target.relative_to(project_root)`
        *after* the rename had already happened, and `relative_to` is lexical
        -- `PurePosixPath("/p/../../x").relative_to("/p")` succeeds and
        returns `../../x` -- so it neither ran in time nor would have caught
        it.

        Deliberately *not* refusing control files, unlike the write paths a
        peer or an upload reaches.  Everything in the trash was in the project
        before it was deleted, so putting it back grants nothing that was not
        already there, and a writer who deletes their own `latexmkrc` and then
        changes their mind is doing something completely ordinary.  A fence
        that stops a person undoing their own delete is a bug, not a fence.
        """
        target = (self.project_root / relative).resolve()
        root = self.project_root.resolve()
        if target != root and root not in target.parents:
            raise PermissionError(f"that is not inside the project: {relative}")
        return target

    # -- writing -----------------------------------------------------------
    def _append(self, item: dict) -> None:
        with self._lock:
            try:
                with self.log.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(item) + "\n")
            except OSError:
                pass

    def _rewrite(self, entries: list[TrashEntry]) -> None:
        with self._lock:
            temp = self.log.with_name(self.log.name + ".tmp")
            try:
                temp.write_text(
                    "".join(json.dumps(entry.as_dict()) + "\n" for entry in entries),
                    encoding="utf-8",
                )
                temp.replace(self.log)
            except OSError:
                pass

    def delete(self, target: Path, *, by: str = "you",
               source: str = "", why: str = "") -> TrashEntry:
        """Take a file or directory out of the project, keeping everything.

        `source` and `why` are for a deletion the writer did not ask for,
        and both default to the ordinary case, which is that they did.
        """
        with self._lock:
            return self._delete_locked(target, by=by, source=source, why=why)

    def _delete_locked(self, target: Path, *, by: str = "you",
                       source: str = "", why: str = "") -> TrashEntry:
        root = self.project_root.resolve()
        relative = target.resolve().relative_to(root).as_posix()
        members = self._members(target)

        files: list[TrashedFile] = []
        for member in members:
            try:
                size = member.stat().st_size
            except OSError:
                continue
            member_relative = member.resolve().relative_to(root).as_posix()
            # Resolved while the file is still there and its record live,
            # so the key is the file's own and not whatever a later file
            # under this name is given.
            key = self.history.key_of(member_relative)
            files.append(TrashedFile(member_relative, size, key))
            # A deletion is a version in its own right, so a text file's own
            # history ends with the state it was in when it went.
            if size <= MAX_TEXT_VERSION_BYTES:
                try:
                    self.history.record_of(
                        key, member_relative,
                        member.read_text(encoding="utf-8"),
                        by=by, why="deleted", op="delete", **self._who(),
                    )
                except (OSError, UnicodeDecodeError):
                    pass   # an image has no text history, only its bytes

        dirs: list[str] = []
        if target.is_dir():
            dirs = [
                path.resolve().relative_to(root).as_posix()
                for path in sorted(target.rglob("*"))
                if path.is_dir() and not self._skipped(path, root)
            ]

        entry = TrashEntry(
            # The timestamp alone is not unique: deleting two files in one
            # keystroke put them in the same millisecond, and purging one
            # then took the other with it.
            id=f"t{int(time.time() * 1000):x}{secrets.token_hex(3)}",
            at=time.time() * 1000,
            by=by,
            path=relative,
            kind="dir" if target.is_dir() else "file",
            files=files,
            dirs=dirs,
            source=source,
            why=why,
        )

        # Move rather than copy: same filesystem, so this is instant however
        # large the folder is, and it preserves everything about the files.
        holding = self._holding(entry)
        holding.mkdir(parents=True, exist_ok=True)
        # Written down *before* it moves.  The other way round -- move,
        # then record -- meant a crash in between left the payload sitting
        # under an id nothing listed: not restorable, because nothing knew
        # it was there, and never reclaimed either, because emptying the
        # trash walks the ledger.  This way round the worst a crash leaves
        # is an entry whose restore says the payload is gone, which is
        # visible, and which emptying the trash can clear.
        self._append(entry.as_dict())
        try:
            target.rename(holding / target.name)
        except OSError:
            shutil.move(str(target), str(holding / target.name))
        return entry

    def restore(self, entry_id: str) -> dict:
        """Put a deleted file or folder back where it came from."""
        with self._lock:
            return self._restore_locked(entry_id)

    def _restore_locked(self, entry_id: str) -> dict:
        entry = self.find(entry_id)
        if entry is None:
            raise FileNotFoundError("no such trash entry")
        payload = self.payload_of(entry)
        if not payload.exists():
            raise FileNotFoundError("what was deleted is no longer in the trash")

        target = self._restore_target(entry.path)
        # Each file's key, resolved before anything moves: an entry written
        # before keys travelled with it resolves by path, and while the
        # file is still absent that answers the trashed record's id rather
        # than a fresh one minted for a file that has just reappeared.
        keys = [file.file_id or self.history.key_of(file.path) for file in entry.files]
        renamed = ""
        if target.exists():
            # Something is there now.  Put the old one beside it rather than
            # over it, and say which name it came back under.
            target = self._free_name(target, payload.is_dir())
            renamed = target.relative_to(self.project_root).as_posix()
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            payload.rename(target)
        except OSError:
            shutil.move(str(payload), str(target))

        restored = [
            (target / Path(file.path).relative_to(entry.path)).relative_to(
                self.project_root).as_posix()
            if entry.kind == "dir"
            else target.relative_to(self.project_root).as_posix()
            for file in entry.files
        ]
        # The past comes back with it, even under another name.  The log
        # is the file's own, keyed by its id, so a file that comes back
        # beside whatever took its name keeps its whole past and the other
        # file keeps its own: history used to be keyed by path, and one
        # log held both, cut at the deletion on the way back.
        if renamed:
            for index, (file, key, now_called) in enumerate(zip(entry.files, keys, restored)):
                if file.path == now_called:
                    continue
                if self.history.key_for is None:
                    # A history nobody has bound to a store is still keyed
                    # by path slug, so the log at the old name holds this
                    # file's past and the past of whatever took the name,
                    # and it is cut at the deletion as it always was; the
                    # restore below then records under the new name's key.
                    self.history.split_at_delete(file.path, now_called)
                    keys[index] = self.history.key_of(now_called)
                else:
                    self.history.rename_key(key, file.path, now_called)

        for relative, key in zip(restored, keys):
            back = self.project_root / relative
            try:
                if back.stat().st_size <= MAX_TEXT_VERSION_BYTES:
                    self.history.record_of(
                        key, relative, back.read_text(encoding="utf-8"),
                        by="you", why="restored from the trash", op="restore",
                        **self._who(),
                    )
            except (OSError, UnicodeDecodeError):
                pass

        try:
            (self.root / entry.id).rmdir()
        except OSError:
            pass
        self._append({"id": entry.id, "removed": True, "at": time.time() * 1000})
        # `was` pairs with `restored`: what each file was called before it
        # was deleted, and what it is called now.  The shared document needs
        # both, because it knows the file by the old name.
        return {
            "restored": restored,
            "was": [file.path for file in entry.files],
            "ids": keys,
            "renamed": renamed,
            "path": entry.path,
        }

    @staticmethod
    def _skipped(path: Path, root: Path) -> bool:
        """Whether this is somewhere a trash entry does not list.

        Against the project-relative parts, never the absolute ones.
        """
        try:
            inside = path.resolve().relative_to(root)
        except (OSError, ValueError):
            return True
        return any(part in SKIP_DIRS for part in inside.parts)

    def _destroy(self, entry: TrashEntry) -> str:
        """Take one entry's payload off the disk. Empty when it went.

        Deliberately not `ignore_errors`: the ledger is about to record that
        this happened, and a purge that quietly did nothing is how "delete for
        good" becomes a lie.  A payload that is already gone is not a failure.

        It returned nothing, so the caller wrote the tombstone whatever
        happened: a read-only directory or a file another program had open
        left the payload on disk and the entry off the screen, and "delete
        for good" became a lie in exactly the way the docstring above says
        it must not. The reason is handed back so a person can be told it.
        """
        holding = self._holding(entry)
        try:
            shutil.rmtree(holding)
        except FileNotFoundError:
            return ""
        except OSError as failure:
            logger.warning("could not destroy %s: %s", holding.name, failure)
            return str(failure)
        return ""

    def purge(self, entry_id: str) -> bool:
        """Delete one entry for good, and the history of what it held.

        False when the payload would not go, and nothing is recorded then:
        an entry whose files are still on disk has to stay on the screen,
        because it is the only way back to them.
        """
        with self._lock:
            entry = self.find(entry_id)
            if entry is None:
                return False
            if self._destroy(entry):
                return False
            self._forget(entry)
            self._append({"id": entry.id, "removed": True, "at": time.time() * 1000})
            return True

    def empty(self) -> tuple[int, list[str]]:
        """Everything, and the ids of anything that would not go.

        Two things were wrong here and they are the same shape as `purge`'s.
        A payload that could not be removed was forgotten anyway, so the
        files stayed on the disk with nothing on any screen pointing at
        them. And the ledger was rewritten as empty, which erases a delete
        that landed while the `rmtree`s were running: `purge` had already
        learned that and left a note saying so, and this had not.

        So the tombstones are appended per entry, and the compaction reads
        the ledger again and drops only what this call actually destroyed.
        """
        with self._lock:
            entries = self._entries_locked()
            kept: list[str] = []
            gone: list[str] = []
            for entry in entries:
                if self._destroy(entry):
                    kept.append(entry.id)
                    continue
                self._forget(entry)
                gone.append(entry.id)
                self._append({"id": entry.id, "removed": True, "at": time.time() * 1000})
            if gone:
                destroyed = set(gone)
                self._rewrite([
                    entry for entry in self._entries_locked() if entry.id not in destroyed
                ])
            return len(gone), kept

    # -- helpers -----------------------------------------------------------
    def _forget(self, entry: TrashEntry) -> None:
        """Drop the version history of what this entry held.

        Only where nothing lives at that path now.  History is keyed by
        path, so deleting `chapters/03.tex`, writing a new file under the
        same name for a week and then emptying the trash used to unlink the
        new file's entire history along with the old one's.
        """
        for file in entry.files:
            if not (self.project_root / file.path).exists():
                self.history.forget(file.path)

    def _members(self, target: Path) -> list[Path]:
        if target.is_file() and not target.is_symlink():
            return [target]
        found: list[Path] = []
        root = self.project_root.resolve()
        for path in sorted(target.rglob("*")):
            if self._skipped(path, root):
                continue
            # A symlink is followed by is_file(), and resolve() below would
            # then record its *target's* path -- a file that still exists,
            # whose history a purge would forget and whose relative path a
            # restore could not reconstruct.  The link travels with the
            # folder either way; it is simply not listed as a member.
            if path.is_file() and not path.is_symlink():
                found.append(path)
        return found

    @staticmethod
    def _free_name(target: Path, directory: bool = False) -> Path:
        return unique_name(target, "restored", directory=directory)
