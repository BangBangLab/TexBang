"""Per-conversation isolated Web Agent runtimes for multi-user projects.

Each conversation thread inside a project gets its own `ConversationRuntime`
with an independent transcript, event pump, turn attribution metadata, and
(for non-default conversations or per-user provider overrides) its own agent
instance. Users in different conversations can run turns concurrently and use
different LLM providers without hijacking or overwriting one another.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from pathlib import Path
import time
from typing import Any, Callable, TYPE_CHECKING

from nexttex import diag
from nexttex.scripted_agent import scripted_name
from server.transcript import Transcript

if TYPE_CHECKING:
    from server.session import ProjectSession

log = logging.getLogger("nexttex.server")


def _said_before(event: dict) -> list[dict]:
    """Insert a visible notice ahead of an interrupted turn's `done` event."""
    if event.get("type") == "done" and event.get("subtype") == "interrupted":
        return [{"type": "notice", "message": "Stopped."}, event]
    return [event]


@dataclass
class ConversationRuntime:
    """Isolated runtime state bound to one `conversation_id`."""

    conv_id: str
    transcript: Transcript
    agent: Any
    provider: str
    is_primary: bool
    owner_user_id: str = ""
    auth_mode: str = ""
    auth_home: Path | None = None
    pump: asyncio.Task | None = None
    turn_meta: dict[str, Any] | None = None
    on_turn_done: Callable[[dict], None] | None = None

    @property
    def busy(self) -> bool:
        return bool(getattr(self.agent, "busy", False))

    @property
    def pending_cards(self) -> list[dict]:
        return list(getattr(self.agent, "pending_cards", []))

    def conversation_meta(self) -> dict[str, Any]:
        state = getattr(self.agent, "conversation_state", None)
        meta = dict(state()) if callable(state) else {}
        meta["provider"] = self.provider
        return meta


class AgentRuntimeManager:
    """Coordinates isolated per-conversation agent runtimes inside one ProjectSession."""

    def __init__(self, session: ProjectSession, spawn_fn: Callable[..., asyncio.Task]) -> None:
        self._session = session
        self._spawn = spawn_fn
        self._runtimes: dict[str, ConversationRuntime] = {}
        self._transcripts: dict[str, Transcript] = {}
        self._primary_conv_id: str = ""
        self._primary_pump: asyncio.Task | None = None

    # --- Transcripts & state inspection -----------------------------------

    def transcript_for(self, conv_id: str, path: Path) -> Transcript:
        resolved = path.resolve()
        if resolved == self._session.transcript.path.resolve():
            return self._session.transcript
        cached = self._transcripts.get(conv_id)
        if cached is not None and cached.path.resolve() == resolved:
            return cached
        tr = Transcript(resolved)
        self._transcripts[conv_id] = tr
        return tr

    def runtime_for(self, conv_id: str) -> ConversationRuntime | None:
        return self._runtimes.get(conv_id)

    def is_busy(self, conv_id: str, *, is_default: bool = False) -> bool:
        rt = self._runtimes.get(conv_id)
        if rt is not None:
            return rt.busy
        if is_default and not self._primary_conv_id:
            return bool(getattr(self._session.agent, "busy", False))
        return False

    def any_busy(self) -> bool:
        if bool(getattr(self._session.agent, "busy", False)):
            return True
        return any(rt.busy for rt in self._runtimes.values())

    def set_turn_meta(self, conv_id: str, meta: dict[str, Any] | None) -> None:
        """Update active turn metadata for a conversation (creating a primary binding if needed)."""
        rt = self._runtimes.get(conv_id)
        if rt is None:
            if meta is None:
                return
            rt = ConversationRuntime(
                conv_id=conv_id,
                transcript=self._session.transcript,
                agent=self._session.agent,
                provider=self._session.provider,
                is_primary=True,
                turn_meta=dict(meta),
            )
            self._runtimes[conv_id] = rt
            if not self._primary_conv_id:
                self._primary_conv_id = conv_id
            return
        rt.turn_meta = dict(meta) if meta is not None else None

    def pending_cards_for(self, visible_conv_ids: set[str] | None = None) -> list[dict]:
        """Return pending permission cards visible to the caller."""
        cards: list[dict] = []
        seen_primary = False
        for conv_id, rt in self._runtimes.items():
            if visible_conv_ids is not None and conv_id not in visible_conv_ids:
                continue
            if rt.is_primary:
                seen_primary = True
            for card in rt.pending_cards:
                cards.append({**card, "conversationId": conv_id})
        if not seen_primary and not self._primary_conv_id:
            cards.extend(list(getattr(self._session.agent, "pending_cards", [])))
        return cards

    def find_permission_runtime(
        self,
        req_id: str,
        *,
        conv_id: str | None = None,
    ) -> ConversationRuntime | None:
        """Locate the conversation runtime that owns permission card `req_id`."""
        if conv_id and conv_id in self._runtimes:
            return self._runtimes[conv_id]
        for rt in self._runtimes.values():
            if any(c.get("id") == req_id for c in rt.pending_cards):
                return rt
        # Fallback to any runtime currently tracking an active turn.
        active = [rt for rt in self._runtimes.values() if rt.turn_meta is not None]
        if len(active) == 1:
            return active[0]
        if self._primary_conv_id and self._primary_conv_id in self._runtimes:
            return self._runtimes[self._primary_conv_id]
        return None

    # --- Event pumps ------------------------------------------------------

    def ensure_primary_pump(self) -> None:
        """Ensure the primary session agent's event pump is running."""
        if self._primary_pump is not None and not self._primary_pump.done():
            return
        self._primary_pump = self._spawn(
            self._run_pump(agent=self._session.agent, conv_id_getter=lambda: self._primary_conv_id),
            "the agent event pump",
        )

    def _start_isolated_pump(self, runtime: ConversationRuntime) -> None:
        if runtime.pump is not None and not runtime.pump.done():
            return
        cid = runtime.conv_id
        runtime.pump = self._spawn(
            self._run_pump(agent=runtime.agent, conv_id_getter=lambda: cid),
            f"agent pump ({cid})",
        )

    async def _run_pump(
        self,
        *,
        agent: Any,
        conv_id_getter: Callable[[], str],
    ) -> None:
        turn: dict[str, Any] = {}

        def timed(event: dict) -> None:
            kind = event.get("type")
            now = time.monotonic()
            if kind == "turn_start":
                turn.clear()
                turn.update(began=now, first=0.0, tools=0, errors=0)
            if not turn:
                return
            if kind in ("text", "thinking") and not turn["first"]:
                turn["first"] = now - turn["began"]
            elif kind == "tool_use":
                turn["tools"] += 1
            elif kind == "error":
                turn["errors"] += 1
                diag.event(
                    "agent-error",
                    project=self._session.project.root.name,
                    message=str(event.get("message") or event.get("text") or "")[:2000],
                )
            elif kind == "done":
                diag.event(
                    "turn",
                    project=self._session.project.root.name,
                    agent=type(agent).__name__,
                    ended=str(event.get("subtype") or ""),
                    ms=round((now - turn["began"]) * 1000),
                    first_ms=round(turn["first"] * 1000),
                    tools=turn["tools"],
                    errors=turn["errors"],
                )
                turn.clear()

        async def forward(event: dict) -> None:
            cid = conv_id_getter()
            rt = self._runtimes.get(cid) if cid else None
            meta = rt.turn_meta if rt is not None else None
            target_transcript = rt.transcript if rt is not None else self._session.transcript
            enriched = dict(event)
            if meta:
                if enriched.get("type") == "turn_start" and not isinstance(enriched.get("origin"), dict):
                    if meta.get("userName"):
                        enriched["askedBy"] = meta["userName"]
                    if meta.get("userId"):
                        enriched["askedById"] = meta["userId"]
                if meta.get("conversationId"):
                    enriched["conversationId"] = meta["conversationId"]
            try:
                recorded = target_transcript.record(enriched)
            except Exception:
                log.warning(
                    "the transcript did not record a %s event",
                    event.get("type", "?"),
                    exc_info=True,
                )
                recorded = enriched
            wire_event = {"scope": "agent", **recorded}
            if meta:
                if meta.get("conversationId"):
                    wire_event["conversationId"] = meta["conversationId"]
                if meta.get("privateFor"):
                    wire_event["_private_for"] = meta["privateFor"]
            if enriched.get("type") == "done" and rt is not None:
                saver = rt.on_turn_done
                if callable(saver):
                    try:
                        saver(rt.conversation_meta())
                    except Exception:
                        log.warning("failed saving conversation state", exc_info=True)
                rt.turn_meta = None
            try:
                await self._session.events.publish(wire_event)
            except asyncio.CancelledError:
                raise
            except Exception:
                return

        async for arrived in agent.events():
            for event in _said_before(arrived):
                try:
                    timed(event)
                except Exception:
                    pass
                await forward(event)

    # --- Acquiring & lifecycle --------------------------------------------

    async def acquire_for_turn(
        self,
        *,
        conv_id: str,
        is_default: bool,
        transcript_path: Path,
        provider: str,
        model: str,
        api_key: str,
        base_url: str,
        source: str,
        load_meta: Callable[[], dict],
        save_meta: Callable[[dict], None],
        turn_meta: dict[str, Any],
        auth_mode: str = "",
        auth_home: Path | None = None,
    ) -> ConversationRuntime:
        """Return an isolated ConversationRuntime ready to execute a turn for `conv_id`."""
        want_provider = self._session.provider if scripted_name() else provider
        transcript = self.transcript_for(conv_id, transcript_path)
        caller_user_id = str(turn_meta.get("userId") or "")
        resolved_auth_home = Path(auth_home).resolve() if auth_home is not None else None

        # Never share the primary `session.agent` across distinct lab users when
        # per-user credentials or isolated per-user accounts (`auth_home`) are in play.
        use_isolated_personal = bool(
            (resolved_auth_home is not None and not scripted_name())
            or (source == "personal" and (bool(api_key or base_url) or want_provider != self._session.provider))
        )

        existing = self._runtimes.get(conv_id)
        if existing is not None:
            if existing.busy:
                raise RuntimeError("a turn is already running")
            user_changed = bool(
                (resolved_auth_home is not None and existing.auth_home != resolved_auth_home)
                or (caller_user_id and existing.owner_user_id and existing.owner_user_id != caller_user_id)
            )
            mode_changed = bool(auth_mode and existing.auth_mode and existing.auth_mode != auth_mode)
            if (
                existing.provider != want_provider
                or user_changed
                or mode_changed
                or (use_isolated_personal and existing.is_primary)
            ):
                # Conversation switched provider, caller account, or auth mode:
                # tear down only this conversation's binding so each user is billed strictly on their own account/key.
                await self._detach_runtime(conv_id)
                existing = None

        if existing is None:
            if is_default and want_provider == self._session.provider and not use_isolated_personal:
                if self._session.agent.busy:
                    raise RuntimeError("a turn is already running")
                rt = ConversationRuntime(
                    conv_id=conv_id,
                    transcript=transcript,
                    agent=self._session.agent,
                    provider=self._session.provider,
                    is_primary=True,
                    owner_user_id=caller_user_id,
                    auth_mode=auth_mode,
                    auth_home=resolved_auth_home,
                )
                meta = load_meta() or {}
                if meta and meta.get("provider", rt.provider) == rt.provider:
                    restore = getattr(rt.agent, "restore_conversation", None)
                    if callable(restore):
                        await restore(meta)
                self._runtimes[conv_id] = rt
                self._primary_conv_id = conv_id
                self.ensure_primary_pump()
            else:
                build_kwargs: dict[str, Any] = {
                    "provider": want_provider,
                    "model": model or None,
                    "api_key": api_key if source in ("personal", "lab", "instance") else "",
                    "base_url": base_url if source in ("personal", "lab", "instance") else "",
                }
                if auth_mode:
                    build_kwargs["auth_mode"] = auth_mode
                if resolved_auth_home is not None:
                    build_kwargs["auth_home"] = resolved_auth_home
                try:
                    agent = self._session._build_agent(**build_kwargs)
                except TypeError:
                    build_kwargs.pop("auth_home", None)
                    try:
                        agent = self._session._build_agent(**build_kwargs)
                    except TypeError:
                        build_kwargs.pop("auth_mode", None)
                        agent = self._session._build_agent(**build_kwargs)
                record_path = transcript.path.parent / "conversation.md"
                agent.conversation_record = lambda tr=transcript, rp=record_path: tr.write_record(rp)
                meta = load_meta() or {}
                if (
                    meta
                    and meta.get("provider", want_provider) == want_provider
                    and (not caller_user_id or not meta.get("ownerUserId") or meta.get("ownerUserId") == caller_user_id)
                ):
                    restore = getattr(agent, "restore_conversation", None)
                    if callable(restore):
                        await restore(meta)
                rt = ConversationRuntime(
                    conv_id=conv_id,
                    transcript=transcript,
                    agent=agent,
                    provider=want_provider,
                    is_primary=False,
                    owner_user_id=caller_user_id,
                    auth_mode=auth_mode,
                    auth_home=resolved_auth_home,
                )
                self._runtimes[conv_id] = rt
                self._start_isolated_pump(rt)
        else:
            rt = existing
            if rt.is_primary:
                self.ensure_primary_pump()
            else:
                self._start_isolated_pump(rt)

        # Apply per-turn API credentials ONLY when explicit key/gateway overrides are active.
        if want_provider in ("openai", "codex", "claude", "dsh") and (
            (source in ("personal", "lab") and bool(api_key or base_url))
            or auth_mode == "api_key"
        ):
            setter = getattr(rt.agent, "set_turn_credentials", None)
            if callable(setter):
                try:
                    setter(
                        api_key=api_key,
                        base_url=base_url,
                        model=model,
                        auth_mode=auth_mode,
                        auth_home=resolved_auth_home,
                    )
                except TypeError:
                    try:
                        setter(api_key=api_key, base_url=base_url, model=model, auth_mode=auth_mode)
                    except TypeError:
                        setter(api_key=api_key, base_url=base_url, model=model)

        rt.turn_meta = dict(turn_meta)
        rt.on_turn_done = lambda meta, uid=caller_user_id: save_meta({**meta, **({"ownerUserId": uid} if uid else {})})
        return rt

    async def _detach_runtime(self, conv_id: str) -> None:
        rt = self._runtimes.pop(conv_id, None)
        if rt is None:
            return
        rt.turn_meta = None
        rt.on_turn_done = None
        if rt.is_primary:
            if self._primary_conv_id == conv_id:
                self._primary_conv_id = ""
            return
        if rt.pump is not None and not rt.pump.done():
            rt.pump.cancel()
            try:
                await rt.pump
            except asyncio.CancelledError:
                pass
        try:
            await rt.agent.disconnect()
        except Exception:
            pass

    async def drop(self, conv_id: str) -> None:
        """Close and discard all cached state for a deleted conversation."""
        await self._detach_runtime(conv_id)
        self._transcripts.pop(conv_id, None)

    async def interrupt(self, conv_id: str | None = None) -> None:
        if conv_id and conv_id in self._runtimes:
            await self._runtimes[conv_id].agent.interrupt()
            return
        await self._session.agent.interrupt()

    async def interrupt_all(self) -> None:
        seen: set[int] = set()
        for rt in list(self._runtimes.values()):
            if rt.busy and id(rt.agent) not in seen:
                seen.add(id(rt.agent))
                await rt.agent.interrupt()
        if self._session.agent.busy and id(self._session.agent) not in seen:
            await self._session.agent.interrupt()

    async def reap_idle(self, timeout: float) -> None:
        # Reap isolated conversation runtimes first.
        for conv_id, rt in list(self._runtimes.items()):
            if rt.is_primary or rt.busy:
                continue
            idle = getattr(rt.agent, "idle_seconds", 0.0)
            if idle > timeout:
                await self._detach_runtime(conv_id)
        # Reap primary session agent.
        if self._session.agent.busy:
            return
        remote = getattr(self._session.agent, "session_settings", {}).get("remote")
        if remote and self._session.events.watchers:
            return
        if self._session.agent.idle_seconds > timeout:
            await self._session.agent.disconnect()

    async def close_all(self) -> None:
        for conv_id in list(self._runtimes):
            await self._detach_runtime(conv_id)
        self._transcripts.clear()
        self._primary_conv_id = ""
        if self._primary_pump is not None and not self._primary_pump.done():
            self._primary_pump.cancel()
        self._primary_pump = None
        await self._session.agent.disconnect()
