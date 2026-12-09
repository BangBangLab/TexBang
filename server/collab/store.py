"""The project as a set of CRDT documents, and the files on disk as their shadow.

NextTex used to answer "two people are editing this file" by refusing the
second one.  A save carried a hash of what the browser last agreed the file
said, and a save whose hash had moved on was rejected and offered back as a
banner.  That is the right answer when the two writers are the same person in
two tabs and one of them is stale.  It is the wrong answer when they are two
people, both right, both typing now.

So the file is a CRDT, and what is on disk is a projection of it.  Every
project is backed this way, shared or not: one code path rather than two, and
the day two tabs stopped being able to destroy each other was worth having on
its own.

## The shape

**One document per text file**, plus a manifest listing them.  Not one
document for the whole project, which is the obvious choice and the wrong
one: a two-megabyte thesis with a year of tombstones behind it would be a
multi-megabyte download every time the project opened, and the browser needs
the files it has open, not all forty.  It also means a remote cursor decodes
against the document it was made in, which is what `y-codemirror.next`
requires and would otherwise have to be worked around.

**Keyed by file id, never by path.**  Rename `intro.tex` to `ch1.tex` on one
peer while somebody is typing into it on another, and the text has to land in
the same document regardless.  Paths are a *property* of a file here, not its
name.  For a path the manifest has never seen, that id is
`history.slug_for(path)` when nothing already holds it, and the version log
is keyed by the file id as well since the backlog run, so a file's past
follows its id through every rename, deletion and restore.  A history from
before that is keyed by the slug of each file's path and is migrated once,
onto the ids, when the session binds it to this store.

**Text or binary is decided once, when the file is first seen.**  The
tempting rule is to demote anything over a couple of megabytes to a blob, and
it is a trap: one peer pasting a huge table would flip the kind and delete
the shared text while another peer's keystrokes were still landing in it.

## The two directions, and the loop between them

`ingest` takes what is now on disk and folds it into the document.  `project`
takes what the document says and writes it to disk.  Run carelessly, those
two make a loop: a write triggers the watcher, the watcher ingests, the
ingest triggers a projection, the projection writes.

Three things stop it, and all three are needed.

1. **A projection is idempotent by construction.**  `ingest` diffs, so
   ingesting text a file already holds produces no operations at all.
2. **`_projecting` marks the file while its own write is in flight**, because
   the watcher's 120 ms granularity is wider than the gap between writing a
   file and hearing about it.
3. **`last_projected` remembers the exact string this peer last wrote**, and
   an ingest of precisely that string is dropped as an echo.  This is the one
   that catches the case the other two miss: a write that lands, is noticed,
   and comes back after the flag has already been cleared.

## Attribution

An edit that arrives through `ingest` has no author -- it is a diff against a
file, and the file does not say who wrote it.  So the agent does *not* write
to disk and let the watcher find it; it writes into the document directly,
with its own origin, and keeps the attribution the transcript's undo chip
depends on.  `ingest` is for genuinely external writers -- `git pull`, an
editor in another terminal -- and records those as such.
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import hashlib
import json
import logging
import re
import secrets
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from pycrdt import Doc, Map, Text

from nexttex.atomic import read_text, write_atomically
from nexttex.history import slug_for
from nexttex.project import (
    IGNORED_DIRS, IGNORED_FILES, TEXT_SUFFIXES, VENV_MARKER, PathRefused, Project,
)

from . import paragraphs, persist


def _kept_both(path: str, taken: set[str]) -> str:
    """`chapters/03 (2).tex`, `(3)` and so on, the upload chooser's names
    for a file kept beside another, free among the manifest's paths."""
    head, _, name = path.rpartition("/")
    stem, dot, suffix = name.rpartition(".")
    if not dot or not stem:
        stem, suffix, dot = name, "", ""
    number = 2
    while True:
        candidate = f"{stem} ({number}){dot}{suffix}"
        full = f"{head}/{candidate}" if head else candidate
        if full not in taken:
            return full
        number += 1

log = logging.getLogger("nexttex.collab")

# How long a change sits in the document before it is written out.  The
# editor's own debounce was 250 ms and went over HTTP; this one is local and
# only has to coalesce a burst of keystrokes into one write, so it can be
# shorter without costing anything.
PROJECT_DEBOUNCE = 0.12
#: The longest a file that could not be written waits for its next try.
#: Each failure in a row doubles the wait from `PROJECT_DEBOUNCE`, so a
#: chapter OneDrive holds for a moment is written a moment later, and one
#: a program keeps open costs a try every few seconds rather than eight a
#: second, each a failed rename, for as long as it stays open.
RETRY_MOST = 5.0

# A text file bigger than this is carried as a blob rather than as a shared
# document.  A CRDT costs per character, and a generated `.bbl` or a pasted
# data table is not something two people co-edit a line of.  Applied when a
# file is first seen and never again -- see the note above about mode
# switches.
MAX_TEXT_BYTES = 2 * 1024 * 1024
#: How many bytes of files sent by peers may wait in memory for a flush.
#: The request-body bound the routes already use; a project with a
#: gigabyte of figures does not arrive in one breath.
ARRIVED_LIMIT = 512 * 1024 * 1024

# What a file id may look like.  Hex, because that is what this writes, and
# because anything that is not is a path waiting to happen -- these become
# file names under `.nexttex/collab/docs`, and the map they are keys of is
# written by other people.
_WELL_FORMED_ID = re.compile(r"[0-9a-f]{8,64}")

# Origins.  Every transaction carries one so the projection can tell an edit
# that came *from* disk from one that has to go *to* it.
FROM_DISK = "disk"
FROM_AGENT = "agent"

#: Where the store remembers what it last wrote to each file, by id: the
#: sha256 of the text.  What lets an opening store tell a file somebody
#: edited while the server was down from one the server had not finished
#: writing when it went down.  See `_fold_outside_edit`.
#: More deletions than this to follow in one flush are followed from a
#: task, a file a turn of the loop, rather than inside the flush: the
#: laptop's 104 files at 11:11 on 13 November 2026 held its loop for about
#: 43 s, every link with it.
FOLLOW_INLINE = 8

PROJECTED = "projected.json"
#: The sha256 of the bytes this install last wrote or sent for each
#: binary, by id, beside `PROJECTED` and never on the wire: what tells a
#: binary still on disk under a deleted record from a new file of the
#: same name, as `PROJECTED` does for text.
BLOBS = "blobs.json"
#: The not-shared rules this install last applied to the manifest: a list
#: changing is what drops the records it newly covers, once, and not every
#: time a member on an older NextTex adopts such a path again.
NOT_SHARED_APPLIED = "not-shared-applied.json"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _files_under(node: dict) -> list[str]:
    """Every file path under a tree node."""
    out: list[str] = []
    for child in node.get("children") or []:
        if child.get("type") == "dir":
            out.extend(_files_under(child))
        else:
            out.append(child["path"])
    return out


def minimal_edit(before: str, after: str) -> tuple[int, int, str]:
    """(start, end, replacement) -- the smallest single splice turning one
    string into the other.

    Trimming the common prefix and suffix rather than replacing the whole
    text is what keeps a `git pull` from destroying a collaborator's
    concurrent typing everywhere in the file except the part that actually
    changed.
    """
    if before == after:
        return (0, 0, "")
    start = 0
    limit = min(len(before), len(after))
    while start < limit and before[start] == after[start]:
        start += 1
    end_before, end_after = len(before), len(after)
    while (
        end_before > start
        and end_after > start
        and before[end_before - 1] == after[end_after - 1]
    ):
        end_before -= 1
        end_after -= 1
    return (start, end_before, after[start:end_after])


# How much text `difflib` is allowed to look at, character by character.
# `SequenceMatcher` is quadratic in the worst case, and on the whole of a
# fifty-kilobyte chapter that is not a figure of speech: appending one line
# to a chapter of the bench's synthetic thesis took **thirty-four seconds**
# before the trimming below existed. Past this, the comparison is done by
# line, which is both far cheaper and a better fit for LaTeX.
CHARWISE_LIMIT = 4096

# And past *this*, not at all: a replacement of a whole large file gets one
# splice. It is the honest answer anyway -- there is no useful correspondence
# between two versions of a file that differ everywhere.
LINEWISE_LIMIT = 400_000


def _spans_from(matcher, before_at, after_text, offsets_before, offsets_after):
    """Opcodes as (start, end, replacement), in the original coordinates."""
    spans = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        spans.append((
            before_at + offsets_before[i1],
            before_at + offsets_before[i2],
            after_text[offsets_after[j1]:offsets_after[j2]],
        ))
    # Applied back to front, so an earlier splice's indices are still valid
    # after a later one has been made.
    spans.reverse()
    return spans


def edits_for(before: str, after: str) -> list[tuple[int, int, str]]:
    """A short list of splices turning `before` into `after`.

    One splice is right for a keystroke and wrong for a `git pull` that
    changed three paragraphs of a long chapter: the single splice covering
    them would span everything in between, so a collaborator editing a fourth
    paragraph inside that span would lose it.

    The work is done on the *middle* only.  Trimming the common prefix and
    suffix is linear and, for the overwhelmingly common shapes -- a
    keystroke, an appended paragraph, a rewritten sentence -- leaves almost
    nothing behind to compare.  That matters more than it sounds: this runs
    on every write NextTex did not make, and `difflib` over the whole of a
    large chapter is quadratic.
    """
    if before == after:
        return []
    if not before or not after:
        return [(0, len(before), after)]

    start, end_before, replacement = minimal_edit(before, after)
    middle_before = before[start:end_before]
    if len(middle_before) + len(replacement) > LINEWISE_LIMIT:
        return [(start, end_before, replacement)]

    if len(middle_before) + len(replacement) <= CHARWISE_LIMIT:
        matcher = difflib.SequenceMatcher(
            None, middle_before, replacement, autojunk=False,
        )
        return _spans_from(
            matcher, start, replacement,
            list(range(len(middle_before) + 1)),
            list(range(len(replacement) + 1)),
        ) or [(start, end_before, replacement)]

    # By line. A few thousand lines is a comparison `difflib` is good at,
    # and a change to a chapter is a change to some of its lines.
    before_lines = middle_before.splitlines(keepends=True)
    after_lines = replacement.splitlines(keepends=True)
    before_offsets = [0]
    for line in before_lines:
        before_offsets.append(before_offsets[-1] + len(line))
    after_offsets = [0]
    for line in after_lines:
        after_offsets.append(after_offsets[-1] + len(line))

    matcher = difflib.SequenceMatcher(None, before_lines, after_lines, autojunk=False)
    return _spans_from(
        matcher, start, replacement, before_offsets, after_offsets,
    ) or [(start, end_before, replacement)]


def _text_unit() -> str:
    """The unit pycrdt indexes a `Text` by: "bytes", "utf16" or "points".

    Asked of the library once rather than assumed, because the answer is
    not in its signature and it is the whole difference between a diff
    landing where it was made and landing early by the number of accented
    letters before it.  pycrdt 0.14 says bytes (yrs's default offset
    kind); "aé" is three bytes, two UTF-16 units and two code points, and
    "𝛼" tells UTF-16 from code points if the answer is ever two.
    """
    doc = Doc()
    probe = doc.get("probe", type=Text)
    probe += "aé"
    if len(probe) == 3:
        return "bytes"
    probe += "𝛼"
    return "utf16" if len(probe) == 4 else "points"


TEXT_UNIT = _text_unit()


def _offsets(before: str, spans: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """The spans with their code-point offsets converted to the Text's unit.

    Computed against `before`, the text the spans were made on, which is
    right because the spans are applied back to front and each one's
    indices are in the original's coordinates.  ASCII needs no conversion,
    and a chapter is ASCII far more often than not, so that costs nothing.
    """
    if TEXT_UNIT == "points" or before.isascii():
        return spans
    if TEXT_UNIT == "bytes":
        measure = lambda i: len(before[:i].encode("utf-8"))  # noqa: E731
    else:
        measure = lambda i: len(before[:i].encode("utf-16-le")) // 2  # noqa: E731
    return [(measure(start), measure(end), replacement) for start, end, replacement in spans]


def splice(text: Text, before: str, spans: list[tuple[int, int, str]]) -> None:
    """Apply `edits_for`'s spans to a shared Text whose content is `before`.

    The one place a computed offset reaches a Text.  Inside the caller's
    transaction, so an ingest stays one update.
    """
    for start, end, replacement in _offsets(before, spans):
        if end > start:
            del text[start:end]
        if replacement:
            text.insert(start, replacement)


def _root(doc: Doc, name: str, kind):
    """A document's root container, created if this document has none.

    `doc[name]` is not enough.  A root that arrived in an update -- which is
    every root in a document read back from disk -- comes out of `doc[name]`
    as None rather than as the container it is, and nothing raises.  The
    typed accessor answers properly, and assigning is still what creates one.
    """
    if name in doc:
        return doc.get(name, type=kind)
    doc[name] = made = kind()
    return made


class CollabStore:
    """Every shared document belonging to one project.

    Owned by a `ProjectSession`, and reaches back into it for the four things
    a write has always done here: suppress the watcher, record a version,
    tell the compiler, and schedule a build.  Going through those rather than
    around them is what makes a collaborator's typing move the PDF.
    """

    def __init__(self, project: Project, session=None) -> None:
        self.project = project
        self.session = session
        self.root = project.state_dir / "collab" / "docs"

        self.manifest = Doc()

        self.texts: dict[str, Doc] = {}
        self._body: dict[str, Text] = {}
        #: Each subscription with the document it is on, because ending
        #: one is `doc.unobserve(subscription)` and not `subscription
        #: .drop()`: pycrdt's `Doc` keeps every subscription in a list of
        #: its own, so a dropped one stays alive in there until the
        #: document dies, and the document sits in a reference cycle
        #: (its observe callback holds it) that only the cyclic collector
        #: breaks, on whichever thread that runs on.  pycrdt objects are
        #: unsendable and say so at a drop on the wrong thread; the full
        #: suite carried that warning for months.  `unobserve` frees the
        #: subscription here, on this thread, at `close`.
        self._subscriptions: list[tuple[Doc, Any]] = []
        # path -> file_id, built on demand and thrown away whenever the
        # manifest moves.  See `file_id_for`.
        self._by_path: dict[str, str] | None = None
        #: path -> every live id naming it, rebuilt with `_by_path`.
        self._holders: dict[str, list[str]] = {}
        #: Documents a peer has answered our opening sync step for. After
        #: that answer the document holds whatever the peer holds, so an
        #: empty one is empty there too; see `_wait_for_the_project`.
        self.answered: set[str] = set()
        #: Event-loop time a peer's frame other than a ping was last
        #: handled here, 0 before any. `_wait_for_the_project` waits for as
        #: long as this keeps moving.
        self.heard: float = 0.0
        #: Frame kind -> [count, seconds handling them, longest], for the
        #: diagnostics line a join writes when its wait ends.
        self.frames_in: dict[int, list] = {}

        # The three guards against a write loop.  See the module docstring.
        self._projecting: set[str] = set()
        #: True while a peer's update is being applied, so the watcher can
        #: tell a change made here from one made on somebody else's machine.
        #: A flag rather than the transaction's origin, because pycrdt's
        #: event does not carry one.
        self.applying_remote = False
        #: Files whose pending changes include at least one made here.  Only
        #: those get a version written when they are projected; see `_write`.
        self._authored: set[str] = set()
        #: What each file was called here, last time this machine looked.
        #: The manifest is the authority on a file's name, and following it
        #: means noticing when it has moved out from under what is on disk.
        self._named: dict[str, str] = {}
        #: Paths whose deletion by somebody else `settle_paths` is following
        #: right now, which `adopt` must not give fresh records. Moving a
        #: file into the trash records its last version, the history asks
        #: `key_for` for the key, and a file on disk with only a trashed
        #: record reads there as one never adopted: the walk then minted a
        #: record for every file of the batch still waiting to be followed,
        #: and those were skipped as live and fetched back by the machine
        #: that deleted them (the thesis, 13 November 2026).
        self._following: set[str] = set()
        #: Deletions handed to `_follow_later` and not yet followed, by
        #: file id, with the path each is followed from. Their paths stay
        #: in `_following` until the task has done with them.
        self._deferred: dict[str, str] = {}
        #: Set when the manifest changes, cleared by the next flush.
        self._paths_moved = False
        #: Links out of the project as the last walk found them, and the
        #: walk's modification times, for `adopt`.
        self._outside: set[str] = set()
        self._unshared: set[str] = set()
        self._mtimes: dict[str, float] = {}
        #: `_not_utf8`'s answers, by path, size and modification time.
        self._utf8_seen: dict[tuple, bool] = {}
        #: Logs read off the loop by `read_ahead`, by file id, for `body`
        #: to build from rather than read again; None for a file with no
        #: log. Taken once, by the first open.
        self._read_ahead: dict[str, bytes | None] = {}
        #: Bytes a peer sent for a binary record that is not on this disk,
        #: by file id, written by the next flush and never on receipt, so
        #: a binary lands the way a text document does, through the one
        #: path that applies the fence, tells the session and can be told
        #: to hold.  Bounded in total by ARRIVED_LIMIT.
        self.arrived: dict[str, bytes] = {}
        #: Files this machine saw missing and has not yet called deleted,
        #: each with the watcher tick's stamp when the watcher saw it and
        #: "" when the adopt walk did.  The flag goes on the record at the
        #: next flush, and only if the file is still absent then: see
        #: `_settle_gone`, which is also where a stamped one is recorded
        #: as a version.
        self._gone_pending: dict[str, str] = {}
        #: Deletions this machine's own watcher decided on, by the path
        #: they were at, as opposed to ones the writer made through the
        #: trash.  Only these may be revived by a file reappearing at that
        #: path: a deliberate deletion followed by a new file of the same
        #: name is a different file, and reviving it there would hand the
        #: new file the old one's history and id.
        #:
        #: Keyed by path so that `_came_back` is a dictionary lookup.  It
        #: was a set of ids and a scan of `self.files`, which is the
        #: quadratic shape `file_id_for` exists to avoid: every record's
        #: path is a call across the FFI boundary into Rust, and this runs
        #: on every ingest of a path no live record holds, which includes
        #: every file being created.  On CI that was enough to split a
        #: batch of three writes into two events and turn a coalescing
        #: test red.
        #:
        #: In memory only, so a restart forgets; the cost of forgetting is
        #: a second record rather than a lost file, because `settle_paths`
        #: will not empty a path a live record holds.
        self._gone_outside: dict[str, str] = {}
        #: What a version recorded for an edit made outside NextTex says,
        #: and the `source` it carries.  The defaults are the fold's, for a
        #: file that changed while nothing was watching; the watcher sets
        #: both for the length of one tick through `live_outside_edits`,
        #: so that a change it saw is labelled as such and every file one
        #: `git pull` touched shares a stamp the timeline can fold on.
        self.outside_why = "changed while NextTex was not running"
        self.outside_source = ""
        #: Whether a document with no log yet may be built from the file on
        #: disk, and a document with one may fold in a file that changed
        #: while nothing was watching.  Off for a store that is being
        #: joined into a folder that already has files: those documents
        #: exist elsewhere and are on their way, and a document built here
        #: from the same text would merge into every line twice.
        self.seed_from_disk = True
        #: While a join is held for an answer, nothing reaches the disk:
        #: not the documents as they arrive, not a deletion, not a rename.
        #: The logs are still appended, and are what a discard removes.
        #: A document opened before a late update landed was otherwise
        #: written by the store's own timer, over a file the writer had
        #: not yet agreed to replace.
        self.holding = False
        #: Documents held back from the disk one at a time, file id to the
        #: timer that lets each go: a peer's paragraph merge is on its way,
        #: and the raw merge it will replace is not a text to write out.
        self.held: dict[str, asyncio.TimerHandle | None] = {}
        #: Set when `_settle_gone` has held a batch back once to look at
        #: the root again before calling any of it deleted.
        self._gone_deferred = False
        #: True once the project's folder has been found missing.  Nothing
        #: is written, flagged or persisted after that: the folder is gone
        #: from *this* disk, which says nothing about anybody else's.
        self.root_lost = False
        self.last_projected: dict[str, str] = {}
        # Each document's encoded size when last measured, so deciding
        # whether its log needs compacting does not encode it every flush.
        self._encoded: dict[str, int] = {}

        self._dirty: set[str] = set()
        # Files a peer proposed that this install will not write: a path that
        # leaves the project, or one of the control files.  Held so the
        # refusal is decided once rather than on every flush, and so it is
        # never retried -- a record naming `.git/hooks/pre-commit` will name
        # the same thing in 120 ms.
        #: File id to the path its last write was refused for. Keyed by path
        #: rather than held for ever, so a record pointed somewhere ordinary
        #: after a refusal is written like any other.
        self._refused: dict[str, str] = {}
        #: File id to the path a collaborator's deletion of it could not be
        #: followed at: the path refused, or the move into the trash failed.
        #: Not followed again on every flush. With more than
        #: `FOLLOW_INLINE` of them, each flush handed them to
        #: `_follow_later`, which failed them and asked for another flush,
        #: which handed them over again: a flush and a pass over every
        #: record seven times a second for as long as the server ran, which
        #: is what two idle servers holding a core in November 2026 look
        #: like. Keyed by path, so a record that moves or comes back is
        #: followed like any other.
        self._unfollowed: dict[str, str] = {}
        # Documents whose log has grown since it was last considered for
        # compaction.  Not compacted where it is noticed: that needs to read
        # the document, and it is noticed from inside a transaction.
        self._grown: set[str] = set()
        self._timer: asyncio.TimerHandle | None = None
        self._failures = 0
        self._closed = False
        # Told whenever a document moves, with the update that moved it.
        # A list rather than one slot: the browsers watching this project and
        # the peers syncing with it both need to hear, and neither should
        # have to know the other exists.
        self.listeners: list[Callable[[str, bytes], None]] = []
        # The thread that built the CRDT objects, and its loop.  pycrdt
        # objects belong to that thread (see `docs/architecture.md`), and
        # `key_for` is the one entry point the history reaches from a
        # worker thread, so it hops back here rather than touching the
        # manifest where it stands.
        self._thread = threading.get_ident()
        try:
            self._loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

        self._load_manifest()
        self._name_what_opened()
        #: The sha256 of what this install last wrote to each file, by id,
        #: kept on disk across restarts.  Nothing else can say whether a
        #: file that disagrees with its document was edited outside or was
        #: simply not written yet when the server last stopped.
        self._projected: dict[str, str] = self._load_projected()
        self._projected_dirty = False
        #: The same for binaries, from `BLOBS`.
        self._blob_shas: dict[str, str] = self._load_digests(BLOBS)
        self._blob_shas_dirty = False

    def _load_projected(self) -> dict[str, str]:
        return self._load_digests(PROJECTED)

    def _load_digests(self, name: str) -> dict[str, str]:
        try:
            data = json.loads((self.root / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            str(k): str(v) for k, v in data.items()
            if isinstance(k, str) and isinstance(v, str)
        }

    def _note_projected(self, file_id: str, text: str) -> None:
        digest = _sha(text)
        if self._projected.get(file_id) != digest:
            self._projected[file_id] = digest
            self._projected_dirty = True

    def note_blob(self, file_id: str, digest: str) -> None:
        """The sha256 of a binary's bytes as this install last wrote or
        sent them, for `_stale_copy`."""
        if digest and self._blob_shas.get(file_id) != digest:
            self._blob_shas[file_id] = digest
            self._blob_shas_dirty = True

    def _save_blob_shas(self) -> None:
        if not self._blob_shas_dirty or self.root_lost:
            return
        self._blob_shas_dirty = False
        kept = {k: v for k, v in self._blob_shas.items() if k in self.files}
        try:
            write_atomically(self.root / BLOBS, json.dumps(kept, sort_keys=True))
        except OSError:
            self._blob_shas_dirty = True

    def _save_projected(self) -> None:
        """Write the projection record, once per flush rather than per file."""
        if not self._projected_dirty or self.root_lost:
            return
        self._projected_dirty = False
        # Only ids the manifest still names: a trashed record keeps its
        # entry, since a restore brings the same id back, and one that was
        # never there is a leftover from nothing.
        kept = {k: v for k, v in self._projected.items() if k in self.files}
        try:
            write_atomically(
                self.root / PROJECTED, json.dumps(kept, sort_keys=True),
            )
        except OSError:
            self._projected_dirty = True

    @property
    def shared(self) -> bool:
        """Whether other installs hold this project too.

        Read from the file the peer network keeps rather than from the
        network object, because this is needed while a project is being
        opened -- before there is one -- and because it has to be true for a
        shared project whose peers are all offline.
        """
        return (self.project.state_dir / "collab" / "share.json").is_file()

    # --- identity ---------------------------------------------------------

    def file_id_for(self, relative: str) -> str | None:
        """The id a path is filed under, or None if it is not in the manifest.

        Backed by an index rather than a scan.  It reads like a lookup either
        way, which is what made the scan easy to leave in: `self.files` is a
        CRDT map, so `record.get("path")` is a call across the FFI boundary
        into Rust, and this is asked once per file while a project is being
        adopted -- quadratic, in the units that hurt.  On a thesis with two
        thousand files that alone was thirty milliseconds of every open, and
        it sat on the ingest path too, where it is reached for every write
        the watcher notices.

        The index is dropped whenever the manifest changes at all, from any
        cause, so a rename arriving from a collaborator invalidates it as
        surely as one made here.  Rebuilding is the scan that used to happen
        every time, now amortised over every lookup until the next change.

        Never call this from inside an observer: rebuilding reads the
        document, and an observer runs inside the transaction that fired it.
        """
        self._index_paths()
        return self._by_path.get(relative)

    def _index_paths(self) -> None:
        """Build `_by_path`, and with it every live id each path has.

        One scan for both, and both thrown away together, since every
        place that drops the index drops `_by_path`, which is the flag.
        """
        if self._by_path is not None:
            return
        paths: dict[str, str] = {}
        holders: dict[str, list[str]] = {}
        for file_id, record in self.files.items():
            if not record.get("trashed"):
                path = record.get("path")
                # First wins, which is what the scan this replaces did.
                paths.setdefault(path, file_id)
                holders.setdefault(path, []).append(file_id)
        self._holders = holders
        self._by_path = paths

    def path_for(self, file_id: str) -> str | None:
        record = self.files.get(file_id)
        return record.get("path") if record else None

    def _new_id(self, relative: str, adopting: bool = False) -> str:
        """The id a file gets the first time it is seen.

        Adopting a path nothing holds uses its slug, which is what an
        unbound history keys a log by, so the two agree on every file that
        was never renamed onto a trashed name; a history from before the
        rekey is migrated onto the ids once, when the session binds it.

        `adopt` asks for the slug only while the project is not shared;
        on a shared one every new path gets random bytes.  Everything else
        gets random bytes too, and the distinction matters.  The
        first version of this used the slug whenever *this* peer had not seen
        the path -- which is exactly the situation two collaborators are in
        when they both create `chapters/03.tex`.  They derived the same id
        from the same path, the two documents merged, and each of them ended
        up holding both chapters interleaved with nothing to say so.
        """
        if adopting:
            slug = slug_for(relative)
            if slug not in self.files:
                return slug
        return secrets.token_hex(8)

    # --- loading ----------------------------------------------------------

    def _load_manifest(self) -> None:
        """Read the manifest back, then take typed handles to its roots.

        The order matters, and so does `Doc.get(..., type=...)`.  A root type
        that arrived through `apply_update` rather than through assignment
        cannot be reached with `doc["files"]` -- that returns **None**,
        silently, with no error anywhere -- so a document loaded from disk
        looks empty to any code that indexes it.  Ask for the type and the
        same document answers correctly.
        """
        persist.load(self.root / "manifest.y", self.manifest)
        self.files = _root(self.manifest, "files", Map)
        self.meta = _root(self.manifest, "meta", Map)
        #: Comment threads, one map per thread; see `server/collab/comments.py`.
        self.comments = _root(self.manifest, "comments", Map)
        self._subscriptions.append(
            (self.manifest, self.manifest.observe(self._manifest_changed))
        )
        self._subscriptions.append(
            (self.comments, self.comments.observe_deep(self._comments_changed))
        )

    def _name_what_opened(self) -> None:
        """Take the paths the manifest holds as it opens as `_named`.

        `settle_paths` follows a rename by comparing a record's path with
        the path it last settled, and that was filled lazily, the first
        time a flush saw each record after a change. So the first change
        to every record after a store opened was taken as the baseline
        rather than followed: in a throwaway share on 13 November 2026 the
        Windows laptop, just joined, was told a chapter folder had been
        renamed, moved its records and left its files, adopted the old
        files again under fresh records, and the old folder came back on
        both machines. The manifest on disk is what this install last
        agreed, so its paths are where the files are.

        No fence here: `_rename_locally` and `_trash_locally` resolve both
        ends through `resolve_for_write` before they touch anything, and
        resolving every path of a large project at open is what held the
        laptop's loop in OneDrive. A trashed record is left out here;
        `adopt` names one whose file is still on disk when that file is
        the copy this install last wrote, through `_stale_copy`.
        """
        for file_id, record in self.files.items():
            path = str(record.get("path") or "")
            if path and not record.get("trashed"):
                self._named[file_id] = path

    def _manifest_changed(self, event) -> None:
        # Dropped rather than repaired: this runs inside the transaction that
        # fired it, where reading the document is not allowed.
        self._by_path = None
        # A file may have been renamed or deleted somewhere else.  Noted
        # here and acted on by the next flush, which is outside this
        # transaction: following it means touching the disk and the history,
        # and neither is allowed from in here.
        self._paths_moved = True
        self._persist("manifest", event.update)
        self._moved("manifest", event.update)
        self._schedule()

    def _comments_changed(self, events) -> None:
        """A thread was made, answered, resolved or deleted, here or by a
        peer. Inside the transaction, so the session is only told; it
        publishes `comments_changed` and every browser asks again."""
        noted = getattr(self.session, "note_comments", None)
        if noted is not None:
            noted()

    def _moved(self, doc_id: str, update: bytes) -> None:
        """Tell everyone watching. Runs inside the transaction that made the
        change, so a listener must only enqueue -- never read the document,
        and never block."""
        for listener in list(self.listeners):
            try:
                listener(doc_id, update)
            except Exception:
                # One deaf listener must not stop the others hearing.
                pass

    def unopened_logs(self, file_ids) -> dict[str, Path]:
        """Where the logs of those of `file_ids` not yet open are, on the
        loop, for `read_ahead` to read in a thread."""
        found = {}
        for file_id in file_ids:
            if file_id in self._body or file_id in self._read_ahead:
                continue
            try:
                found[file_id] = self._text_path(file_id)
            except ValueError:
                continue
        return found

    def read_ahead(self, logs: dict[str, bytes | None]) -> None:
        """Keep logs a thread read, for the documents' first open."""
        for file_id, blob in logs.items():
            if file_id not in self._body:
                self._read_ahead[file_id] = blob

    def document(self, doc_id: str):
        """The document a socket asked for, by the name it uses.

        `manifest` or `text/<file id>`, and nothing else -- the name comes
        off a URL, so anything not recognised is refused rather than
        guessed at.
        """
        if doc_id == "manifest":
            return self.manifest
        if doc_id.startswith("text/"):
            file_id = doc_id[len("text/"):]
            if self.body(file_id) is None:
                return None
            return self.texts.get(file_id)
        return None

    def _log_path(self, name: str) -> Path:
        """Where a document's log lives, manifest included."""
        if name == "manifest":
            return self.root / "manifest.y"
        return self._text_path(name)

    def _text_path(self, file_id: str) -> Path:
        """Where a document's log lives.

        The id is checked rather than trusted.  It is a *key in a CRDT map*,
        and that map is written by every peer and by every authenticated
        browser through the manifest socket -- so "the name came off a URL and
        anything unrecognised is refused" was only true of a dictionary
        somebody else could fill in.  An id of `../../..` wrote outside the
        project, and created the directories on the way.
        """
        if not _WELL_FORMED_ID.fullmatch(file_id):
            raise ValueError(f"not a file id: {file_id[:40]!r}")
        return self.root / f"{file_id}.y"

    def body(self, file_id: str) -> Text | None:
        """The shared text of a file, opening its document if it is not open.

        A closed store opens nothing: its subscriptions were dropped on the
        thread that made them, and one made after that would be dropped
        by the garbage collector on whichever thread ran next.
        """
        if file_id in self._body:
            return self._body[file_id]
        if self._closed:
            return None
        record = self.files.get(file_id)
        if record is None or record.get("kind") != "text":
            return None

        try:
            log = self._text_path(file_id)
        except ValueError:
            # An id that is not one. A manifest entry is written by other
            # people, so this is refused the way an unknown document is --
            # returning None -- rather than raised out of a socket handler.
            return None

        doc = Doc()
        had_a_log = persist.load(
            log, doc, self._read_ahead.pop(file_id, persist.UNREAD)) >= 0
        text = _root(doc, "text", Text)

        self.texts[file_id] = doc
        self._body[file_id] = text
        self._subscriptions.append((doc, doc.observe(self._watcher_for(file_id))))
        # What is on disk is the truth for a document being opened for the
        # first time; after that the document is.
        #
        # Except where the document exists elsewhere and merely has not
        # arrived, in which case seeding is actively dangerous.  A `.y` log
        # that is *present and unreadable* -- a sync tool's conflict copy,
        # one torn header -- would be re-seeded from disk as a fresh
        # insertion, and merging that with a peer who still has the original
        # produces every line of the file twice, silently.
        #
        # A log that was never there is a different matter: this document has
        # not existed here before, so building it from the file is exactly
        # right, and it is how the person who shares a project puts their own
        # work into it in the first place.
        if not str(text) and (not had_a_log or not self.shared):
            if (
                self.seed_from_disk and not self._held_by_another(file_id, record["path"])
                and not self.not_shared(str(record["path"]))
            ):
                on_disk = self._read(record["path"])
                if on_disk:
                    with doc.transaction(origin=FROM_DISK):
                        text += on_disk
                # An empty file is recorded as written empty. It was left
                # out, and the watcher's late report of a file just made,
                # read while the disk was still empty, then missed the echo
                # guard and folded "" over whatever had been typed into it.
                # See test_a_new_file_keeps_its_first_keystrokes.py. Only a
                # file that is there, since `_read` says "" for a missing
                # one too, and a peer's empty file recorded as written
                # would never be written.
                if on_disk or self._is_file(record["path"]):
                    self.last_projected[file_id] = on_disk
                    self._note_projected(file_id, on_disk)
        else:
            self.last_projected.setdefault(file_id, str(text))
            if had_a_log and self.seed_from_disk:
                self._fold_outside_edit(file_id, record, text)
        return text

    @contextlib.contextmanager
    def live_outside_edits(self, stamp: str):
        """Label what is recorded inside as a change seen while running.

        Entered by the watcher for one tick.  `outside_source` is the
        tick's stamp, `outside:<ms>`, so that a version recorded here,
        whether by the fold that runs when a not-yet-open document is
        first read or by the watcher itself, never coalesces with a typed
        save and folds with the others of its tick in the timeline.
        """
        before = (self.outside_why, self.outside_source)
        self.outside_why = "changed outside NextTex"
        self.outside_source = stamp
        try:
            yield
        finally:
            self.outside_why, self.outside_source = before

    def _fold_outside_edit(self, file_id: str, record, text: Text) -> None:
        """Notice a file that changed while nothing was watching it.

        The watcher reports only what happens while the server is up, and
        a document with a log is opened from the log, so a chapter edited
        in another editor while NextTex was stopped was overwritten by the
        next projection without a version, silently.

        "Disk differs from document" is not the test.  The log is appended
        inside the transaction and the file is written up to 120 ms later,
        so a server killed in that gap reopens with the document ahead of
        the file, and folding the file in would publish a revert of the
        edit to every peer.  The question is whether anything outside
        NextTex touched the file since this install last wrote it, which is
        what the projection record answers.  Three cases:

        - the file matches what was last written: untouched. If the
          document has moved on since, it is written out now, which the
          crash case used to leave until the next edit;
        - the file matches the document: nothing to do, and the record is
          brought up to date;
        - neither: an edit made outside, folded in as one and recorded as
          a version under this install's name.

        A file with no record, because this store predates the record, the
        document was built elsewhere, or the file came back under an id
        that had none, is the case the writer decided on 24 September 2026:
        the file wins. The document's text is recorded as a version first,
        so what the editor held can be restored; a pane had drawn a log's
        449 bytes over a 69-byte file that said something else, and the
        next keystroke would have written them over it. The cost, accepted:
        a server killed between the log and the write, on a file it has no
        record for, loses that last moment of typing.
        """
        known = self._projected.get(file_id)
        relative = record.get("path") or ""
        on_disk = self._read(relative)
        if not on_disk:
            return
        current = str(text)
        if on_disk == current:
            self._note_projected(file_id, on_disk)
            return
        if known is None:
            self._keep_what_the_editor_held(relative, current)
        elif _sha(on_disk) == known:
            # Ours, and behind the document.  `last_projected` holding the
            # document's text is what would stop `_write` from writing it.
            self.last_projected[file_id] = on_disk
            self._dirty.add(file_id)
            self._schedule()
            return
        self.ingest(relative, on_disk)
        self._note_projected(file_id, on_disk)
        session = self.session
        recorder = getattr(session, "record_version", None)
        if recorder is not None:
            try:
                path = self.project.resolve(relative)
            except (PermissionError, OSError, ValueError):
                return
            recorder(
                path, on_disk, previous=current, by="outside",
                why=self.outside_why, source=self.outside_source,
            )

    def _keep_what_the_editor_held(
        self, relative: str, current: str,
        why: str = "What the editor held when the file on disk won",
    ) -> None:
        """A version of the document's text, before a file with no record
        of this install's writing it wins over it."""
        recorder = getattr(self.session, "record_version", None)
        if recorder is None or not current:
            return
        try:
            path = self.project.resolve(relative)
        except (PermissionError, OSError, ValueError):
            return
        recorder(
            path, current, by="you",
            why=why,
            source=self.outside_source,
        )

    # --- the paragraph merge ---------------------------------------------

    def hold(self, file_id: str, seconds: float) -> None:
        """Keep one document off the disk until `release`, or `seconds`."""
        previous = self.held.get(file_id)
        if previous is not None:
            previous.cancel()
        try:
            timer = asyncio.get_running_loop().call_later(seconds, self.release, file_id)
        except RuntimeError:
            timer = None
        self.held[file_id] = timer

    def release(self, file_id: str) -> None:
        if file_id not in self.held:
            return
        timer = self.held.pop(file_id)
        if timer is not None:
            timer.cancel()
        self._dirty.add(file_id)
        self._schedule()

    def rewrite(self, file_id: str, target: str) -> bool:
        """Make a document say `target`, as an edit made here, so it reaches
        every peer the way typing does. Whether anything changed."""
        text = self.body(file_id)
        doc = self.texts.get(file_id)
        if text is None or doc is None:
            return False
        before = str(text)
        spans = edits_for(before, target)
        if not spans:
            return False
        with doc.transaction():
            splice(text, before, spans)
        if str(text) != target:
            with doc.transaction():
                del text[0:len(text)]
                text += target
        return True

    def keep_version(self, file_id: str, content: str, why: str) -> None:
        """A version of a file's text, named, before a merge changes it."""
        recorder = getattr(self.session, "record_version", None)
        record = self.files.get(file_id)
        if recorder is None or record is None:
            return
        relative = str(record.get("path") or "")
        try:
            path = self.project.resolve(relative)
        except (PermissionError, OSError, ValueError):
            return
        # "import", as the rejoin's own record is, so the save that follows
        # does not fold it away as one more keystroke of a burst.
        recorder(path, content, by="you", why=why, op="import")

    def _watcher_for(self, file_id: str) -> Callable:
        def observed(event) -> None:
            if self._closed:
                return
            self._persist(file_id, event.update)
            self._moved(f"text/{file_id}", event.update)
            # A change that came from disk is already on disk.
            if file_id in self._projecting:
                return
            if not self.applying_remote:
                # Somebody at this keyboard, or this install's agent.  Noted
                # so that the projection knows whether it is writing this
                # install's own work or somebody else's; see `_write`.
                #
                # A flag rather than the transaction's origin, because
                # pycrdt's event does not carry one.
                self._authored.add(file_id)
            self._dirty.add(file_id)
            self._schedule()

        return observed

    def _persist(self, name: str, update: bytes) -> None:
        """Add one update to a document's log.

        Called from inside the transaction that produced it, which is the
        constraint that shapes this: **nothing here may read the document.**
        pycrdt refuses a nested transaction -- `str(text)` and
        `doc.get_update()` both need one -- and the error it raises,
        "Already mutably borrowed", arrives from underneath an observer with
        no indication of which of them asked.

        So the update is handed in rather than derived, and compaction, which
        does have to read the document, waits for `_compact` on a path where
        no transaction is open.

        Checked against the root first, and here rather than only at the
        flush, because this is the first thing to touch the disk after a
        peer's edit arrives: `persist.append` makes the directories it
        needs, so a project folder that had been moved away came back at
        its old path as `.nexttex/collab/docs` and nothing else.
        """
        if not self._root_present():
            return
        try:
            persist.append(self.root / f"{name}.y", update)
        except OSError:
            pass
        self._grown.add(name)

    # --- the folder itself ---------------------------------------------------

    def _root_present(self) -> bool:
        """Whether the project's folder is still there, noting it once if not.

        A folder that is gone from this disk is a fact about this disk.
        The first version of this store never asked, and so `rm -rf` of a
        shared project, or moving it, or a drive that went to sleep, read
        as every file being deleted one by one, was published as such, and
        moved the whole project into every collaborator's trash.
        """
        if self.root_lost:
            return False
        if self.project.root.is_dir():
            return True
        self._lose_root()
        return False

    def _lose_root(self) -> None:
        self.root_lost = True
        self._gone_pending.clear()
        self._gone_deferred = False
        self._dirty.clear()
        self.arrived.clear()
        self._grown.clear()
        noted = getattr(self.session, "note_root_lost", None)
        if noted is not None:
            noted()

    def _compact(self) -> None:
        """Squash any log that has outgrown a snapshot of its document.

        Only ever called with no transaction open -- see `_persist`.
        """
        pending, self._grown = self._grown, set()
        for name in pending:
            doc = self.manifest if name == "manifest" else self.texts.get(name)
            if doc is None:
                continue
            try:
                path = self._log_path(name)
            except ValueError:
                continue
            try:
                if persist.should_compact(path, doc, self._encoded):
                    persist.snapshot(path, doc)
            except OSError:
                pass

    # --- adopting the files that are there --------------------------------

    def adopt(self) -> None:
        """Bring every file in the project into the manifest.

        Run when a project is opened.  Idempotent: a file already listed is
        left exactly as it is, including its id, so opening a project twice
        does not renumber anything.

        `shared` says whether other people hold this project too, because it
        changes what a missing file means -- see below.
        """
        shared = self.shared
        seen: set[str] = set()
        # Taken once. Asking `file_id_for` inside the loop would rebuild the
        # index on every iteration, because each file adopted changes the
        # manifest -- which is the quadratic cost this is here to avoid.
        known = {
            record.get("path"): record
            for record in self.files.values()
            if not record.get("trashed")
        }
        deleted: dict[str, list[str]] | None = None
        for relative, kind, size in self._walk():
            seen.add(relative)
            if relative in self._following:
                # A file somebody else deleted, on its way to the trash
                # here; see `_following`.
                continue
            if relative not in known:
                if deleted is None:
                    deleted = self._deleted_by_path()
                stale = self._stale_copy(relative, deleted.get(relative, ()))
                if stale:
                    # Deleted, with the deletion agreed and persisted, and
                    # this machine closed before it followed it. Named, so
                    # the next flush follows it into the trash as it would
                    # have, rather than a fresh record bringing it back
                    # for everybody.
                    self._named[stale] = relative
                    self._paths_moved = True
                    self._schedule()
                    continue
            if (
                relative in known and known[relative].get("kind") == "text"
                and size <= MAX_TEXT_BYTES and self._not_utf8(relative, size)
            ):
                # Recorded as text before a share looked at its bytes. Its
                # document could never hold it, so peers were sent an empty
                # file: retired, which moves the peers' empty copy to their
                # trash, and recorded again below as the bytes it is.
                known.pop(relative)["trashed"] = True
            if relative in known:
                # Left as it is, with one exception.  A project opened by a
                # NextTex that called `.py` binary carries its scripts as
                # blobs, and a blob has no document for the editor to bind
                # to: the browser waited eight seconds for one and fell
                # back to a read-only pane.  A record whose kind the tree
                # now disagrees with is promoted in place, keeping its id;
                # `body()` then opens a fresh document and seeds it from
                # disk, the way any text record with no log yet is opened.
                # Never the other way: a text record is a document somebody
                # may be editing, and a suffix leaving the list must not
                # take that away.
                record = known[relative]
                if (
                    kind == "text"
                    and size <= MAX_TEXT_BYTES
                    and record.get("kind") != "text"
                ):
                    record["kind"] = "text"
                continue
            # The tree has already decided what is editable text, using the
            # same rule the file list draws with. Asking it rather than
            # re-deriving from the suffix keeps the two from disagreeing
            # about a file -- which would show as an openable file with no
            # shared document behind it.
            textual = (
                kind == "text" and size <= MAX_TEXT_BYTES
                and not self._not_utf8(relative, size)
            )
            record = Map({
                "path": relative,
                "kind": "text" if textual else "blob",
                "size": size,
                "trashed": False,
            })
            # The path-derived id only while nobody else holds the project.
            # On a shared one two people can make the same new path apart,
            # and one id for both merged their two files into one (Q-009).
            self.files[self._new_id(relative, adopting=not shared)] = record
            known[relative] = record

        self._drop_newly_unshared(known)
        seen.update(self._unshared)

        # A record made for a link out of the project before links were
        # left out: retired, so a peer's empty copy goes to its trash. Not
        # followed here: `_trash_locally` resolves the path, which a link
        # out of the project fails, so this machine's link stays.
        for relative in self._outside:
            record = known.get(relative)
            if record is not None:
                record["trashed"] = True
                seen.add(relative)

        # A file listed but no longer on disk was deleted while this peer was
        # not looking.  Marked rather than removed: a map delete concurrent
        # with an edit is ambiguous, and a flag is not.
        #
        # **Only for a project that is not shared.**  On a shared one, "the
        # manifest names a file this disk does not have" is the ordinary
        # state of a peer that has just joined, or of one that was killed
        # between a manifest record persisting and its projection landing.
        # Trashing them gossiped the deletion back to the person who had
        # shared the project, whose copy then stopped being written -- a
        # join could delete somebody else's chapters.
        if not shared:
            for file_id, record in list(self.files.items()):
                if record.get("trashed"):
                    continue
                if record.get("path") not in seen:
                    self._gone_pending.setdefault(file_id, "")
            if self._gone_pending:
                self._schedule()

    def _deleted_by_path(self) -> dict[str, list[str]]:
        """Every deleted record's id, by its path."""
        found: dict[str, list[str]] = {}
        for file_id, record in self.files.items():
            if record.get("trashed") and record.get("path"):
                found.setdefault(str(record["path"]), []).append(file_id)
        return found

    def _stale_copy(self, relative: str, candidates) -> str:
        """The id of the deleted record whose file `relative` still is, or "".

        A record already deleted when the manifest opens was left out of
        the baseline, so its file, still on this disk, was never followed
        into the trash, and `adopt` gave the file a fresh record that
        brought it back for everybody; found while fixing the thesis's
        returning figures on 13 November 2026. The file is the deleted
        one only when its bytes are exactly what this install last wrote
        or sent for that record: a text file by `_projected`, a binary by
        `_blob_shas`. A binary with no digest, from before the digests
        were kept, and an empty file, which matches any empty record, are
        new files and are adopted, since a wrong match puts a writer's new
        file in the trash.
        """
        for file_id in candidates:
            record = self.files.get(file_id) or {}
            if record.get("kind") == "text":
                want = self._projected.get(file_id)
                if not want:
                    continue
                text = self._read(relative)
                if text and _sha(text) == want:
                    return file_id
            else:
                want = self._blob_shas.get(file_id)
                if not want:
                    continue
                try:
                    data = self.project.resolve(relative).read_bytes()
                except (OSError, ValueError):
                    continue
                if data and hashlib.sha256(data).hexdigest() == want:
                    return file_id
        return ""

    # --- a copy that already has files ------------------------------------

    def reconcile_plan(self) -> list[dict]:
        """What accepting a join into this folder would do to each file.

        For a folder that already held files when the share arrived: a
        git clone, a backup, a copy made before sharing.  The shared
        document is the truth and has been synced into memory; the disk
        is a proposal.  Read-only, so the offer card can show it before
        anything is done.  Five outcomes:

        - `same`: the file matches the document, or a binary matches its
          record's size, which is all a binary can be compared by here;
        - `differs`: both exist and disagree.  The document wins on disk;
          a text file's local text goes into the history as a labelled
          version and a binary's local bytes into the trash;
        - `new here`: on disk and not in the manifest.  Added as a new
          file, which reaches everybody;
        - `new from peers`: in the manifest and not on disk.  Written.  A
          copy that lacks a file is not an instruction to delete it;
        - `deleted elsewhere`: on disk, and the manifest says the others
          deleted it.  Into the trash here too, rather than brought back
          for everybody by being adopted as a new file.

        Where the folder is a git checkout and the file is tracked, what
        `HEAD` holds is a base for the two sides, and `differs` splits:

        - `behind`: the file is exactly what git has, so it carries no
          local edits and the document simply replaces it, with nothing
          to keep since git keeps it;
        - `merged`: the local edits since `HEAD` apply cleanly to the
          document, by `git merge-file`, so the merged text is what lands
          and reaches everybody, with the local text kept as a version
          all the same.

        A merge with conflicts stays `differs`: markers must never reach
        a shared `.tex`.
        """
        on_disk = {path: (kind, size) for path, kind, size in self._walk()}
        live: dict[str, str] = {}
        trashed: dict[str, str] = {}
        for file_id, record in self.files.items():
            path = str(record.get("path") or "")
            if not path:
                continue
            if record.get("trashed"):
                trashed.setdefault(path, file_id)
            else:
                live[path] = file_id
        plan: list[dict] = []
        for path, (kind, size) in on_disk.items():
            if path in live:
                file_id = live[path]
                record = self.files[file_id]
                item = {"path": path, "kind": str(record.get("kind") or kind),
                        "id": file_id}
                if record.get("kind") == "text":
                    text = self.body(file_id)
                    local = self._read(path)
                    if text is not None and local == str(text):
                        item["outcome"] = "same"
                    else:
                        item["outcome"] = "differs"
                        if text is not None:
                            self._merge_against_git(item, local, str(text))
                else:
                    same = int(record.get("size") or 0) == size
                    item["outcome"] = "same" if same else "differs"
                plan.append(item)
            elif path in trashed:
                plan.append({"path": path, "kind": kind,
                             "outcome": "deleted elsewhere", "id": trashed[path]})
            else:
                plan.append({"path": path, "kind": kind, "outcome": "new here", "id": ""})
        for path, file_id in live.items():
            if path not in on_disk:
                record = self.files[file_id]
                plan.append({"path": path, "kind": str(record.get("kind") or "text"),
                             "outcome": "new from peers", "id": file_id})
        plan.sort(key=lambda item: item["path"])
        return plan

    def _merge_against_git(self, item: dict, local: str, shared: str) -> None:
        """Split `differs` three ways when git holds a base for it."""
        from nexttex import gitrepo

        base = gitrepo.head_text(self.project.root, item["path"])
        if base is None:
            return
        if local == base:
            item["outcome"] = "behind"
            return
        try:
            merged, conflicts = gitrepo.merge_three(
                self.project.root, base, local, shared,
            )
        except gitrepo.GitError:
            return
        if conflicts == 0:
            item["outcome"] = "merged"
            item["merged"] = merged
            return
        # Where git's merge conflicts, the paragraph merge keeps both
        # versions between comment lines, which compile, where git's markers
        # would not; a file type with no comments stays `differs`.
        kept = paragraphs.merge(
            base, local, shared, "this folder", "the shared copy", item["path"],
        )
        if not kept.commentless:
            item["outcome"] = "merged"
            item["merged"] = kept.text

    def reconcile_apply(self, plan: list[dict], *, history, trash,
                        peer: str = "", who: str = "") -> None:
        """Do what the plan says, and only then let the disk seed anything.

        Order matters throughout.  Local text that loses is recorded
        before the projection overwrites it.  `last_projected` is dropped
        for every file the projection must rewrite, because `body()` left
        it holding the document's text and `_write` skips a file whose
        content it believes it already wrote.  Files the others deleted go
        into the trash before `adopt()` runs, or `adopt()` would mint them
        fresh ids and bring them back for everybody.  Every text document
        is opened while seeding from disk is still off, so that no record
        is left to be seeded from a local file later, which is the
        doubling; and only then is seeding turned on for the files that
        are new here, which have no document anywhere else.
        """
        # The history is bound here, with the plan's ids first: `key_for`
        # adopts a path that has a file and no live record, which is
        # exactly what a file the others deleted looks like, and a version
        # filed under a fresh id would be a new file bringing the old one
        # back.  The plan knows the trashed record's id.
        ids = {item["path"]: item["id"] for item in plan if item.get("id")}
        history.bind(
            lambda relative: ids.get(relative) or self.key_for(relative),
            self.records(),
        )
        for item in plan:
            path, outcome, file_id = item["path"], item["outcome"], item.get("id") or ""
            if outcome in ("differs", "merged") and item["kind"] == "text":
                local = self._read(path)
                if local:
                    history.record_of(
                        history.key_of(path), path, local, by="you",
                        why="your copy before rejoining", op="import",
                        label="Before rejoining", peer=peer, who=who,
                    )
                if outcome == "merged":
                    # Into the document, as an edit made here, so it
                    # reaches everybody; then onto the disk by the flush.
                    self.ingest(path, str(item.get("merged") or ""))
                self.last_projected.pop(file_id, None)
            elif outcome == "behind":
                self.last_projected.pop(file_id, None)
            elif outcome in ("differs", "deleted elsewhere"):
                try:
                    trash.delete(
                        self.project.resolve(path), source="rejoin",
                        why="replaced when rejoining the share",
                    )
                except Exception:
                    log.warning("could not move %s into the trash before rejoining", path)
            elif outcome == "new from peers":
                self.last_projected.pop(file_id, None)
        for file_id, record in list(self.files.items()):
            if record.get("kind") == "text" and not record.get("trashed"):
                self.body(file_id)
        self.seed_from_disk = True
        self.adopt()
        for item in plan:
            if item["outcome"] == "new here":
                file_id = self.file_id_for(item["path"])
                if file_id is not None and self.files[file_id].get("kind") == "text":
                    self.body(file_id)

    def _walk(self) -> list[tuple[str, str, int]]:
        """Every file in the project that a share carries, as (path, kind,
        size). A link out of the project, and anything under one, is left
        out and kept in `_outside`, for `adopt` to retire a record made
        for one before links were left out."""
        found: list[tuple[str, str, int]] = []
        outside: set[str] = set()
        unshared: set[str] = set()
        self._mtimes: dict[str, float] = {}

        def descend(node: dict) -> None:
            for child in node.get("children") or []:
                if child.get("notShared"):
                    if child.get("type") == "dir":
                        unshared.update(_files_under(child))
                    else:
                        unshared.add(child["path"])
                    continue
                if child.get("link") == "outside":
                    if child.get("type") == "dir":
                        outside.update(_files_under(child))
                    else:
                        outside.add(child["path"])
                    continue
                if child.get("type") == "dir":
                    descend(child)
                else:
                    found.append((
                        child["path"],
                        child.get("kind", "binary"),
                        int(child.get("size") or 0),
                    ))
                    self._mtimes[child["path"]] = float(child.get("mtime") or 0.0)

        descend(self.project.tree())
        self._outside = outside
        self._unshared = unshared
        return found

    def not_shared(self, relative: str) -> bool:
        """Whether the project's not-shared rules cover a path: its file is
        this install's own, never written from, sent to or asked of a peer."""
        try:
            return bool(relative) and self.project.not_shared(relative)
        except OSError:
            return False

    def _drop_newly_unshared(self, known: dict) -> None:
        """Take the records the not-shared rules newly cover out of the
        manifest, without a tombstone, so every member keeps their copy.

        Only when the rules changed since this install last applied them,
        defaults included, which is what an update to a NextTex that has
        them is. A member on an older NextTex adopts such a path again and
        sends its record; that record is kept, and the guards on writing,
        sending and asking keep it inert here, rather than dropped again
        at every open, which the two installs would do to each other for
        ever."""
        config = self.project.config
        rules = json.dumps([sorted(config.not_shared), config.not_shared_defaults])
        path = self.root / NOT_SHARED_APPLIED
        try:
            applied = path.read_text(encoding="utf-8")
        except OSError:
            applied = ""
        if applied == rules:
            return
        for file_id, record in list(self.files.items()):
            where = record.get("path")
            if not record.get("trashed") and where in self._unshared:
                del self.files[file_id]
                self._named.pop(file_id, None)
                known.pop(where, None)
        try:
            write_atomically(path, rules)
        except OSError:
            pass

    def _not_utf8(self, relative: str, size: int) -> bool:
        """Whether a file the tree calls text is not UTF-8, so a share
        carries its bytes rather than an empty document. Asked once per
        path, size and modification time."""
        key = (relative, size, self._mtimes.get(relative, 0.0))
        known = self._utf8_seen.get(key)
        if known is not None:
            return known
        try:
            data = self.project.resolve(relative).read_bytes()
            data.decode("utf-8")
            verdict = False
        except UnicodeDecodeError:
            verdict = True
        except (OSError, ValueError):
            return False
        self._utf8_seen[key] = verdict
        return verdict

    def _read(self, relative: str) -> str:
        try:
            return read_text(self.project.resolve(relative)) or ""
        except (OSError, ValueError):
            return ""

    def _is_file(self, relative: str) -> bool:
        try:
            return self.project.resolve(relative).is_file()
        except (OSError, ValueError):
            return False

    def note_gone(self, relative: str) -> bool:
        """A file this install has just moved to the trash.

        Flagged at once, unlike a sighting from the watcher, because the
        route that calls this did the deleting and there is no gap to
        wait out.  Waiting for the watcher, three or four hundred
        milliseconds behind, left a window in which a new file made under
        the same name found the old record live and took its id, and with
        it the old file's past: the agent deleting and recreating a file
        in one turn fits inside that window easily.
        """
        file_id = self.file_id_for(relative)
        if file_id is None:
            return False
        record = self.files.get(file_id)
        if record is None or record.get("trashed"):
            return False
        record["trashed"] = True
        self._gone_pending.pop(file_id, None)
        return True

    def forget_machinery(self) -> int:
        """Drop deleted records of files NextTex would no longer adopt.

        A NextTex before 7c96b5c, 14 September 2026, hid a virtual
        environment only under the names `.venv` and `venv`, so the NexusQC
        paper adopted `.venv-fig/` and kept its records after the folder
        went. Such a record is no one's work, and nothing else ever removes
        a record. Only deleted ones go: a live record is a file still on
        some disk, and dropping it is not this method's decision. The
        folder is gone by now, so a virtual environment is recognised by a
        `pyvenv.cfg` record under it rather than on disk. Returns how many
        were dropped. Run once when a project is opened.
        """
        paths = {str(r.get("path") or "") for r in self.files.values()}
        venvs = {str(PurePosixPath(p).parent) for p in paths
                 if PurePosixPath(p).name == VENV_MARKER}

        def machinery(relative: str) -> bool:
            path = PurePosixPath(relative)
            if path.name in IGNORED_FILES:
                return True
            above = [str(p) for p in path.parents if str(p) != "."]
            return any(PurePosixPath(d).name in IGNORED_DIRS or d in venvs for d in above)

        gone = [file_id for file_id, record in list(self.files.items())
                if record.get("trashed") and machinery(str(record.get("path") or ""))]
        if gone:
            with self.manifest.transaction():
                for file_id in gone:
                    del self.files[file_id]
        return len(gone)

    def expire_deleted(self, members: set[str], now: float | None = None,
                       grace: float | None = None) -> int:
        """Drop deleted records every other member has seen go, a grace
        period after the last of them did; see `forgetting.py`. `members`
        is every other member whose acknowledgment counts, empty for a
        project nobody else holds. Returns how many were dropped."""
        from . import forgetting

        if getattr(self, "forgetting", None) is None:
            self.forgetting = forgetting.Forgetting(self.root)
        trashed = {file_id for file_id, record in self.files.items() if record.get("trashed")}
        drop = self.forgetting.due(
            trashed, set(members), time.time() if now is None else now,
            forgetting.GRACE if grace is None else grace,
        )
        drop = [file_id for file_id in drop
                if file_id in self.files and self.files[file_id].get("trashed")]
        if drop:
            with self.manifest.transaction():
                for file_id in drop:
                    del self.files[file_id]
        return len(drop)

    def key_for(self, relative: str) -> str | None:
        """The key a path's history is filed under: the file's id.

        The live record's, when there is one.  Failing that, a file that
        is on disk is one the manifest has not adopted yet, so it is
        adopted here and its fresh id answered, rather than guessed from
        the path's slug: the slug may belong to a trashed file of the same
        name, and a version filed under it would hand the new file the old
        one's past.  A path with no file and no live record is a trashed
        one, and its trashed record's id is the answer, which is what a
        purge of a deleted file's history, or a restore from an old trash
        entry, needs.  None only when the manifest has never heard of it.

        Safe from a worker thread: the history records versions off the
        loop, and this is where it asks for a key, so a call from any
        thread but the manifest's own is run on the loop and waited for.
        Adopting from a worker would write the manifest map from a thread
        pycrdt does not allow, and the loop may be inside a transaction
        of its own at that moment.
        """
        if threading.get_ident() != self._thread and self._loop is not None:
            try:
                return asyncio.run_coroutine_threadsafe(
                    self._key_for_on_loop(relative), self._loop,
                ).result(timeout=30)
            except RuntimeError:
                # The loop is gone: the session is closing under this
                # thread.  Nothing can be adopted any more; answer from
                # the index alone and never touch the manifest.
                return self._by_path.get(relative) if self._by_path else None
        return self._key_for_here(relative)

    async def _key_for_on_loop(self, relative: str) -> str | None:
        return self._key_for_here(relative)

    def _key_for_here(self, relative: str) -> str | None:
        file_id = self.file_id_for(relative)
        if file_id:
            return file_id
        try:
            if self.project.resolve(relative).is_file():
                self.adopt()
                file_id = self.file_id_for(relative)
                if file_id:
                    return file_id
        except (PermissionError, OSError, ValueError):
            pass
        for file_id in sorted(self.files):
            record = self.files[file_id]
            if record.get("path") == relative and record.get("trashed"):
                return file_id
        return None

    def records(self) -> list[tuple[str, str, bool]]:
        """Every record as `(id, path, trashed)`, for the history's migration."""
        return [
            (file_id, str(record.get("path") or ""), bool(record.get("trashed")))
            for file_id, record in self.files.items()
        ]

    def untrash(self, original: str, relative: str, text: str | None,
                file_id: str = "") -> None:
        """A file coming back from the trash, under the id it had before.

        `file_id_for` skips trashed records, so an ordinary `ingest` would
        mint a *new* id for the same path and orphan the document -- and its
        history with it. Clearing the flag first is what keeps a restore a
        restore rather than a new file that happens to have the old name.

        `original` and `relative` differ when the old name had been taken
        and the file came back beside it.  This used to be told only the new
        name, which matched no trashed record at all, so a fresh id was
        minted after all: the original document stayed trashed for ever with
        a collaborator's offline edits sealed inside it, and that peer went
        on holding a stale file it could no longer write to.
        """
        # By id when the trash entry carried one, since two trashed
        # records can share a path; by the original path otherwise.
        for candidate, record in self.files.items():
            if not record.get("trashed"):
                continue
            if (file_id and candidate == file_id) or (
                not file_id and record.get("path") == original
            ):
                record["trashed"] = False
                if relative != record.get("path"):
                    record["path"] = relative
                break
        if text is not None:
            self.ingest(relative, text)

    def rename(self, old: str, new: str) -> None:
        """Follow a rename, keeping the document and everybody typing in it.

        A path is a *property* of a file here, so this is one write to one
        field.  Doing nothing instead was the worst bug in this feature: the
        manifest went on naming the old path, the watcher saw one file
        disappear and another appear and duly trashed the first and adopted
        the second, and the browser -- whose editor is bound to the original
        `Y.Text` -- carried on looking completely normal while nothing it
        typed reached the disk ever again. There is no autosave left to catch
        that, and on a shared project the trashing gossiped outwards.

        A folder move renames everything under it, for the same reason the
        editor's own buffer remap does: matching only the moved path itself
        leaves every file inside it pointing at a name that is gone.
        """
        prefix = f"{old}/"
        for file_id, record in list(self.files.items()):
            path = record.get("path") or ""
            if path == old:
                moved = new
            elif path.startswith(prefix):
                moved = f"{new}/{path[len(prefix):]}"
            else:
                continue
            record["path"] = moved
            # What was last written is still what is on disk; only its name
            # changed. Dropping this would make the next projection think the
            # file had moved on underneath it.
            if file_id in self.last_projected:
                self.last_projected[file_id] = self.last_projected[file_id]

    def live_under(self, folder: str) -> dict[str, str]:
        """The live records inside a folder, by their path within it."""
        prefix = f"{folder}/"
        return {
            path[len(prefix):]: file_id
            for file_id, record in self.files.items()
            if not record.get("trashed")
            and (path := str(record.get("path") or "")).startswith(prefix)
        }

    def files_under(self, folder: str) -> set[str]:
        """The files on disk inside a folder, by their path within it, as
        the tree sees them: what it ignores is not here either."""
        prefix = f"{folder}/"
        return {
            path[len(prefix):]
            for path, _kind, _size in self._walk()
            if path.startswith(prefix)
        }

    # --- disk -> document -------------------------------------------------

    def ingest(self, relative: str, after: str | None, *, by: str = "external",
               gone: bool = False) -> bool:
        """Fold what is now on disk into the shared document.

        Returns whether anything changed.  Every out-of-band writer comes
        through here: the file watcher, a restore from trash, an upload, a
        template, a restored version.

        **`after=None` means "nothing to say about this file", and only
        `gone=True` means it was deleted.**  Those were the same thing at
        first, and `read_text` returns None for a file it cannot *decode* as
        well as for one that is not there -- so every figure in the project
        was marked as deleted the moment it was rewritten, and a `.tex` with
        one stray latin-1 byte went the same way.  A trashed record stops
        being projected, so the file then quietly stopped being written for
        the rest of the session, and in a shared project the trashing
        gossiped to everybody else.
        """
        if self.not_shared(relative):
            # This install's own file, whatever a record says: an edit to it
            # reaches nobody.
            return False
        if not gone:
            # The file is on the disk.  Whatever this tick has to say about
            # its contents, its *existence* answers a deletion that was
            # pending or has already settled, and that answer has to be
            # given before anything below returns early.
            self._came_back(relative)
        if after is None and not gone:
            # Nothing to fold, but perhaps something to record: a figure a
            # script just saved, an image that arrived in a git pull.  A
            # binary the manifest does not know was never adopted until
            # the next open, so its past did not travel and, now that a
            # file's bytes do, neither would they.  The walk is the same
            # idempotent one a new text file triggers, and only for a path
            # the manifest lacks.
            if self.file_id_for(relative) is None:
                try:
                    if self.project.resolve(relative).is_file():
                        self.adopt()
                        return self.file_id_for(relative) is not None
                except (PermissionError, OSError, ValueError):
                    return False
            return False
        if after is not None and not isinstance(after, str):
            # A figure, or a restored version of one. Binary files are
            # carried as blobs and have no shared text to fold anything into,
            # and handing bytes to a `Y.Text` raises from inside pycrdt with
            # a message about neither the file nor the caller.
            return False
        adopted = False
        file_id = self.file_id_for(relative)
        if file_id is None:
            if after is None:
                return False
            # A file that appeared while we were not looking -- created in
            # another terminal, or arriving in a `git pull`.
            self.adopt()
            file_id = self.file_id_for(relative)
            if file_id is None:
                return False
            adopted = True
            # Opening it seeds the document from disk, so the diff below
            # will rightly find nothing to do. The manifest still gained a
            # file, which is the change worth reporting.
            self.body(file_id)

        if after is None:
            record = self.files.get(file_id)
            if record is not None and not record.get("trashed"):
                # Not flagged here.  A file absent at the instant the
                # watcher looked is not a file that was deleted: a tool
                # that rewrites by unlinking and recreating leaves exactly
                # that gap, and the flag is shared state, so setting it
                # now and clearing it a moment later would publish a
                # deletion to every peer, and one whose flush landed inside
                # the gap would move its own copy into its trash before the
                # retraction arrived.  Here it went further than that: the
                # next flush found the file back and moved it into this
                # machine's trash, silently, which is how an .aux written
                # by hand vanished mid-run.  The flag goes on at the flush,
                # if the file is still missing then.
                self._gone_pending[file_id] = self.outside_source
                self._schedule()
                return True
            return False

        # The echo guard.  This exact string is what we last wrote, so this
        # is our own write coming back around the loop.
        if self.last_projected.get(file_id) == after:
            return adopted

        text = self.body(file_id)
        if text is None:
            return False

        before = str(text)
        # What the disk said when this install last wrote or read it: the
        # common ancestor of the document and the file. A document that
        # has moved on from it, typing inside the flush's debounce or a
        # collaborator's edit not yet written out, holds changes the file
        # does not, and a two-way diff read each of them as a deletion made
        # on disk and deleted it. So the fold is a merge, by paragraph, the
        # same rule two installs that wrote apart are merged by: where both
        # changed one paragraph, both versions stay between comment lines
        # and the writer keeps one, and the document's text is kept as a
        # version first. A file type with no comments takes the disk's side
        # there, which was the rule for every file before.
        target = after
        base = self.last_projected.get(file_id)
        if base is not None and base != before and base != after and before != after:
            merged = paragraphs.merge(
                base, after, before, "the file on disk", "the editor", relative,
            )
            if merged.conflicts:
                self._keep_what_the_editor_held(
                    relative, before,
                    "What the editor held before the file on disk was merged in",
                )
                noted = getattr(self.session, "note_merged", None)
                if noted is not None and not merged.commentless:
                    noted(relative, merged.conflicts, "", "")
            target = merged.text
        spans = edits_for(before, target)
        if not spans:
            self.last_projected[file_id] = after
            return adopted

        doc = self.texts.get(file_id)
        if doc is None:
            # `body` populates both maps together, so this is unreachable in
            # ordinary use -- but indexing straight into `texts` here meant a
            # KeyError rather than a no-op if it ever stopped being true, and
            # this is on the path every outside write takes.
            return False

        self._projecting.add(file_id)
        try:
            with doc.transaction(origin=FROM_DISK):
                splice(text, before, spans)
            # The guard.  A document that does not say what the file says
            # after being told what the file says is one every peer will
            # converge on and the next keystroke will write over the file,
            # which is how a writer's bibliography came to read
            # "@articløidstrup2014improved" on screen while the file on
            # disk was clean.  Whatever a diff got wrong, the file goes in
            # whole and the miss is said out loud, with the file's name.
            if str(text) != target:
                log.error(
                    "the shared document of %s did not match the file after "
                    "an outside edit was folded in; replacing it with the file",
                    relative,
                )
                with doc.transaction(origin=FROM_DISK):
                    del text[0:len(text)]
                    text += target
        finally:
            self._projecting.discard(file_id)

        self.last_projected[file_id] = after
        if target != after:
            # The merge kept what the file does not have yet: write it out.
            self._dirty.add(file_id)
            self._schedule()
        # A thread on this file may have lost its text to the fold, and the
        # drawer reads threads again only when told (Q-054).
        if any(
            isinstance(thread, Map) and thread.get("file_id") == file_id
            for thread in self.comments.values()
        ):
            self._comments_changed(None)
        return True

    # --- document -> disk -------------------------------------------------

    def _schedule(self) -> None:
        """Arrange for the changed documents to be written out shortly.

        This is reached from inside a transaction -- an observer is what
        marks a document dirty -- so it must not write anything itself.
        `_write` reads the document, and pycrdt refuses the nested
        transaction that needs, with an "Already mutably borrowed" raised
        from underneath the observer and no clue as to which of them asked.
        Even the fallback for "there is no event loop" has to stay hands
        off: a caller with no loop is a test driving the store directly, and
        it can say `flush()` when it means it.
        """
        if self._timer is not None or self._closed:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        wait = min(PROJECT_DEBOUNCE * 2 ** self._failures, RETRY_MOST)
        self._timer = loop.call_later(wait, self._fire)

    def _fire(self) -> None:
        self._timer = None
        self.flush()

    def _part_clashes(self) -> None:
        """Two live records on one path become two files, or one.

        Two people who each make `chapters/03.tex` while apart hold two
        records for one path once they meet, since a new file in a shared
        project has an id of its own.  If the two say the same thing, as
        when both pulled the same commit, the second is dropped and nobody
        is told.  If they differ, the record with the larger id takes the
        name the upload chooser gives a file it keeps beside another,
        `03 (2).tex`, and the person at the keyboard is told.  Decided from
        the manifest alone, never the disk, so every peer makes the same
        change and the writes agree.
        """
        by_path: dict[str, list[str]] = {}
        for file_id, record in self.files.items():
            path = str(record.get("path") or "")
            if path and not record.get("trashed"):
                by_path.setdefault(path, []).append(file_id)
        taken = set(by_path)
        for path, ids in sorted(by_path.items()):
            if len(ids) < 2:
                continue
            keeper, *others = sorted(ids)
            for other in others:
                if self._same_content(keeper, other):
                    self.files[other]["trashed"] = True
                    continue
                parted = _kept_both(path, taken)
                taken.add(parted)
                self.files[other]["path"] = parted
                # Both written afresh: the disk file at the path may be
                # either one's, and a document already projected here
                # would otherwise never be written under its new name.
                for file_id in (keeper, other):
                    self.last_projected.pop(file_id, None)
                    self._dirty.add(file_id)
                noted = getattr(self.session, "note_clash", None)
                if noted is not None:
                    noted(path, parted)
        self._by_path = None

    def _held_by_another(self, file_id: str, path: str) -> bool:
        """Whether a different live record names this path.

        Then the file on disk is that record's, and a document opening
        here for the first time must not be seeded from it: two people's
        new files of one name met, and seeding the second from the first's
        file merged the two chapters into one (Q-009).  `_part_clashes`
        gives the second a name of its own at the next flush.

        Read from the path index, not a scan of the manifest. It is asked
        once for every document opened, and a send opens every text record
        the manifest names, trashed ones included, so the scan was
        quadratic across the FFI boundary: a paper with 188 files and three
        thousand records behind them spent 50 seconds here on a loaded
        machine, every join of it gave up at 30, and the laptop was told
        the connection had gone quiet.
        """
        self._index_paths()
        return any(other != file_id for other in self._holders.get(path, ()))

    def _same_content(self, one: str, two: str) -> bool:
        a, b = self.files[one], self.files[two]
        if a.get("kind") == "text" and b.get("kind") == "text":
            # Only documents already open. `body` would open the other one
            # by seeding it from the disk file the two records share, which
            # is the merge this is here to prevent.
            first, second = self._body.get(one), self._body.get(two)
            if first is None or second is None:
                return False
            return str(first) == str(second)
        # A binary record carries a size and no hash, and two figures of one
        # size are not one figure: they are kept as two.
        return False

    def settle_paths(self) -> None:
        """Follow renames and deletions that were made somewhere else.

        A path is a *property* of a file in the manifest, so a rename is one
        field changing, which is what keeps everybody's editor pointed at the
        same document however often it is renamed.  What it does not do is
        move the file, and nothing here used to either.  So the other machine
        kept the old name with the old contents, the new name did not appear
        until somebody happened to type into that document, and then that
        machine had both -- with its history still filed under a name nothing
        would look up again.

        A deletion had the mirror of it.  The record is flagged, projection
        stops writing that file, and the file simply sits there: in the tree,
        written by nothing, with no trash entry and therefore no way for the
        person at that machine to put it back.  Worse, opening it in another
        editor made the watcher ingest a path whose record is trashed, and
        `file_id_for` skips trashed records, so that machine ended up with
        two documents for one path.

        Never called from inside the manifest's own transaction: it touches
        the disk and the history, and neither is allowed from in there.
        """
        if self._closed:
            return
        live = {
            str(record.get("path") or "")
            for record in self.files.values() if not record.get("trashed")
        }
        self._following = {
            was for file_id, record in self.files.items()
            if record.get("trashed")
            and (was := self._named.get(file_id)) and was not in live
        } | set(self._deferred.values())
        try:
            self._settle_paths()
        finally:
            self._following = set(self._deferred.values())

    def _settle_paths(self) -> None:
        gone: list[tuple[str, str]] = []
        # The root resolved once for every first sighting in this pass,
        # not twice for each; see `Project.resolve_for_write`.
        root: Path | None = None
        for file_id, record in list(self.files.items()):
            path = record.get("path") or ""
            if not path:
                continue
            was = self._named.get(file_id)
            if self.not_shared(path) or (was and self.not_shared(was)):
                # This install's own copy: a peer's rename or deletion of
                # it is not followed here.
                continue
            if was is None:
                # First sight of this file. Nothing to follow yet; this is
                # the baseline the next change is measured against, and it
                # goes through the fence before it becomes one. A baseline
                # is a *source* path later on, and `_rename_locally` moves
                # whatever it names: an unfenced one let a peer name
                # `../../.ssh/id_rsa`, rename it, and have the file carried
                # off the disk into the project for everyone to read.
                try:
                    if root is None:
                        root = self.project.root.resolve()
                    self.project.resolve_for_write(path, root)
                except (PermissionError, OSError, ValueError):
                    continue
                self._named[file_id] = path
                continue
            if record.get("trashed"):
                # Not if something else holds this path and is alive.  A
                # path can carry more than one record: the file went, the
                # record was trashed, and a new file arrived under the same
                # name and was adopted afresh.  Following the old record's
                # deletion then means taking the new file off the disk,
                # which is the writer losing a file they just made.
                # `file_id_for` skips trashed records, so a hit here is a
                # live one by construction.
                if self.file_id_for(was) is not None:
                    continue
                if self._unfollowed.get(file_id) == was:
                    continue
                if file_id not in self._deferred:
                    gone.append((file_id, was))
            elif path != was:
                self._rename_locally(file_id, was, path)
        if len(gone) > FOLLOW_INLINE and self._loop_here():
            for file_id, was in gone:
                self._deferred[file_id] = was
                self._following.add(was)
            self._loop.create_task(self._follow_later(gone))
            return
        for file_id, was in gone:
            if self._trash_locally(was):
                self._named.pop(file_id, None)
            else:
                self._not_followed(file_id, was)

    def _not_followed(self, file_id: str, was: str) -> None:
        """A deletion that could not be followed here, which
        `_trash_locally` has said why of, left from now on; see
        `_unfollowed`."""
        self._unfollowed[file_id] = was

    def _loop_here(self) -> bool:
        """Whether this is the store's loop, running, on its thread."""
        try:
            return asyncio.get_running_loop() is self._loop
        except RuntimeError:
            return False

    async def _follow_later(self, gone: list[tuple[str, str]]) -> None:
        """Follow a batch of deletions a file at a time, letting the loop
        run between them. Each is asked again as it comes up, since the
        manifest can move while the batch waits: a restore brings a record
        back, and a new file can take a path."""
        left = True
        try:
            for file_id, was in gone:
                await asyncio.sleep(0)
                if self._closed or self.holding:
                    break
                record = self.files.get(file_id)
                if (
                    record is None or not record.get("trashed")
                    or self._named.get(file_id) != was
                    or self.file_id_for(was) is not None
                ):
                    self._deferred.pop(file_id, None)
                    self._following.discard(was)
                    continue
                if self._trash_locally(was):
                    self._named.pop(file_id, None)
                else:
                    self._not_followed(file_id, was)
                self._deferred.pop(file_id, None)
                self._following.discard(was)
            else:
                left = False
        finally:
            for file_id, was in gone:
                if self._deferred.pop(file_id, None) is not None:
                    self._following.discard(was)
            # Anything left, by a close or a hold, the next flush settles.
            # Only then: a batch walked to its end has nothing for another
            # flush to do, and asking for one anyway is how a batch that
            # failed came straight back.
            if left:
                self._paths_moved = True
                self._schedule()

    def _rename_locally(self, file_id: str, was: str, now_called: str) -> None:
        try:
            # Both ends, not one. The same fence the projection uses: a path
            # proposed by whoever is on the other end of the connection does
            # not get to name `.git/config` or a `latexmkrc`. It applies to
            # the source as much as the target, because a rename is a move
            # and the source is what gets moved. While only the target was
            # fenced, the target being inside the project was exactly what
            # made the escape useful: the file arrived where the manifest
            # could hand it to everybody.
            source = self.project.resolve_for_write(was)
            target = self.project.resolve_for_write(now_called)
        except (PermissionError, OSError, ValueError):
            return
        if not source.exists():
            self._named[file_id] = now_called
            return
        if target.exists():
            # This is not the disk the rename was made on.  The sender
            # refused a rename onto a name that was taken *there*, which says
            # nothing about here.  The manifest is the authority on what this
            # file is called, so whatever is in the way steps aside.
            #
            # Into the trash, which is where this app puts a file that has to
            # go.  It used to be renamed to `chapter (was here).tex` inside a
            # suppressed OSError: the writer's work was still on disk and
            # nothing anywhere said so, or said why a name they had chosen
            # was now somebody else's.  The trash is restorable, it is on a
            # screen, and removing the file is a change the watcher announces
            # like any other.
            if not self._trash_locally(now_called):
                return   # left for the next flush rather than written over
            if target.exists():
                return
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            source.rename(target)
        except OSError:
            return
        self._prune_emptied(source.parent)
        session = self.session
        if session is not None:
            # Without this the past stays filed under the old name, and the
            # file's whole history is unreachable from either name.
            session.history.note_move(was, now_called)
            # And the strip and the tabs follow, the way they do for a
            # rename made here.  Through a hook, because this runs inside
            # an observer and cannot await; a stub session in a test may
            # not have one.
            noted = getattr(session, "note_moved", None)
            if noted is not None:
                noted(was, now_called)
        self._named[file_id] = now_called

    def _prune_emptied(self, folder: Path) -> None:
        """Remove the folders a followed move or deletion left empty.

        A peer's folder rename or deletion arrives as one record at a
        time, and following each moved a file and left its folder, so the
        Windows laptop's thesis kept four empty chapter folders in its
        tree on 13 November 2026, and a throwaway share kept the old name
        of a renamed one. Upward from the file's own folder, stopping at
        the first that still holds anything and never at or above the
        project root; `rmdir` refuses a folder that is not empty, which
        is the whole test.
        """
        root = self.project.root.resolve()
        current = folder
        while current != root and root in current.parents:
            try:
                current.rmdir()
            except OSError:
                return
            current = current.parent

    def _came_back(self, relative: str) -> None:
        """A file is on this path again, so it was not deleted after all.

        Moving a file out of a watched directory and back is ordinary: a
        sync client does it, a `git` checkout does it, and an editor that
        saves by writing a temporary file and renaming it over the target
        does it on every save.  Without this, three things followed, and a
        real install showed all three on 23 September 2026.

        The pending sighting was never withdrawn, so a file that returned
        inside the debounce was still trashed by the flush.  The flag was
        never cleared, so a file that returned after the flush kept a
        record saying it was deleted.  And `file_id_for` skips trashed
        records, so the returning file was invisible to the lookup and the
        walk gave it a *second* record, leaving the first one trashed and
        still naming the path, which `settle_paths` then acts on by moving
        whatever is at that path into the trash.  A figure that left its
        folder for a moment came back, went into the trash, and took with
        it anything later written under the same name.

        Reviving the record rather than adopting a new one is what keeps
        the file's history, its id and its place in everybody else's
        manifest: to a collaborator this was never anything at all.
        """
        file_id = self._gone_outside.pop(relative, None)
        if file_id is None:
            # Nothing this machine's watcher called deleted was at this
            # path, which is the overwhelmingly common case and has to
            # stay cheap: this runs on every tick that found a file.  A
            # deletion the writer made through the trash is deliberately
            # not in here, so a new file taking a freed name is adopted as
            # itself rather than inheriting the deleted file's id and
            # history.  All that can be outstanding is a sighting not yet
            # settled, and dropping it is what stops the next flush from
            # trashing a file that is back.
            live = self.file_id_for(relative)
            if live is not None:
                self._gone_pending.pop(live, None)
            return
        self._gone_pending.pop(file_id, None)
        record = self.files.get(file_id)
        if record is not None and record.get("trashed"):
            record["trashed"] = False
            # The tree is drawn from events and was last told this file
            # had gone, so it has to be told it is back.  `note_arrived`
            # and not `note_trashed`: the latter is the announcement of a
            # deletion and closes the tab for the path, which is the
            # opposite of what has happened.
            noted = getattr(self.session, "note_arrived", None)
            if noted is not None:
                noted(relative)

    def _settle_gone(self) -> None:
        """Call deleted what this machine saw missing, if it still is.

        The debounce between the sighting and this is what tells a
        deletion from a rewrite: a file that is back on disk by now was
        never gone, and its record is left alone.  A file still absent is
        flagged here, outside the observer that noticed it, and
        `settle_paths` follows in the same flush.
        """
        if not self._gone_pending or self._closed:
            return
        # A folder being removed goes file by file, and exists until the
        # last of them: on a slow disk the first batch of sightings arrives
        # with the root still there.  So a batch that names half the
        # project or more is held for one more debounce and the root is
        # looked at again before any of it is called deleted.  A genuine
        # clearing-out inside a folder that stays is delayed by 120 ms.
        live = sum(1 for record in self.files.values() if not record.get("trashed"))
        if not self._gone_deferred and live and 2 * len(self._gone_pending) >= live:
            self._gone_deferred = True
            self._schedule()
            return
        self._gone_deferred = False
        if not self._root_present():
            return
        pending, self._gone_pending = self._gone_pending, {}
        went = False
        for file_id, stamp in pending.items():
            record = self.files.get(file_id)
            if record is None or record.get("trashed"):
                continue
            try:
                target = self.project.resolve(record.get("path") or "")
            except (PermissionError, OSError, ValueError):
                continue
            if not target.exists():
                record["trashed"] = True
                self._gone_outside[record.get("path") or ""] = file_id
                if stamp:
                    self._record_outside_deletion(file_id, target, stamp)
                # Say so, now that it is a deletion and not a gap: the tab
                # for it closes on this.  `_trash_locally` says it for a
                # peer's deletion whose file was still here, and returned
                # before its hook for a file the watcher saw go, so an rm
                # in a terminal closed nothing on the strip.
                noted = getattr(self.session, "note_trashed", None)
                if noted is not None:
                    noted(record.get("path") or "")
                went = True
        # And a build, once for the batch. The watcher's tick tells the
        # compiler about every write it sees, but a file it saw go is only
        # known to be deleted here, so a chapter removed in another terminal
        # stayed on the page until the next keystroke. The honest build
        # fails on the missing input and says so.
        if went:
            scheduled = getattr(self.session, "schedule_compile", None)
            if scheduled is not None:
                scheduled()

    def _record_outside_deletion(self, file_id: str, target: Path, stamp: str) -> None:
        """A text file the watcher saw go ends its history with a version.

        The trash route records one on the way out and this path did not,
        so an `rm` in a terminal, or a `git pull` that removed a chapter,
        left the file's history ending at its last save rather than at
        what it held when it went.  The text is the document's, which is
        the file as it was plus whatever had not reached the disk.  Only
        for a sighting the watcher made: the adopt walk's, with no stamp,
        is a file that went while nothing was running, and its last state
        is not known here.
        """
        text = self._body.get(file_id)
        recorder = getattr(self.session, "record_version", None)
        if text is None or recorder is None:
            return
        recorder(
            target, str(text), by="you", op="delete",
            why="deleted outside NextTex", source=stamp,
        )

    def _trash_locally(self, was: str) -> bool:
        """Put a file somebody else deleted into this machine's own trash."""
        trash = getattr(self.session, "trash", None)
        try:
            target = self.project.resolve_for_write(was)
        except (PermissionError, OSError, ValueError) as refused:
            log.warning("could not follow a deletion of %s: %s", was, refused)
            return False
        if not target.exists():
            return True
        if trash is None:
            log.warning("could not follow a deletion of %s: no trash to put it in", was)
            return False
        try:
            trash.delete(
                target, source="peer",
                why="a collaborator deleted it",
            )
        except Exception:
            log.warning("could not follow a deletion into the trash: %s", was)
            return False
        self._prune_emptied(target.parent)
        # Say so.  A file a peer deleted left this disk without a word:
        # the trash panel did not refresh and the tree learned of it only
        # from the watcher, if at all.  Through a hook, as `note_moved`
        # is, because this runs from a flush that cannot await and a stub
        # session in a test may not have one.
        noted = getattr(self.session, "note_trashed", None)
        if noted is not None:
            noted(was)
        return True

    def open_texts(self) -> dict[str, str]:
        """The live text of every document that is already open, by path.

        Only the open ones.  `body()` opens a document that is not, which
        reads its update log off disk and replays it, and doing that for
        every file in a thesis to answer a search is a great deal of work
        for something the files themselves already say.  A document is open
        because somebody has it in front of them, which is exactly the file
        whose newest sentence has not reached disk yet: the flush is on a
        debounce, so a search that read only disk would not find what was
        typed a moment ago and would read as broken.

        Called on the loop thread, because everything here touches a pycrdt
        document.  What it returns is plain strings, which is what the
        search itself works on and can take away with it.
        """
        out: dict[str, str] = {}
        for file_id, text in self._body.items():
            record = self.files.get(file_id)
            if record is None or record.get("trashed"):
                continue
            path = record.get("path")
            if isinstance(path, str):
                out[path] = str(text)
        return out

    def project_everything(self) -> None:
        """Mark every live record for writing, whatever the watcher saw.

        `_dirty` is filled by the observer on a document that changed, and
        a document that arrived with nothing in it produces no change to
        observe. On a join that is the difference between a file being
        written and not existing: a `.gitkeep` or an empty chapter was
        named in the manifest, listed on the offer card, accepted, and then
        simply absent, with nothing anywhere saying which file had gone.
        """
        for file_id, record in self.files.items():
            if not record.get("trashed") and record.get("kind") == "text":
                self._dirty.add(file_id)
        for file_id in self.arrived:
            self._dirty.add(file_id)

    def arrived_bytes(self) -> int:
        return sum(len(data) for data in self.arrived.values())

    def take_file(self, file_id: str, data: bytes) -> bool:
        """Park a peer's bytes for a binary record until the next flush.

        The checks that decide whether the bytes are wanted at all are the
        network's; this is only the parking, refused when the parked total
        has reached its bound, so a peer cannot fill this install's memory
        with files nobody will write.
        """
        if self.arrived_bytes() + len(data) > ARRIVED_LIMIT:
            return False
        self.arrived[file_id] = data
        self._dirty.add(file_id)
        self._schedule()
        return True

    def flush(self) -> None:
        """Write every changed document out, now.

        A file that could not be written **stays dirty**, and one that
        fails does not take the others with it.  The first version of this
        emptied the whole pending set before writing anything and caught only
        `OSError` -- so `write_atomically` raising `NotAFile` (a record whose
        path names a directory) lost every other pending write in the batch,
        the exception vanished into the event loop's handler because `_fire`
        is a timer callback, and nothing was ever retried because the set was
        already empty.

        Nothing at all when the folder is gone: not the deletions, which
        would be every file, not the writes, which would recreate the
        folder, and not the logs.
        """
        if self.holding or not self._root_present():
            return
        self._settle_gone()
        if self._paths_moved:
            self._paths_moved = False
            self._part_clashes()
            self.settle_paths()
        pending, self._dirty = self._dirty, set()
        waiting = pending & self.held.keys()
        pending -= waiting
        self._dirty |= waiting
        failed: set[str] = set()
        for file_id in pending:
            try:
                self._write(file_id)
            except PathRefused as refusal:
                # The path fence, or the control-file rule beside it.  This
                # one is *not* retried: retrying is for a write that might
                # succeed later, and a record naming `../../.ssh/config` or
                # `.git/hooks/pre-commit` will name it just as much next
                # time.  Putting it back was an endless loop, once every
                # 120 ms, with the refusal swallowed by the timer callback
                # so nothing anywhere said a word.
                record = self.files.get(file_id)
                self._refused[file_id] = (record or {}).get("path") or ""
                log.warning("refused a shared file: %s", refusal)
            except Exception:
                # A read-only directory, a disk that filled up, a path that
                # is not a file, or a file OneDrive or a virus scanner held
                # open, which Windows reports as "Access is denied". The
                # document is still correct and still shared; only this
                # peer's copy of the file is behind, and it is put back in
                # the queue so a later write tries again, backing off to
                # `RETRY_MOST`.
                failed.add(file_id)
        if failed:
            self._failures += 1
            self._dirty |= failed
            self._schedule()
        else:
            self._failures = 0
        self._save_projected()
        self._save_blob_shas()
        self._compact()

    def _write(self, file_id: str) -> None:
        # Taken first, and taken whatever happens below.  It says whether the
        # changes about to be projected include one made at this keyboard,
        # which is what decides whether this install writes a version for
        # them or waits to be told about somebody else's.
        authored = file_id in self._authored
        self._authored.discard(file_id)
        record = self.files.get(file_id)
        if record is not None and self.not_shared(str(record.get("path") or "")):
            # A record a member on an older NextTex sent for a path this
            # project does not share: the file here is this install's own.
            self.arrived.pop(file_id, None)
            return
        if record is not None and file_id in self.arrived:
            self._write_file(file_id, record)
            return
        text = self._body.get(file_id)
        if record is None or text is None or record.get("trashed"):
            return
        relative = record["path"]
        # The refusal is about the path, not about the file for ever. A
        # record naming `.git/hooks/pre-commit` will name it just as much
        # next time, which is why it is not retried; but `path` is a field
        # the other end can change, and while this was a set of ids a file
        # pointed somewhere ordinary afterwards stayed unwritable for the
        # life of the session.
        if self._refused.get(file_id) == relative:
            return
        self._refused.pop(file_id, None)
        content = str(text)
        if self.last_projected.get(file_id) == content:
            return

        # `resolve_for_write` rather than `resolve`, because this path was
        # proposed by whoever is on the other end of the connection.  Staying
        # inside the project was never the whole question: `.git/config` is
        # inside the project, and a `core.fsmonitor` entry in it is a command
        # that runs on the next `git status`, which this app performs after
        # every build.  `latexmkrc` inside the project is Perl.
        path = self.project.resolve_for_write(relative)
        previous = read_text(path)
        self._projecting.add(file_id)
        try:
            write_atomically(path, content)
            self.last_projected[file_id] = content
            self._note_projected(file_id, content)
            self._named[file_id] = relative
            session = self.session
            if session is not None:
                # The four things every write in this app has always done.
                # Skipping the first echoes; skipping the last two means the
                # page stops following a collaborator's typing, which is
                # most of the point of any of this.
                session.mark_written(path)
                if authored:
                    writer = None
                    sync_hub = getattr(session, "sync", None)
                    if sync_hub is not None and hasattr(sync_hub, "pop_writer"):
                        writer = sync_hub.pop_writer(file_id)
                    if writer and writer.get("kind") == "user" and writer.get("id"):
                        session.record_version(
                            path,
                            content,
                            previous=previous,
                            source=f"user:{writer['id']}",
                            peer=str(writer["id"]),
                            who=str(writer.get("name") or ""),
                        )
                    else:
                        session.record_version(path, content, previous=previous)
                else:
                    # Not ours to record.  Every install projects the merged
                    # document to its own disk, and recording that wrote a
                    # version stamped with *this* install -- so a
                    # collaborator's paragraph entered your history under
                    # your name, and was then offered back to them as your
                    # work.  Nothing deduplicated it, because both the
                    # moment and the author differed, so a shared file's log
                    # grew by roughly one wrongly attributed entry per edit
                    # per person.
                    #
                    # The person who typed it records it; everybody else
                    # receives that record through history sync, which is
                    # what history sync is for.  It also makes "this
                    # install's own records" a set that means something,
                    # which is what the whole per-author scheme rests on.
                    #
                    # The contents are kept even so.  It is the same sha
                    # their line will name, so their version opens here with
                    # no round trip, and an orphan goes to the collector
                    # like any other.
                    session.history.blobs.put(content.encode("utf-8"))
                session.note_edit(path, content, previous)
                session.schedule_compile()
        finally:
            self._projecting.discard(file_id)

    def _write_file(self, file_id: str, record) -> None:
        """Put a peer's binary file on disk, once, where its record says.

        The same fence the text path applies, applied again here because
        the path is a field the other end can change between the receipt
        and the flush; never over a file that is already there, since this
        install's copy is not the sender's to replace; and told to the
        session the way a text write is, so the tree draws the file and the
        history holds its bytes.
        """
        data = self.arrived.pop(file_id, None)
        if data is None or record.get("trashed") or record.get("kind") != "blob":
            return
        relative = record.get("path") or ""
        try:
            path = self.project.resolve_for_write(relative)
        except (PermissionError, OSError, ValueError):
            self._refused[file_id] = relative
            return
        if path.exists() and not self._empty_stand_in(relative, path, data):
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_atomically(path, data)
        except OSError:
            return
        self._named[file_id] = relative
        self.note_blob(file_id, hashlib.sha256(data).hexdigest())
        session = self.session
        if session is not None:
            session.mark_written(path)
            session.history.blobs.put(data)
            session.note_edit(path, data, None)
            session.schedule_compile()
            noted = getattr(session, "note_arrived", None)
            if noted is not None:
                noted(relative)

    def _empty_stand_in(self, relative: str, path: Path, data: bytes) -> bool:
        """Whether the file in the way is the empty one a text record left.

        A file that is not UTF-8 was once recorded as text, and a peer
        wrote it as an empty file; recorded again as bytes, it arrives
        here onto that empty file. Written over only when it is empty,
        nothing live holds it as text, and there are bytes to put there.
        """
        if not data:
            return False
        try:
            if path.stat().st_size != 0:
                return False
        except OSError:
            return False
        holder = self.file_id_for(relative)
        record = self.files.get(holder) if holder else None
        return record is None or record.get("kind") != "text"

    # --- shutting down ----------------------------------------------------

    def close(self) -> None:
        self.flush()
        self._closed = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self.listeners.clear()
        for doc, subscription in self._subscriptions:
            try:
                doc.unobserve(subscription)
            except Exception:
                pass
        self._subscriptions.clear()
