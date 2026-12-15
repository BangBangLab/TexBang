"""Reference-counted per-key asyncio lock pool shared by harness managers."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Generic, TypeVar

_LockKey = TypeVar("_LockKey")


class KeyedLockPool(Generic[_LockKey]):
    """Reference-counted per-key `asyncio.Lock` pool that reclaims idle entries."""

    def __init__(self) -> None:
        self._locks: dict[_LockKey, asyncio.Lock] = {}
        self._refs: dict[_LockKey, int] = {}

    @contextlib.asynccontextmanager
    async def hold(self, key: _LockKey):
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        self._refs[key] = self._refs.get(key, 0) + 1
        try:
            async with lock:
                yield
        finally:
            remaining = self._refs.get(key, 1) - 1
            if remaining <= 0:
                self._refs.pop(key, None)
                self._locks.pop(key, None)
            else:
                self._refs[key] = remaining
