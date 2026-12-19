"""Translate ACP and MCP choice forms without exposing raw tool parameters."""

from __future__ import annotations

import json

from .base import Message, entries, obj, string


def selections(value: str) -> list[str]:
    """The GUI sends JSON for checked options and plain text for free input."""
    if value.startswith("["):
        try:
            values = json.loads(value)
        except (ValueError, RecursionError):
            pass
        else:
            if isinstance(values, list) and all(isinstance(v, str) for v in values):
                return values
    return [value]


def _choices(field: Message) -> dict[str, str]:
    """Map each button label to its opaque value, e.g. 'Serif' to '1'."""
    schema = obj(field.get("items")) if field.get("type") == "array" else field
    choices = schema.get("enum")
    if isinstance(choices, list):
        return {value: value for value in choices if isinstance(value, str)}
    return {
        string(option.get("title")) or key: key
        for option in entries(schema.get("oneOf") or schema.get("anyOf"))
        if (key := string(option.get("const")))
    }


def form_questions(params: Message) -> list[Message]:
    fields = obj(obj(params.get("requestedSchema")).get("properties"))
    questions = []
    for key, raw in fields.items():
        field = obj(raw)
        if field.get("type") not in ("string", "array") or field.get("format") == "password":
            return []
        # Antigravity adds an optional string next to each choice. The
        # composer's own text box is already the free-form alternative.
        if key.endswith("_other") and _choices(obj(fields.get(key[:-6]))):
            continue
        title = field.get("title") or field.get("description") or key
        label = "\n".join(dict.fromkeys(
            part for part in (string(params.get("message")), string(title)) if part
        ))
        question: Message = {"id": key, "question": label, "options": list(_choices(field))}
        if field.get("type") == "array":
            question["multiSelect"] = True
        questions.append(question)
    return questions


def form_answer(params: Message, allow: bool, answers: dict[str, str]) -> Message:
    if not allow:
        return {"action": "decline", "content": None}
    fields = obj(obj(params.get("requestedSchema")).get("properties"))
    content: Message = {}
    for question in form_questions(params):
        key = question["id"]
        choices = _choices(obj(fields.get(key)))
        answer = answers.get(key, "")
        values = selections(answer) if question.get("multiSelect") else [answer]
        selected = [choices[v] for v in values if v in choices] if choices else values
        if selected:
            content[key] = selected if question.get("multiSelect") else selected[0]
        other = [v for v in values if v not in choices] if choices else []
        if other and key + "_other" in fields:
            content[key + "_other"] = ", ".join(other)
    return {"action": "accept", "content": content}
