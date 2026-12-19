"""Translate native harness stdio protocols to the workbench's chat events."""

from pathlib import Path

from .agy import AgyProtocol
from .base import Attachment, Batch, GuiProtocol
from .claude import ClaudeProtocol
from .codex import CodexProtocol

__all__ = ["Attachment", "Batch", "GuiProtocol", "make_protocol"]

_PROTOCOLS = {"agy": AgyProtocol, "claude": ClaudeProtocol, "codex": CodexProtocol}


def make_protocol(
    provider: str, project_root: Path, *, model: str = "", resume_id: str = ""
) -> GuiProtocol:
    adapter = _PROTOCOLS.get(provider)
    if adapter is None:
        raise ValueError("This harness has no structured chat protocol.")
    return adapter(project_root, model=model, resume_id=resume_id)
