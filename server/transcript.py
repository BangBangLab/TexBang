"""The record of what was done to the document, kept on disk.

The model's own memory of a conversation survives a restart -- the SDK
resumes it by session id -- so if the panel did not, the agent would talk
about "the sentence I added earlier" into a window showing nothing.  Worse,
the transcript is the audit trail of what an assistant did to a doctoral
dissertation: every edit with its diff, every reverted edit, every command
that was allowed or refused.  That is not session state.

Streamed text is coalesced here rather than stored delta by delta: a turn
produces hundreds of fragments and one paragraph.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from pathlib import Path

from nexttex.conversation import NAME_CHARS, clean_name, title_from

# Enough to scroll back through a few weeks of work without the file
# growing without bound.
MAX_ITEMS = 4000

# How much of the file's end is read when the panel is rebuilt.  Every edit
# stores the whole file before and after, so a hundred edits to a chapter is
# ten megabytes -- and this used to read all of it, parse all of it, and
# then keep the last four thousand lines.
TAIL_BYTES = 4_000_000

# Above this the file is rewritten down to what `items()` would return.
# Checked on append, which is cheap: one stat.
COMPACT_ABOVE_BYTES = 24_000_000

# When the file is compacted, the newest edits keep their whole before and
# after, since they are the ones a writer might still undo; every older one
# keeps only its changed lines and this many lines of context either side.
KEEP_WHOLE_EDITS = 10
TRIM_CONTEXT = 3

# How many archived conversations a project keeps.  Deliberately generous,
# because these are the record of what an assistant did to somebody's
# dissertation and archiving renames rather than deletes on purpose.  But
# nothing removed one either, so a project that starts a new conversation
# every morning kept every morning it had ever had.
MAX_ARCHIVES = 50



def first_question(path: Path) -> str:
    """The first thing asked in a conversation's record, typed here or
    sent from claude.ai, or "" when it has none."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if item.get("kind") in ("user", "injected") and str(item.get("text") or "").strip():
                    return str(item.get("text", ""))[:120]
    except OSError:
        pass
    return ""


class TranscriptError(Exception):
    """The record could not be filed away, and still holds what it held.

    Distinct from `None`, which means there was nothing to file: the route
    has to tell "you have no conversation to clear" from "your conversation
    is still here and I could not move it", because only the second is a
    reason to refuse.
    """


def trimmed_edit(item: dict) -> dict:
    """An edit line cut down to the lines it changed.

    The lines `before` and `after` share at the top and at the bottom go,
    all but `TRIM_CONTEXT` of them, so the diff the panel draws is the same
    diff. `from_line` says how many lines went from the top, which "Show"
    adds back to land on the line in the file; an edit already cut adds to
    it. An undo of a cut edit is refused, as one is for any file changed
    since, because what is left is not the file."""
    before = str(item.get("before") or "").split("\n")
    after = str(item.get("after") or "").split("\n")
    shortest = min(len(before), len(after))
    top = 0
    while top < shortest and before[top] == after[top]:
        top += 1
    bottom = 0
    while bottom < shortest - top and before[-1 - bottom] == after[-1 - bottom]:
        bottom += 1
    cut_top = max(0, top - TRIM_CONTEXT)
    cut_bottom = max(0, bottom - TRIM_CONTEXT)
    if not cut_top and not cut_bottom:
        return item
    trimmed = dict(item)
    trimmed["before"] = "\n".join(before[cut_top:len(before) - cut_bottom])
    trimmed["after"] = "\n".join(after[cut_top:len(after) - cut_bottom])
    trimmed["from_line"] = int(item.get("from_line") or 0) + cut_top
    return trimmed


class Transcript:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._buffer: list[str] = []
        self._counter = 0
        self._appends = 0
        # Held for an append, and by a compaction for the moment it takes
        # what was appended meanwhile and puts the compacted file in place.
        self._lock = threading.Lock()
        self._compacting: threading.Thread | None = None
        # Bumped, under the lock, whenever the live file is moved away or
        # another put in its place, so a compaction that read the file
        # before does not put that conversation back over the new one.
        self._generation = 0

    # -- writing -----------------------------------------------------------
    def _append(self, item: dict) -> None:
        item.setdefault("at", time.time() * 1000)
        try:
            line = json.dumps(item, default=str) + "\n"
            with self._lock, self.path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except (OSError, TypeError, ValueError):
            # A tool argument that will not serialise must not cost the
            # record of everything after it; `default=str` handles almost
            # all of them, and the rest are dropped rather than fatal.
            return
        self._appends += 1
        if self._appends % 64 == 0:
            self._compact_if_large()

    def _compact_if_large(self) -> None:
        """Cut the file down when it passes `COMPACT_ABOVE_BYTES`, on a
        thread of its own, keeping the conversation.

        Every edit line holds the file before and after, so a day of edits
        to a 60 KB letter is 13 MB, and compaction used to keep only the
        last `TAIL_BYTES` of the file: on 29 November 2026 it cut a 24 MB
        transcript to its last 4 MB and the conversation of the day before,
        its question and every edit, went with it. This is the record of
        what an assistant did to somebody's document. So every line is
        kept, and the edits older than the newest `KEEP_WHOLE_EDITS`, all
        but the newest of each file, are cut to their changed lines by
        `trimmed_edit`, which is nearly all
        of their size. Only where that is not enough, weeks of one
        conversation or files created whole, do the oldest lines go, down
        to half the limit, so compaction always makes progress.

        Reading the whole file is a thread's work, not the event loop's.
        Appends go on meanwhile; the compaction takes what they wrote under
        the lock and replaces the file in the same breath.
        """
        try:
            if self.path.stat().st_size < COMPACT_ABOVE_BYTES:
                return
        except OSError:
            return
        if self._compacting is not None and self._compacting.is_alive():
            return
        self._compacting = threading.Thread(
            target=self._compact, name="nexttex-transcript-compact", daemon=True,
        )
        self._compacting.start()

    def wait_compacted(self, timeout: float | None = None) -> None:
        """For a caller that needs the file as compaction leaves it: the
        one running ends, and one more runs if the appends made while it
        ran, when no second could start, have taken the file over again."""
        for _ in range(2):
            running = self._compacting
            if running is not None:
                running.join(timeout)
            self._compact_if_large()
        running = self._compacting
        if running is not None:
            running.join(timeout)

    def _compact(self) -> None:
        temp = self.path.with_name(self.path.name + ".tmp")
        generation = self._generation
        try:
            with self.path.open("rb") as handle:
                lines = handle.read().split(b"\n")
            # A line still being written has no newline yet; it is taken
            # with the appends below, not here.
            head = lines[:-1]
            taken = sum(len(line) + 1 for line in head)
            edits: list[tuple[int, dict]] = []
            for n, line in enumerate(head):
                if b'"kind": "edit"' not in line:
                    continue
                try:
                    item = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if item.get("kind") == "edit":
                    edits.append((n, item))
            # The newest few whole, and the newest of each file, which is
            # the only one an undo could still accept.
            whole = {n for n, _ in edits[-KEEP_WHOLE_EDITS:]} if KEEP_WHOLE_EDITS else set()
            whole |= {n for n, item in {item.get("path"): (n, item) for n, item in edits}.values()}
            for n, item in edits:
                if n not in whole:
                    head[n] = json.dumps(trimmed_edit(item), default=str).encode("utf-8")
            size = sum(len(line) + 1 for line in head)
            if size >= COMPACT_ABOVE_BYTES * 3 // 4:
                # Not enough, which weeks of one conversation can be: the
                # oldest lines go until half the limit is left, so the next
                # compaction is a long way off.
                start = 0
                while start < len(head) and size > COMPACT_ABOVE_BYTES // 2:
                    size -= len(head[start]) + 1
                    start += 1
                head = head[start:]
            with temp.open("wb") as out:
                out.write(b"".join(line + b"\n" for line in head))
            with self._lock:
                if generation != self._generation:
                    # The conversation was filed away, or another restored,
                    # while this read it: what was read is not the live
                    # file any more, and putting it back would bring the
                    # old conversation over the new one.
                    temp.unlink(missing_ok=True)
                    return
                with self.path.open("rb") as handle, temp.open("ab") as out:
                    handle.seek(taken)
                    out.write(handle.read())
                temp.replace(self.path)
        except OSError:
            temp.unlink(missing_ok=True)

    def archive(self, meta: dict | None = None) -> str | None:
        """Set this conversation aside and start an empty one.

        `meta` is what continuing it later needs: the agent's account of
        the conversation (the Claude session's id, or the OpenAI
        provider's message list), its name and the provider. It goes in a
        sidecar beside the archive, `<archive>.meta.json`, written before
        the rename so an archive never exists without the sidecar it was
        given; one that fails to write costs the continue, not the
        conversation, which then continues from its record.

        Renamed rather than deleted.  The transcript is the record of what
        an assistant did to somebody's dissertation -- every edit with its
        diff, every command allowed or refused -- and starting a new
        conversation is not a reason to lose it.

        The buffer is flushed into the outgoing file first, so a half-
        streamed paragraph ends up in the conversation it belongs to rather
        than at the top of the new one.
        """
        self._flush_text()
        if not self.path.exists():
            self._buffer.clear()
            self._counter = 0
            self._appends = 0
            return None
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = self.path.with_name(f"transcript-{stamp}.jsonl")
        attempt = 2
        while target.exists():
            target = self.path.with_name(f"transcript-{stamp}-{attempt}.jsonl")
            attempt += 1
        # The rename first, and the in-memory record cleared only once it
        # has worked. It was the other way round, so a rename that failed
        # left the file where it was and the counters at zero: the panel
        # showed an empty conversation, the route reported success, and the
        # next thing said was appended to the end of the old file. `None`
        # meant both "there was nothing to file away" and "it would not go",
        # which the caller could not tell apart either.
        if meta:
            self._write_meta(target, meta)
        try:
            with self._lock:
                self.path.rename(target)
                self._generation += 1
        except OSError as failure:
            self._meta_path(target).unlink(missing_ok=True)
            raise TranscriptError(str(failure)) from failure
        self._buffer.clear()
        self._counter = 0
        self._appends = 0
        self._prune_archives()
        # The next append recreates the file, and `_tail` already copes with
        # it not being there in the meantime.
        return target.name

    #: What an archive is called. The same shape `archive()` writes, so a
    #: name that does not match is not one of ours and is never opened.
    ARCHIVE_NAME = re.compile(r"^transcript-\d{8}-\d{6}(?:-\d+)?\.jsonl$")

    def archives(self) -> list[dict]:
        """The conversations filed away, newest first, each with a title.

        "New conversation" filed the old one under a timestamp and the
        server returned the name it used, and nothing listed them, so a
        past conversation was reachable only by finding the file. Newest
        first by name, because the name carries the time the archive was
        made and the modification time does not survive copying a project
        between machines. The title is the first thing the writer asked,
        since fifty timestamps is not a list anybody can choose from.
        """
        found: list[dict] = []
        try:
            names = sorted(
                (old for old in self.path.parent.glob("transcript-*.jsonl")
                 if self.ARCHIVE_NAME.match(old.name)),
                key=lambda old: self._order_of(old.name), reverse=True,
            )
        except OSError:
            return found
        for old in names:
            try:
                size = old.stat().st_size
            except OSError:
                continue
            title = first_question(old)
            meta = self._read_meta(old)
            named = clean_name(meta.get("name") or "")
            found.append({
                "name": old.name,
                # The writer's name for it, or one made from its first
                # question; `title` stays the question itself.
                "conversation": named or title_from(title),
                "named": bool(named),
                "title": title,
                "size": size,
                "stamp": self._stamp_of(old.name),
                # Whether its memory can come back with it, as far as
                # NextTex knows: Claude Code may since have deleted the
                # session, which only the CLI can say.
                "resumable": bool(meta.get("session_id") or meta.get("messages")),
            })
        return found

    # -- the sidecar: what continuing a conversation needs -----------------
    @staticmethod
    def _meta_path(archive: Path) -> Path:
        return archive.with_name(archive.name[: -len(".jsonl")] + ".meta.json")

    def _write_meta(self, archive: Path, meta: dict) -> None:
        target = self._meta_path(archive)
        temp = target.with_name(target.name + ".tmp")
        try:
            temp.write_text(json.dumps(meta, default=str), encoding="utf-8")
            temp.replace(target)
        except (OSError, TypeError, ValueError):
            temp.unlink(missing_ok=True)

    def _read_meta(self, archive: Path) -> dict:
        try:
            meta = json.loads(self._meta_path(archive).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return meta if isinstance(meta, dict) else {}

    def _archive_path(self, name: str) -> Path | None:
        """The archive a route names, or None. The name is matched against
        the shape `archive()` writes before anything is opened, so a route
        cannot be pointed at another file."""
        if not self.ARCHIVE_NAME.match(name):
            return None
        target = self.path.with_name(name)
        return target if target.is_file() else None

    def rename_archive(self, name: str, new_name: str) -> str | None:
        """Give a past conversation a name; an empty one goes back to the
        name made from its first question. None if there is no such
        archive."""
        target = self._archive_path(name)
        if target is None:
            return None
        meta = self._read_meta(target)
        meta["name"] = clean_name(new_name)[:NAME_CHARS]
        self._write_meta(target, meta)
        return meta["name"]

    def delete_archive(self, name: str) -> bool:
        """Delete NextTex's record of a past conversation and its sidecar.

        Only NextTex's: Claude Code keeps its own copy of the session
        under the home folder until it clears it, and that is the CLI's.
        """
        target = self._archive_path(name)
        if target is None:
            return False
        try:
            target.unlink()
        except OSError as failure:
            raise TranscriptError(str(failure)) from failure
        self._meta_path(target).unlink(missing_ok=True)
        return True

    def restore(self, name: str) -> dict | None:
        """Make a past conversation the live one again, and return its
        sidecar, or None if there is no such archive.

        The live conversation must already have been filed away, which the
        route does first: this refuses rather than overwrite it. The file is
        moved, not copied, so one conversation is never in two places, and
        the in-memory buffer and counters start again, as `archive()` leaves
        them, since every id the file carries is unique on its own.
        """
        target = self._archive_path(name)
        if target is None:
            return None
        self._flush_text()
        if self.path.exists():
            raise TranscriptError("the live conversation has not been filed away")
        meta = self._read_meta(target)
        if not clean_name(meta.get("name") or "") and not clean_name(meta.get("auto") or ""):
            # An archive from before conversations were named, or one whose
            # sidecar was lost: the name the list shows for it is the one
            # it continues under, so claude.ai says what it is about.
            meta["auto"] = title_from(first_question(target))
        try:
            with self._lock:
                target.rename(self.path)
                self._generation += 1
        except OSError as failure:
            raise TranscriptError(str(failure)) from failure
        self._meta_path(target).unlink(missing_ok=True)
        self._buffer.clear()
        self._counter = 0
        self._appends = 0
        return meta

    def write_record(self, target: Path, limit: int = 400_000) -> Path | None:
        """The live conversation as plain text a model can read, or None
        when there is nothing in it.

        For a conversation whose session Claude Code no longer has: the
        fresh session is pointed at this file rather than handed the
        transcript in its first message, which can be megabytes, the way an
        attachment goes on disk and the question carries its path. What was
        said, a line per tool call and per edit; the most recent part when
        it is longer than `limit` characters, since the end is what a
        continuation needs.
        """
        lines: list[str] = []
        for item in self.items():
            kind = item.get("kind")
            if kind == "user":
                lines.append(f"## The writer\n\n{item.get('text', '')}\n")
            elif kind == "claude":
                lines.append(f"## Claude\n\n{item.get('text', '')}\n")
            elif kind == "tool":
                lines.append(f"- Tool call: {item.get('name', '')}")
            elif kind == "edit":
                state = " (later undone)" if item.get("state") == "reverted" else ""
                lines.append(f"- Edited {item.get('path', '')}{state}")
            elif kind == "notice" and item.get("text"):
                lines.append(f"- {item['text']}")
        if not lines:
            return None
        text = "\n".join(lines)
        if len(text) > limit:
            text = "[The start of the conversation is left out.]\n\n" + text[-limit:]
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                "# The record of an earlier conversation in this project\n\n" + text + "\n",
                encoding="utf-8",
            )
        except OSError:
            return None
        return target

    @staticmethod
    def _order_of(name: str) -> tuple[str, int]:
        """When an archive was filed, for sorting. Not the bare name: the
        second archive of one second is `-2.jsonl`, and a hyphen sorts
        before the full stop, so by name the newer of the two came first
        and was the one pruned."""
        parts = name[len("transcript-"):].removesuffix(".jsonl").split("-")
        attempt = parts[2] if len(parts) > 2 else "1"
        return ("-".join(parts[:2]), int(attempt) if attempt.isdigit() else 1)

    @staticmethod
    def _stamp_of(name: str) -> str:
        """The timestamp in an archive's name, as ISO-ish text the panel
        can show without parsing it a second time."""
        digits = name[len("transcript-"):len("transcript-") + 15]
        return (f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]} "
                f"{digits[9:11]}:{digits[11:13]}:{digits[13:15]}")

    def archived(self, name: str) -> list[dict] | None:
        """One filed-away conversation's items, or None if there is no
        such archive. Read through the same tail the live transcript uses,
        so a very long past conversation shows its end."""
        target = self._archive_path(name)
        if target is None:
            return None
        return Transcript(target).items()

    def _prune_archives(self) -> None:
        """Keep the most recent archived conversations and no more.

        Sorted by name rather than by modification time, because the name
        carries the timestamp the archive was made at and the modification
        time does not survive copying a project from one machine to another.
        """
        try:
            archives = sorted(
                self.path.parent.glob("transcript-*.jsonl"),
                key=lambda old: self._order_of(old.name),
            )
        except OSError:
            return
        for old in archives[:-MAX_ARCHIVES]:
            try:
                old.unlink()
            except OSError:
                continue
            self._meta_path(old).unlink(missing_ok=True)

    def _flush_text(self) -> None:
        if not self._buffer:
            return
        text = "".join(self._buffer)
        self._buffer.clear()
        if text.strip():
            self._append({"kind": "claude", "text": text})

    def record(self, event: dict) -> dict:
        """Note one event, and hand it back (possibly with an id added)."""
        kind = event.get("type")

        if kind == "turn_start":
            self._flush_text()
            origin = event.get("origin")
            if isinstance(origin, dict):
                # A turn the CLI began on its own, for a message from
                # another session or a notice: a line of its own kind, so
                # the replay draws where it came from rather than an empty
                # question.
                self._injected_count = getattr(self, "_injected_count", 0) + 1
                self._last_injected = f"injected-{time.time_ns()}-{self._injected_count}"
                self._append({
                    "kind": "injected",
                    "id": self._last_injected,
                    "origin": str(origin.get("kind", "")),
                    "label": str(origin.get("label", "")),
                    "name": str(origin.get("name", "")),
                    "text": str(origin.get("text", "")),
                })
            else:
                user_row = {"kind": "user", "text": event.get("prompt", "")}
                if event.get("askedBy"):
                    user_row["askedBy"] = str(event["askedBy"])
                if event.get("askedById"):
                    user_row["askedById"] = str(event["askedById"])
                self._append(user_row)
        elif kind == "turn_origin":
            # Where that turn came from, which the CLI says only at its end:
            # a line that patches the injected one, as a decision patches
            # its card.
            origin = event.get("origin") or {}
            target = getattr(self, "_last_injected", "")
            if target and isinstance(origin, dict):
                self._append({
                    "kind": "injected_origin", "id": target,
                    "origin": str(origin.get("kind", "")),
                    "label": str(origin.get("label", "")),
                    "name": str(origin.get("name", "")),
                    "text": str(origin.get("text", "")),
                })
        elif kind == "text":
            self._buffer.append(event.get("text", ""))
        elif kind == "text_end":
            self._flush_text()
        elif kind == "compacted":
            # The CLI summarized the conversation: a line the writer is
            # told about, since what the agent remembers word for word
            # changed under them. How full it was after is known only at
            # the turn's end, and patches the line then.
            self._flush_text()
            self._compacted = f"compacted-{time.time_ns()}"
            self._append({
                "kind": "compacted", "id": self._compacted,
                "beforePercent": event.get("beforePercent"),
                "beforeTokens": event.get("beforeTokens"),
            })
        elif kind == "page":
            # A page the agent published: a chip in the turn that made it.
            self._flush_text()
            self._append({"kind": "page", "name": event.get("name", "")})
        elif kind == "refused":
            # A call a turn from outside NextTex wanted and this project's
            # position would have asked about. Nobody was asked; it is kept
            # as what happened, beside the cards that were.
            self._flush_text()
            self._append({
                "kind": "refused",
                "tool": event.get("tool", ""),
                "toolId": event.get("toolId", ""),
                "headline": event.get("headline", ""),
                "detail": event.get("detail", ""),
            })
        elif kind == "done":
            self._flush_text()
            target = getattr(self, "_compacted", "")
            context = event.get("context") or {}
            if target and context.get("percentage") is not None:
                self._append({
                    "kind": "compacted_after", "id": target,
                    "afterPercent": context.get("percentage"),
                })
            self._compacted = ""
            # A full stop, so the replay does not have to guess. It guessed
            # from the shape of the last row, which is a heuristic that is
            # wrong in both directions: a turn that really did end on a
            # tool call, which is what a turn whose last act was an edit
            # looks like, came back marked interrupted, and a turn cut off
            # mid-sentence came back looking finished, because a partial
            # `claude` message is still a `claude` message.
            self._append({"kind": "turn_end"})
        elif kind == "tool_use":
            # The turn's plan is not part of the record of what was done to
            # the document, and recording it made that plain the hard way:
            # the panel draws it live from the same event and the transcript
            # replayed it as a tool row called `TodoWrite`, so a reload
            # turned the one readable thing about a long turn into protocol
            # noise. A rehearsal is not an action.
            if event.get("name") == "TodoWrite":
                return event
            self._flush_text()
            self._append({
                "kind": "tool",
                "id": event.get("id", ""),
                "name": event.get("name", ""),
                "input": event.get("input") or {},
            })
        elif kind == "edit":
            self._counter += 1
            # Unique across restarts, not just within one process: an undo
            # recorded against an id has to still mean this edit tomorrow.
            event["id"] = (
                event.get("id")
                or f"edit-{int(time.time() * 1000)}-{secrets.token_hex(3)}"
            )
            self._append({
                "kind": "edit",
                "id": event["id"],
                "path": event.get("path", ""),
                "before": event.get("before", ""),
                "after": event.get("after", ""),
            })
        elif kind == "permission":
            self._flush_text()
            self._append({
                "kind": "permission",
                "id": event.get("id", ""),
                "tool": event.get("tool", ""),
                "rule": event.get("rule", ""),
                # Which tool row this card belongs to. Kept in the record
                # as well as on the wire, because the panel is rebuilt from
                # the record on every reload and the pairing has to survive
                # that: without it the replay drew the command twice and
                # said "Ran" above a call that was denied.
                "toolId": event.get("toolId", ""),
                "headline": event.get("headline", ""),
                "detail": event.get("detail", ""),
                "consequence": event.get("consequence", ""),
                # Kept, and it was not.  This is the sentence saying which
                # rule put the card up, and the panel reads it back on
                # every reload, so a card was right until the writer
                # refreshed and silently reasonless afterwards.  It is the
                # one line on the card that distinguishes a gate the writer
                # chose from one they did not.
                "reason": event.get("reason", ""),
                # A card that arrives already answered carries its answer,
                # and this dropped it, which was the worst thing in the
                # record rather than the smallest.
                #
                # A decision normally arrives later, through
                # `note_decision`, when the browser answers.  Nobody
                # answers an automatic approval or a remembered rule, so
                # nothing ever wrote one down: the replay then found a card
                # with no decision, and it marks those as refused, on the
                # correct reasoning that a card still open when the window
                # closed can never be answered now.  So every action the
                # agent had taken without being asked came back after a
                # reload reading `Denied`.
                #
                # That is not a cosmetic bug. The whole case for the
                # positions that put up no cards is that the transcript is
                # the account of what was done, and the account was saying
                # the writer refused things that had actually happened.
                **({"decision": event["decision"]} if event.get("decision") else {}),
            })
        elif kind == "tool_done":
            # An amendment to the row already written, not a row of its
            # own: `items()` folds this onto the call it names, the way it
            # already does for a decision and a revert, so a duration
            # survives a reload without the transcript growing a second
            # entry per tool call.  Nothing is written for a call whose
            # duration is unknown, which is one whose start this process
            # never saw.
            if event.get("id") and event.get("ms") is not None:
                self._append({
                    "kind": "tool_ms",
                    "id": event["id"],
                    "ms": event["ms"],
                    "ok": bool(event.get("ok", True)),
                })
        elif kind in {"error", "notice"}:
            self._flush_text()
            # Two events, one item, and the tone is what tells them apart.
            # A `notice` is news and an `error` is a failure: the ten
            # minute permission timeout emits the first, saying NextTex
            # said no on the writer's behalf, and it used to reach neither
            # the transcript nor the panel, so a silent deny left no trace
            # anywhere.  Absent tone reads as "error", because every notice
            # written before this line existed came from an error.
            self._append({
                "kind": "notice",
                "text": event.get("message", ""),
                # `continued` is the line that says a past conversation
                # became the live one, drawn as a quiet line of its own.
                "tone": "error" if kind == "error"
                else "continued" if event.get("tone") == "continued" else "plain",
            })
        return event

    def note_decision(self, request_id: str, decision: str, *, decided_by: str = "") -> None:
        entry: dict = {"kind": "decision", "id": request_id, "decision": decision}
        if decided_by:
            entry["decidedBy"] = decided_by
        self._append(entry)

    def note_revert(self, edit_id: str, state: str) -> None:
        self._append({"kind": "edit_state", "id": edit_id, "state": state})

    # -- reading -----------------------------------------------------------
    def _tail(self) -> list[str]:
        """The end of the file, without reading the beginning of it."""
        try:
            with self.path.open("rb") as handle:
                handle.seek(0, 2)
                size = handle.tell()
                handle.seek(max(0, size - TAIL_BYTES))
                data = handle.read()
        except OSError:
            return []
        text = data.decode("utf-8", errors="replace")
        lines = text.splitlines()
        # The first line is a fragment unless the read started at the top.
        if size > TAIL_BYTES and lines:
            lines = lines[1:]
        return lines

    def items(self) -> list[dict]:
        """The transcript, with decisions and reverts already applied."""
        lines = self._tail()

        items: list[dict] = []
        index: dict[str, dict] = {}
        for line in lines[-MAX_ITEMS * 2:]:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = item.get("kind")
            if kind == "decision":
                target = index.get(item.get("id", ""))
                if target:
                    target["decision"] = item.get("decision")
                    if item.get("decidedBy"):
                        target["decidedBy"] = item.get("decidedBy")
                continue
            if kind == "injected_origin":
                target = index.get(item.get("id", ""))
                if target:
                    for key in ("origin", "label", "name", "text"):
                        target[key] = item.get(key, target.get(key))
                continue
            if kind == "compacted_after":
                target = index.get(item.get("id", ""))
                if target:
                    target["afterPercent"] = item.get("afterPercent")
                continue
            if kind == "edit_state":
                target = index.get(item.get("id", ""))
                if target:
                    target["state"] = item.get("state")
                continue
            if kind == "tool_ms":
                target = index.get(item.get("id", ""))
                if target:
                    target["ms"] = item.get("ms")
                    target["ok"] = item.get("ok", True)
                continue
            items.append(item)
            if item.get("id"):
                index[item["id"]] = item
        # What the turn has said so far, which is held here until its words
        # end and written then, whole. Left out, a window reloaded while an
        # answer streamed came back with the question alone and called the
        # answer interrupted by a restart. Marked live so the page carries
        # on into it rather than starting a second message.
        if self._buffer and "".join(self._buffer).strip():
            items.append({"kind": "claude", "text": "".join(self._buffer), "live": True})
        return items[-MAX_ITEMS:]
