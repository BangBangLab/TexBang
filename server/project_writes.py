"""One mutation boundary shared by Git, browser file operations and live edits."""

import asyncio
from weakref import WeakValueDictionary

MAX_TEXT_BYTES = 10 * 1024 * 1024

_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def project_write_lock(project_id: str) -> asyncio.Lock:
    lock = _locks.get(project_id)
    if lock is None:
        lock = _locks[project_id] = asyncio.Lock()
    return lock


async def file_mutation(project_id: str):
    async with project_write_lock(project_id):
        yield
