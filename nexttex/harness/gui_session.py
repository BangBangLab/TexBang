"""A long-lived stdio agent. A browser attachment owns only its subscription."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Awaitable, Callable

from nexttex.proctree import terminate_tree
from .gui_messages import Event, GuiTranscript, field, read_prompt
from .gui_protocol import Batch, GuiProtocol, make_protocol
from .history import Conversation, ConversationSlot, STORED_EVENTS
from .sandbox_exec import PreparedHarnessExec

_QUEUE_SIZE = 256
_MAX_CLIENTS = 4
_MAX_FRAME = 512 * 1024
_INIT_TIMEOUT = 60
Subscriber = asyncio.Queue[Event | None]


def _encode(message: Event) -> bytes:
    return (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


async def _terminate(process: asyncio.subprocess.Process) -> None:
    """Reap the whole tree and finish pipe callbacks on their owning loop."""
    if process.stdin:
        process.stdin.close()

    async def discard_output() -> None:
        if process.stdout:
            while await process.stdout.read(64 * 1024):
                pass

    # Process.wait() can block on a full stdout pipe after its reader stops.
    drain = asyncio.create_task(discard_output())
    try:
        await terminate_tree(process, graceful_timeout=1)
        with contextlib.suppress(asyncio.TimeoutError, OSError):
            await asyncio.wait_for(drain, timeout=1)
    finally:
        drain.cancel()
        await asyncio.gather(drain, return_exceptions=True)


class ManagedGuiSession:
    """One private process, parser and replay for a registered agent window."""

    def __init__(
        self, *, user_scope: str, project_id: str, window_id: str,
        harness_id: str, config_fingerprint: str, prepared: PreparedHarnessExec,
        state_dir: Path, model: str, clock: Callable[[], float],
        slot: ConversationSlot | None = None,
        prepare: Callable[[Conversation], Awaitable[PreparedHarnessExec]] | None = None,
    ):
        self.key = (user_scope, project_id, window_id)
        self.user_scope, self.project_id, self.window_id = self.key
        self.harness_id = harness_id
        self.config_fingerprint = config_fingerprint
        self.prepared = prepared
        self.root = Path(prepared.cwd)
        self.state = state_dir
        self._clock = clock
        self.last_active = clock()
        self._initial_model = model
        self._slot = slot
        self._prepare = prepare
        self._unsaved: list[Event] = []
        self._last_save = clock()
        self._clients: list[Subscriber] = []
        self._lock = asyncio.Lock()
        self._closed = False
        self._reader: asyncio.Task[None] | None = None
        self._finished = False
        self.process: asyncio.subprocess.Process | None = None
        self.protocol: GuiProtocol
        self.transcript = GuiTranscript()

    def alive(self) -> bool:
        return (
            not self._closed and not self._finished
            and self.process is not None and self.process.returncode is None
        )

    def touch(self) -> None:
        self.last_active = self._clock()

    async def start(self, *, mode: str = "auto") -> None:
        self._finished = False
        chat = self._slot.current if self._slot else None
        self.protocol = make_protocol(
            self.harness_id, self.root, model=(chat and chat.model) or self._initial_model,
            resume_id=chat.resume_id if chat else "",
        )
        self.protocol.mode = chat.mode if chat else mode
        if chat:
            self.protocol.effort = chat.effort
            if chat.title:
                events, _ = await asyncio.to_thread(chat.history.page, chat.id)
                for event in events:
                    self.transcript.append(event)
        self.process = await asyncio.create_subprocess_exec(
            *self.prepared.argv, cwd=self.prepared.cwd, env=self.prepared.env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            # Diagnostic output may contain auth URLs, headers and private paths.
            stderr=asyncio.subprocess.DEVNULL, start_new_session=os.name == "posix",
            limit=16 * 1024 * 1024,
        )
        await self._apply(self.protocol.start())
        self._reader = asyncio.create_task(self._read())

    def _snapshot(self) -> Event:
        return {
            **self.protocol.model_event(), "type": "snapshot", "provider": self.harness_id,
            "ready": self.protocol.ready, "busy": self.protocol.busy,
            "commands": self.transcript.commands, "events": self.transcript.replay(),
        }

    def _emit(self, event: Event) -> None:
        if event["type"] == "session":
            return
        if "sessionId" in event:
            event = {k: v for k, v in event.items() if k != "sessionId"}
        self.touch()
        self.transcript.append(event)
        for client in self._clients:
            if client.full():
                # Slow clients converge on the current view without stalling stdout.
                while not client.empty():
                    client.get_nowait()
                client.put_nowait(self._snapshot())
            else:
                client.put_nowait(event)

    async def _save(self, events: list[Event], *, force: bool = False) -> None:
        if not self._slot:
            return
        chat = self._slot.current
        for event in events:
            kind = event["type"]
            if kind in ("session", "ready") and (native_id := event.get("sessionId")):
                chat.accept_native_id(native_id)
            if kind in ("models", "ready") and not self.protocol.switching:
                chat.mode, chat.model, chat.effort = self.protocol.mode, self.protocol.model, self.protocol.effort
            if kind in STORED_EVENTS:
                if kind == "text" and self._unsaved and self._unsaved[-1]["type"] == "text":
                    last = self._unsaved[-1]["text"]
                    if len(last) + len(event["text"]) <= 16_384:
                        self._unsaved[-1] = {"type": "text", "text": last + event["text"]}
                        continue
                self._unsaved.append(event)
            if kind in ("user", "done", "session", "models"):
                force = True
        if force or (self._unsaved and (len(self._unsaved) >= 64 or self._clock() - self._last_save >= 1)):
            try:
                await asyncio.to_thread(chat.save, self._unsaved)
            except sqlite3.Error as exc:
                raise OSError("Could not save the conversation.") from exc
            self._unsaved.clear()
            self._last_save = self._clock()

    async def _apply(self, batch: Batch) -> None:
        await self._save(batch.events)
        for event in batch.events:
            self._emit(event)
        for raw in batch.send:
            if not self.alive() or not self.process or not self.process.stdin:
                raise BrokenPipeError
            payload = await asyncio.to_thread(_encode, raw)
            self.process.stdin.write(payload)
            await asyncio.wait_for(self.process.stdin.drain(), timeout=20)

    async def _read(self) -> None:
        assert self.process and self.process.stdout
        stream = self.process.stdout
        deadline = self._clock() + _INIT_TIMEOUT
        message = "The agent stopped. Check its configuration or open the terminal."
        try:
            while True:
                if self.protocol.ready:
                    raw = await stream.readline()
                else:
                    raw = await asyncio.wait_for(stream.readline(), max(0, deadline - self._clock()))
                if not raw:
                    break
                if not raw.strip():
                    continue
                data = json.loads(raw)
                if isinstance(data, dict):
                    async with self._lock:
                        batch = self.protocol.receive(data)
                        if not self.protocol.ready and any(e["type"] == "error" for e in batch.events):
                            message = "Could not initialize the agent. Check its configuration and CLI version."
                            break
                        await self._apply(batch)
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            message = "The agent did not respond in time. Check its connection and retry."
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError, OSError):
            message = "The agent returned an invalid response. Check its CLI version and retry."
        if not self._closed:
            self._finished = True
            self.protocol.ready = False
            try:
                await self._apply(self.protocol.fail(message))
            except OSError:
                self._emit({"type": "error", "message": "Could not save the conversation."})
            finally:
                self._disconnect()
                try:
                    await _terminate(self.process)
                finally:
                    self.prepared.cleanup()

    def _disconnect(self, *, discard: bool = False) -> None:
        for queue in self._clients:
            if discard or queue.full():
                while not queue.empty():
                    queue.get_nowait()
                if not discard:
                    queue.put_nowait(self._snapshot())
            queue.put_nowait(None)

    async def _handle(self, command: Event) -> None:
        kind = field(command, "type")
        async with self._lock:
            if self._closed:
                return
            if not self.alive():
                raise BrokenPipeError
            if kind == "new":
                if self.protocol.busy or self.protocol.switching:
                    raise ValueError("Stop the current turn first.")
                if self._slot:
                    assert self._prepare
                    old = self._slot.current
                    fresh = old.history.new(old.provider)
                    fresh.mode = self.protocol.mode
                    fresh.model = self.protocol.model
                    fresh.effort = self.protocol.effort
                    prepared = await self._prepare(fresh)
                    await self._stop_process()
                    self.prepared.cleanup()
                    self.prepared = prepared
                    self._slot.current = fresh
                else:
                    await self._stop_process()
                self.transcript = GuiTranscript()
                self._emit({"type": "reset"})
                # A fresh chat keeps the explicit approval choice.
                await self.start(mode=self.protocol.mode)
                return
            if kind == "prompt":
                model = field(command, "model")
                if self.protocol.busy or self.protocol.switching or not self.protocol.ready:
                    raise ValueError("Wait for the current operation to finish.")
                user, text, images = await asyncio.to_thread(read_prompt, command, self.root, self.state)
                batch = self.protocol.prompt(text, images, model=model)
                batch.events[:0] = [user, {"type": "started"}]
            elif kind == "cancel":
                batch = self.protocol.cancel()
            elif kind in ("mode", "model", "effort"):
                batch = self.protocol.configure(kind, field(command, kind))
                if self.protocol.switching:
                    self._emit(self.protocol.model_event())
            elif kind == "answer":
                answers = command.get("answers", {})
                if not isinstance(answers, dict) or len(answers) > 128:
                    raise ValueError("Invalid answer.")
                for name in answers:
                    field(answers, name, 64_000)
                batch = self.protocol.respond(field(command, "id"), field(command, "value"), answers)
            else:
                raise ValueError("Unknown agent action.")
            self.touch()
            await self._apply(batch)

    async def attach_websocket(self, websocket: Any) -> None:
        await websocket.accept()
        if self._closed or len(self._clients) >= _MAX_CLIENTS:
            await websocket.close(code=1008)
            return
        queue: Subscriber = asyncio.Queue(_QUEUE_SIZE)
        self._clients.append(queue)
        self.touch()
        queue.put_nowait(self._snapshot())
        if self._finished:
            queue.put_nowait(None)

        async def send() -> None:
            while (event := await queue.get()) is not None:
                await websocket.send_json(event)
            await websocket.close(code=1000 if self._closed else 1011)

        async def receive() -> None:
            while True:
                frame = await websocket.receive()
                if frame["type"] == "websocket.disconnect":
                    return
                raw = frame.get("text")
                if not isinstance(raw, str) or len(raw) > _MAX_FRAME:
                    await websocket.close(code=1008)
                    return
                try:
                    data = json.loads(raw)
                    if not isinstance(data, dict):
                        raise ValueError("Expected an agent action.")
                    # Finishing a pipe write belongs to the session even if
                    # this subscriber disconnects while an image is encoding.
                    action = asyncio.create_task(self._handle(data))
                    try:
                        await asyncio.shield(action)
                    except asyncio.CancelledError:
                        await asyncio.gather(action, return_exceptions=True)
                        raise
                except (json.JSONDecodeError, RecursionError, UnicodeError):
                    await queue.put({"type": "error", "message": "Invalid agent message."})
                except ValueError as exc:
                    await queue.put({"type": "error", "message": str(exc)})
                except (OSError, asyncio.TimeoutError):
                    await self.close()
                    return

        tasks = [asyncio.create_task(send()), asyncio.create_task(receive())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self._clients.remove(queue)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _stop_process(self) -> None:
        if self._reader:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader
            self._reader = None
        if self.process:
            await _terminate(self.process)
            self.process = None
        if self._unsaved:
            await self._save([], force=True)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._disconnect(discard=True)
        async with self._lock:
            try:
                await self._stop_process()
            finally:
                self.prepared.cleanup()
