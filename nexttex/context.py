"""Templates, style guides and writing samples the agent should learn from.

A writing project carries more than its source: a formatting handbook it has
to obey, and -- if the writing is to sound like the person writing it --
samples of how that person actually writes.

The naive implementation puts those documents in the agent's context on
every turn. That is expensive and, worse, ineffective: a model handed twenty
pages of someone's prose and told "write like this" attends to the subject
matter far more reliably than to the manner. So each document is read once,
on upload, and distilled into a short description that goes in the system
prompt every turn. The full text stays on disk for when a detail is needed.

The distilled files are plain markdown and are meant to be edited. If the
description of a writer's voice is wrong, correcting it by hand is the
fastest way to fix the writing.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Literal

from . import extract
from .atomic import write_atomically
from .safepath import is_safe_regular_file, read_text_nofollow, safe_subpath

_MANIFEST_LOCKS_GUARD = threading.Lock()
_MANIFEST_LOCKS: dict[str, threading.RLock] = {}


def _manifest_lock(root: Path) -> threading.RLock:
    key = str(root.resolve())
    with _MANIFEST_LOCKS_GUARD:
        lock = _MANIFEST_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _MANIFEST_LOCKS[key] = lock
        return lock

Kind = Literal["style", "voice", "source"]
KINDS: tuple[Kind, ...] = ("style", "voice", "source")

CONTEXT_DIR = "context"
MANIFEST = "manifest.json"

# Memory is paid for on every turn, in every conversation, so it is capped
# rather than allowed to grow into a second transcript.  The cap is a
# character count because that is what the writer sees in the editor.
# It was 4,000 until 21 October 2026: a thesis reached it with five notes
# of 500 to 860 characters each, and three times in ten days the agent put
# the note it could not keep into the project's CLAUDE.md instead, a 12 kB
# file read on every turn anyway, where it soon disagreed with the memory.
MEMORY_MAX_CHARS = 8_000
MAX_SOURCE_BYTES = 256 * 1024 * 1024
MEMORY_HEADING = "# What this project asked to be remembered"

KIND_DIRS = {"style": "style", "voice": "voice", "source": "sources"}

KIND_LABEL = {
    "style": "template or formatting guide",
    "voice": "writing sample",
    "source": "source material",
}

# How much extracted text to hand the distiller.  A formatting handbook's
# rules are front-loaded; a writing sample's voice is evident within a few
# thousand words. Reading more costs tokens without changing the answer.
DISTILL_CHARS = 24_000


@dataclass
class Document:
    id: str
    kind: Kind
    filename: str
    added: float
    bytes: int
    pages: int | None = None
    note: str = ""

    def as_dict(self) -> dict:
        return {**asdict(self), "label": KIND_LABEL[self.kind]}


class ProjectContext:
    """The uploaded reference material for one project."""

    def __init__(self, state_dir: Path):
        self.root = state_dir / CONTEXT_DIR
        for name in (*KIND_DIRS.values(), "extracted"):
            (self.root / name).mkdir(parents=True, exist_ok=True)

    # -- paths ----------------------------------------------------------
    def _dir(self, kind: Kind) -> Path:
        return self.root / KIND_DIRS[kind]

    @property
    def manifest_path(self) -> Path:
        return self.root / MANIFEST

    def _extracted_path(self, document: Document) -> Path:
        return self.root / "extracted" / f"{document.id}.txt"

    @property
    def style_summary(self) -> Path:
        return self.root / "style.md"

    @property
    def voice_summary(self) -> Path:
        return self.root / "voice.md"

    # -- memory ------------------------------------------------------------
    # Kept here rather than in either agent so that both providers get the
    # same text through the same prompt section.  It deliberately does not
    # rely on the Claude CLI picking up a CLAUDE.md from the working
    # directory: that is a Claude-only mechanism, and a writer who chose
    # OpenAI would silently get nothing.
    @property
    def memory_path(self) -> Path:
        return self.root / "memory.md"

    def memory_text(self) -> str:
        path = safe_subpath(self.root, "memory.md", must_exist=True)
        if path is None:
            return ""
        text = read_text_nofollow(path, root=self.root)
        return text.strip() if text is not None else ""

    def memory_notes(self) -> list[str]:
        """The remembered lines, without the heading."""
        return [
            line[2:].strip()
            for line in self.memory_text().splitlines()
            if line.startswith("- ") and line[2:].strip()
        ]

    def set_memory(self, text: str) -> str:
        """Replace the memory wholesale, as a hand edit does."""
        body = text.strip()[:MEMORY_MAX_CHARS].strip()
        self.root.mkdir(parents=True, exist_ok=True)
        target = safe_subpath(self.root, "memory.md")
        if target is None:
            return self.memory_text()
        try:
            write_atomically(target, body + ("\n" if body else ""), durable=False)
        except OSError:
            return self.memory_text()
        return body

    def remember(self, note: str) -> tuple[bool, str]:
        """Append one note.  Returns whether it was kept, and what to say.

        The failure is worth a sentence rather than a silent no-op: a model
        told nothing will try again, and a model told the memory is full can
        say so to the writer, who is the only one who can prune it.
        """
        line = " ".join(note.split()).strip()
        if not line:
            return False, "Nothing to remember: the note was empty."
        if line in self.memory_notes():
            return True, "Already remembered."
        existing = self.memory_text()
        body = existing or MEMORY_HEADING
        proposed = f"{body}\n- {line}"
        if len(proposed) > MEMORY_MAX_CHARS:
            left = max(0, MEMORY_MAX_CHARS - len(body) - 3)
            return False, (
                f"Memory is full: {len(body)} of {MEMORY_MAX_CHARS} characters "
                f"used, {left} left, and this note is {len(line)}. Do not put it "
                "in CLAUDE.md or any other file instead. Offer the writer a "
                "consolidation: notes that repeat or no longer hold, merged or "
                "shortened, each change made with revise_memory once they "
                "agree. Or keep this note shorter."
            )
        self.set_memory(proposed)
        return True, f"Noted, and it will be there in every future conversation: {line}"

    def revise_memory(self, old: str, new: str) -> tuple[bool, str]:
        """Replace one remembered note with another, or remove it when `new`
        is empty.  `old` names the note by its text, as the prompt shows it.

        For pruning and merging, which only the writer could do, by hand in
        the panel; an agent told the memory was full had nowhere to go but
        another file.  A note is named by its text rather than a number, so
        a stale view of the list cannot change the wrong one.
        """
        target = " ".join(old.split()).strip()
        line = " ".join(new.split()).strip()
        notes = self.memory_notes()
        if target not in notes:
            return False, (
                "No remembered note reads exactly that. Copy it from the list "
                "of what this project asked you to remember."
            )
        index = notes.index(target)
        if line:
            if line != target and line in notes:
                return False, "That note is already remembered; remove this one instead."
            notes[index] = line
        else:
            del notes[index]
        body = "\n".join([MEMORY_HEADING] + [f"- {note}" for note in notes]) if notes else ""
        if len(body) > MEMORY_MAX_CHARS:
            return False, (
                f"That would make the memory {len(body)} characters, past its "
                f"{MEMORY_MAX_CHARS}. Shorten the new text."
            )
        self.set_memory(body)
        return True, f"Changed. It now reads: {line}" if line else f"Removed: {target}"

    # -- manifest -------------------------------------------------------
    def documents(self) -> list[Document]:
        path = safe_subpath(self.root, MANIFEST, must_exist=True)
        if path is None:
            return []
        text = read_text_nofollow(path, root=self.root)
        if text is None:
            return []
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            return []
        if not isinstance(raw, list):
            return []
        docs: list[Document] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                doc = Document(**item)
            except TypeError:
                continue
            if doc.kind not in KINDS or not doc.id or "/" in doc.id or "\\" in doc.id or ".." in doc.id:
                continue
            docs.append(doc)
        return docs

    def _save(self, documents: list[Document]) -> None:
        target = safe_subpath(self.root, MANIFEST)
        if target is None:
            raise PermissionError("Refusing symlinked context manifest path")
        write_atomically(
            target,
            json.dumps([asdict(d) for d in documents], indent=2),
            durable=False,
        )

    # -- adding and removing --------------------------------------------
    def add(self, kind: Kind, filename: str, data: bytes, note: str = "") -> Document:
        if kind not in KINDS:
            raise ValueError(f"unknown kind: {kind}")
        if len(data) > MAX_SOURCE_BYTES:
            raise ValueError("context file exceeds the 256 MB size limit")
        # The stored name is derived, never taken from the client: an
        # upload called "../../.bashrc" must land in the context directory
        # like anything else.
        safe = Path(filename).name or "document"
        # The millisecond alone is not unique: dropping two text documents
        # at once extracted both into one file and removing either deleted
        # the other's bytes as well.
        document_id = f"{int(time.time() * 1000):x}{secrets.token_hex(2)}"
        kind_dir = safe_subpath(self.root, KIND_DIRS[kind])
        if kind_dir is None:
            raise PermissionError("Refusing symlinked context directory")
        target = safe_subpath(kind_dir, f"{document_id}__{safe}")
        if target is None:
            raise ValueError(f"unsafe context filename: {filename}")
        write_atomically(target, data, durable=False)

        document = Document(
            id=document_id, kind=kind, filename=safe,
            added=time.time(), bytes=len(data), note=note,
        )
        text, pages = self._extract(target)
        document.pages = pages
        extracted = safe_subpath(self.root, "extracted", f"{document.id}.txt")
        if extracted is not None:
            write_atomically(extracted, text, durable=False)

        with _manifest_lock(self.root):
            documents = self.documents()
            documents.append(document)
            self._save(documents)
        return document

    def remove(self, document_id: str) -> bool:
        with _manifest_lock(self.root):
            documents = self.documents()
            remaining = [d for d in documents if d.id != document_id]
            if len(remaining) == len(documents):
                return False
            for document in documents:
                if document.id != document_id:
                    continue
                kind_dir = safe_subpath(self.root, KIND_DIRS[document.kind], must_exist=True)
                if kind_dir is not None and kind_dir.is_dir():
                    for path in kind_dir.glob(f"{document_id}__*"):
                        if not path.is_symlink():
                            path.unlink(missing_ok=True)
                extracted = safe_subpath(self.root, "extracted", f"{document.id}.txt")
                if extracted is not None:
                    extracted.unlink(missing_ok=True)
            self._save(remaining)
            return True

    def stored_path(self, document: Document) -> Path | None:
        if document.kind not in KINDS or not document.id or "/" in document.id or "\\" in document.id or ".." in document.id:
            return None
        kind_dir = safe_subpath(self.root, KIND_DIRS[document.kind], must_exist=True)
        if kind_dir is None or not kind_dir.is_dir():
            return None
        for candidate in sorted(kind_dir.glob(f"{document.id}__*")):
            if is_safe_regular_file(candidate, root=kind_dir):
                return candidate
        return None

    # -- text extraction -------------------------------------------------
    @staticmethod
    def _extract(path: Path) -> tuple[str, int | None]:
        """Get plain text out of an uploaded document, through
        `nexttex/extract.py`: a PDF by `pdftotext -layout`, a Word,
        PowerPoint or Excel file from its XML, and text as it is. A file
        that yields nothing useful is kept anyway -- the user can still
        download it, and the agent is simply told it could not be read.
        """
        return extract.text_of(path)

    def extracted_text(self, document: Document) -> str:
        path = safe_subpath(self.root, "extracted", f"{document.id}.txt", must_exist=True)
        if path is None:
            return ""
        text = read_text_nofollow(path, root=self.root, errors="replace")
        return text if text is not None else ""

    def summary_text(self, kind: Kind) -> str:
        """Read a distilled summary (`style.md` or `voice.md`) safely without following symlinks."""
        if kind not in ("style", "voice"):
            return ""
        path = safe_subpath(self.root, f"{kind}.md", must_exist=True)
        if path is None:
            return ""
        raw = read_text_nofollow(path, root=self.root)
        return raw.strip() if raw is not None else ""

    def memory_body(self) -> str:
        """Render standing project memory as bulleted notes or non-heading prose."""
        notes = self.memory_notes()
        if notes:
            return "\n".join(f"- {note}" for note in notes)
        raw = self.memory_text().strip()
        if not raw:
            return ""
        lines = [
            line.rstrip()
            for line in raw.splitlines()
            if line.strip() and line.strip() != MEMORY_HEADING
        ]
        return "\n".join(lines).strip()

    # -- what the agent sees ---------------------------------------------
    def prompt_section(self) -> str:
        """The block appended to the agent's system prompt.

        Short by construction: two distilled summaries and an index of what
        else is on disk. Everything here is paid for on every single turn,
        so nothing goes in that is not used on most of them.
        """
        parts: list[str] = []

        # First, because it is the most specific thing the writer has said:
        # standing instructions about this project, given in earlier
        # conversations that have since been cleared away.
        notes = self.memory_notes()
        if notes:
            parts.append(
                "## What this project has told you to remember\n\n"
                + "\n".join(f"- {note}" for note in notes)
                + "\n\nThese are facts and standing instructions the writer asked "
                "you to keep across conversations. Follow them unless the writer "
                "says otherwise in the conversation you are having now. When one "
                "no longer holds, or two say the same thing, offer to change them "
                "and use revise_memory once the writer agrees. A note that does "
                "not fit is never written into CLAUDE.md or another file instead, "
                "unless the writer asks for it there."
            )

        style_text = self.summary_text("style")
        if style_text:
            parts.append(
                "## Formatting rules this project must follow\n\n"
                f"{style_text}\n\n"
                "These come from the project's own template or style guide. "
                "They take precedence over general convention."
            )

        voice_text = self.summary_text("voice")
        if voice_text:
            parts.append(
                "## The author's writing voice\n\n"
                f"{voice_text}\n\n"
                "Match this voice in every piece of prose you write for this "
                "project. It is a description of how this person actually "
                "writes, taken from their own work, and it outranks the "
                "general guidance in the instructions above wherever the two "
                "disagree -- including where this author does something that "
                "guidance discourages. Where the description is silent, the "
                "general guidance applies."
            )

        documents = self.documents()
        if documents:
            lines = [
                "## Reference material on disk",
                "",
                "Read these when you need a detail the summaries above do not "
                "carry. Paths are relative to the project root.",
                "",
            ]
            for document in documents:
                path = f".nexttex/context/extracted/{document.id}.txt"
                pages = f", {document.pages} pages" if document.pages else ""
                note = f": {document.note}" if document.note else ""
                lines.append(
                    f"- `{path}`, {document.filename} "
                    f"({KIND_LABEL[document.kind]}{pages}){note}"
                )
            parts.append("\n".join(lines))

        return "\n\n".join(parts)

    def needs_distillation(self) -> list[Kind]:
        """Which summaries are missing or older than the documents they describe."""
        stale: list[Kind] = []
        for kind, summary in (("style", self.style_summary), ("voice", self.voice_summary)):
            documents = [d for d in self.documents() if d.kind == kind]
            if not documents:
                continue
            if not summary.exists():
                stale.append(kind)  # type: ignore[arg-type]
                continue
            if summary.stat().st_mtime < max(d.added for d in documents):
                stale.append(kind)  # type: ignore[arg-type]
        return stale

    # -- distillation prompts ---------------------------------------------
    def distillation_request(self, kind: Kind) -> tuple[str, Path] | None:
        """The prompt and output path for distilling one kind of document.

        Returns None when there is nothing of that kind to read. The caller
        runs this through the model; keeping the prompt here means the
        instructions live next to the format they produce.
        """
        documents = [d for d in self.documents() if d.kind == kind]
        if not documents:
            return None

        excerpts = []
        budget = DISTILL_CHARS // max(1, len(documents))
        for document in documents:
            text = self.extracted_text(document).strip()
            if not text:
                continue
            excerpts.append(f"### {document.filename}\n\n{text[:budget]}")
        if not excerpts:
            return None
        body = "\n\n".join(excerpts)

        if kind == "style":
            instruction = (
                "Below are the template and formatting documents for a writing "
                "project. Write a markdown summary of the rules a writer must "
                "follow.\n\n"
                "Record only rules that can be checked against a document: "
                "margins, page numbering, heading style and capitalisation, line "
                "spacing, citation and bibliography format, what the title may "
                "contain, the required order of sections. Give exact values "
                "wherever the source gives them.\n\n"
                "Where two rules could conflict, say which wins. Where a rule is "
                "commonly got wrong, say so in a clause.\n\n"
                "Leave out submission logistics, deadlines, fees, contact details "
                "and anything else that is not a property of the document itself. "
                "Do not pad. If the documents state few rules, write few.\n\n"
                "Write the summary only, with no preamble."
            )
            output = self.style_summary
        else:
            instruction = (
                "Below is writing by the author of this project. Describe their "
                "voice, in markdown, so that another writer could match it.\n\n"
                "Record what is observable, not what is flattering. Cover, in "
                "this order, and give each one a heading:\n\n"
                "1. **Sentences.** Typical length and how much it varies -- give "
                "a rough range, and say whether short sentences are used for "
                "emphasis. How sentences open, and whether openings repeat.\n"
                "2. **Paragraphs.** Whether they open with the topic sentence. "
                "Typical length. How they end -- on evidence, on a consequence, "
                "or on a summary.\n"
                "3. **Person and voice.** Active or passive, and where each is "
                "used. Whether 'we' appears, and for what -- choices made, "
                "results obtained, or neither.\n"
                "4. **Hedging.** How strongly they commit to a claim, and the "
                "exact hedging words they use ('suggests', 'is consistent "
                "with', 'indicates'). Whether hedges stack.\n"
                "5. **Connectives and transitions.** The ones they actually use "
                "and how often. Note any they conspicuously avoid.\n"
                "6. **Vocabulary.** Terms of art they prefer where synonyms "
                "exist. Any words or constructions that recur enough to be "
                "characteristic. Whether they use intensifiers.\n"
                "7. **Technical apparatus.** How a term is introduced the first "
                "time. Citation density and where citations sit in a sentence. "
                "How numbers, units and equations are worked into prose.\n"
                "8. **What they never do.** Constructions absent from the "
                "sample that a generic academic writer would use.\n\n"
                "Quote two or three short phrases as evidence, and give a "
                "sentence-length range as actual numbers where you can.\n\n"
                "This description will be used to override general writing "
                "advice, so be precise about the points where this author "
                "departs from ordinary academic style -- those are the lines "
                "that will do the work.\n\n"
                "Adjectives like 'clear', 'engaging' or 'authoritative' are "
                "useless here because they cannot be acted on. Every line should "
                "be something a writer could follow or violate on purpose.\n\n"
                "Two things not to record, however clearly the sample shows "
                "them: whether the author uses em dashes, and how they wrap "
                "lines in the source. Both are fixed by rules this description "
                "cannot lift, so noting them would only describe a habit that "
                "will not be followed.\n\n"
                "Write the description only, with no preamble."
            )
            output = self.voice_summary

        # The summary has to end up in a file, or nothing downstream can
        # read it: the prompt section is built from these two paths, and a
        # distillation that only replied in the chat left the panel saying
        # the documents still needed reading, forever.
        delivery = (
            f"Write the result to `{output}` with the Write tool, creating "
            "the file if it does not exist and replacing it if it does. "
            "Write the file and then say one short sentence confirming it; "
            "do not print the summary itself into the conversation."
        )
        return f"{instruction}\n\n{delivery}\n\n---\n\n{body}", output
