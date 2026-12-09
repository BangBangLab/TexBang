"""Quick Input rules shared by the authenticated browsers of an install."""

from __future__ import annotations

import re
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from nexttex.atomic import write_atomically
from nexttex.paths import state_home
from server.context import get_context
from server.deps import current_principal

RuleId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,80}$")]
COMMAND = re.compile(r"[\\%][A-Za-z0-9@_-]+")
CHORD = re.compile(r"(?:Mod-)?(?:Alt-)?(?:Shift-)?(F(?:[1-9]|1[012])|[A-Z0-9\[\].,/\\';=`])")


class Side(BaseModel):
    model_config = ConfigDict(strict=True)

    enabled: bool
    text: str
    ownLine: bool


class Rule(BaseModel):
    model_config = ConfigDict(strict=True)

    id: RuleId
    name: str
    shortcut: str
    command: str
    showInMenu: bool
    prefix: Side
    suffix: Side

    @field_validator("name", "command")
    @classmethod
    def trim(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def check_rule(self) -> Rule:
        if not self.name:
            raise ValueError("Enter a rule name.")
        if not any(side.enabled and side.text for side in (self.prefix, self.suffix)):
            raise ValueError("Enter text on an enabled side.")
        if self.command and not COMMAND.fullmatch(self.command):
            raise ValueError(r"Start the command with \ or %, followed by letters, numbers, @, _ or -.")
        if self.shortcut:
            chord = CHORD.fullmatch(self.shortcut)
            if not chord or (len(chord[1]) == 1 and not self.shortcut.startswith(("Mod-", "Alt-"))):
                raise ValueError("Use Ctrl, Command or Alt with a key, or choose a function key.")
        return self


class Rules(BaseModel):
    rules: list[Rule] = Field(default_factory=list)
    # A retry from a browser must not restore a rule that was already deleted.
    imported: list[RuleId] = Field(default_factory=list)


router = APIRouter(prefix="/api/quick-input")
# Requests can run on different worker threads in the same install process.
_lock = Lock()


def _user_id_for(request: Request | None) -> str | None:
    if request is None:
        return None
    principal = current_principal(request)
    if principal is not None and principal.is_user:
        return principal.id
    return None


def _load(user_id: str | None = None) -> Rules:
    if user_id:
        stored = get_context().auth.get_preference(user_id, "global", "quick_input")
        if isinstance(stored, dict):
            try:
                return Rules.model_validate(stored)
            except ValueError:
                return Rules()
        return Rules()
    try:
        return Rules.model_validate_json((state_home() / "quick-input.json").read_bytes())
    except FileNotFoundError:
        return Rules()


def _save(state: Rules, user_id: str | None = None) -> None:
    if user_id:
        get_context().auth.set_preference(user_id, "global", "quick_input", state.model_dump())
        return
    write_atomically(state_home() / "quick-input.json", state.model_dump_json(indent=2), mode=0o600)


@router.get("")
def get_rules(request: Request, response: Response) -> list[Rule]:
    response.headers["Cache-Control"] = "no-store"
    user_id = _user_id_for(request)
    with _lock:
        return _load(user_id).rules


@router.put("")
def put_rule(rule: Rule, request: Request) -> list[Rule]:
    user_id = _user_id_for(request)
    with _lock:
        state = _load(user_id)
        for other in state.rules:
            if other.id == rule.id:
                continue
            if rule.shortcut and rule.shortcut == other.shortcut:
                raise HTTPException(409, "That shortcut is already assigned to another rule.")
            if rule.command and rule.command == other.command:
                raise HTTPException(409, "That command is already assigned to another rule.")
        for index, other in enumerate(state.rules):
            if other.id == rule.id:
                state.rules[index] = rule
                break
        else:
            state.rules.append(rule)
        _save(state, user_id)
        return state.rules


@router.delete("/{rule_id}")
def remove_rule(rule_id: RuleId, request: Request) -> list[Rule]:
    user_id = _user_id_for(request)
    with _lock:
        state = _load(user_id)
        remaining = [rule for rule in state.rules if rule.id != rule_id]
        if len(remaining) != len(state.rules):
            state.rules = remaining
            _save(state, user_id)
        return remaining


@router.post("/import")
def import_rules(rules: list[Rule], request: Request) -> list[Rule]:
    """Keep each browser rule's text, giving existing server bindings priority."""
    user_id = _user_id_for(request)
    with _lock:
        state = _load(user_id)
        imported = set(state.imported)
        imported_count = len(state.imported)
        ids = {rule.id for rule in state.rules}
        shortcuts = {rule.shortcut for rule in state.rules}
        commands = {rule.command for rule in state.rules}
        for rule in rules:
            if rule.id in imported:
                continue
            imported.add(rule.id)
            state.imported.append(rule.id)
            if rule.id in ids:
                continue
            if rule.shortcut in shortcuts:
                rule.shortcut = ""
            if rule.command in commands:
                rule.command = ""
            shortcuts.add(rule.shortcut)
            commands.add(rule.command)
            state.rules.append(rule)
        if len(state.imported) != imported_count:
            _save(state, user_id)
        return state.rules
