"""A collaborator's deletion that cannot be followed here is said once and
left, not retried on every flush.

With more than `FOLLOW_INLINE` such files, every flush handed them to
`_follow_later`, which failed them and then asked for another flush in
any case, which found them again: a flush and a pass over every record
seven times a second, for as long as the server ran. Two servers held a
core for over thirty hours while idle in November 2026 with the event
loop 300 to 400 ms late every second, which is that loop over a project
of a few thousand records.
"""

import asyncio
import logging

import pytest

from .conftest import Peer, join_up, until


@pytest.mark.asyncio
async def test_a_batch_that_cannot_be_trashed_does_not_keep_the_store_flushing(
    tmp_path, monkeypatch, caplog,
):
    files = {"main.tex": "Main.\n"}
    files.update({f"calc/run{n:03}.out": f"Run {n}.\n" for n in range(20)})
    alice = Peer(tmp_path / "alice", files).be("a" * 64)
    bob = Peer(tmp_path / "bob", {}).be("b" * 64)
    alice.history.bind(alice.store.key_for, alice.store.records())
    bob.history.bind(bob.store.key_for, bob.store.records())
    await join_up(alice, bob)
    gone = [p for p in files if p.startswith("calc/")]
    assert await until(
        lambda: all((bob.project.root / p).exists() for p in gone), 15.0
    ), "the join never delivered the folder"
    bob.store.flush()

    def read_only(target, **kwargs):
        raise OSError("read-only file system")

    monkeypatch.setattr(bob.trash, "delete", read_only)
    caplog.set_level(logging.WARNING, logger="server.collab.store")
    entry = alice.trash.delete(alice.project.root / "calc")
    for file in entry.files:
        alice.store.note_gone(file.path)
    alice.store.flush()
    assert await until(
        lambda: all(
            bob.store.files[fid].get("trashed")
            for fid in [bob.store.file_id_for(p) or "" for p in gone] if fid
        ) or not any(bob.store.file_id_for(p) for p in gone),
        15.0,
    ), "the deletion never reached bob"
    await asyncio.sleep(2.0)

    flushes = 0
    real = type(bob.store).flush

    def counted(self, *args, **kwargs):
        nonlocal flushes
        flushes += 1
        return real(self, *args, **kwargs)

    monkeypatch.setattr(type(bob.store), "flush", counted)
    await asyncio.sleep(1.5)
    monkeypatch.setattr(type(bob.store), "flush", real)

    assert flushes == 0, f"{flushes} flushes in 1.5 s with nothing to do"
    # Every file is still there, since it could not be moved, and each was
    # said once.
    assert all((bob.project.root / p).exists() for p in gone)
    said = [r.getMessage() for r in caplog.records if "could not follow a deletion" in r.getMessage()]
    assert len(said) == len(gone), said
    await alice.close()
    await bob.close()
