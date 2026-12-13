"""Trace generated front matter to editable arguments in the verified inputs."""
from __future__ import annotations

import re
from collections import defaultdict

from .source import Source, Span, fold, plain

GENERATORS = {
    "maketitle": "cover", "thesistitles": "cover", "thesiscommittes": "committee",
    "thesistableofcontens": "contents", "tableofcontents": "contents",
    "thesisglossarylist": "symbols", "thesisreviewers": "reviewers",
    "thesisdeclarations": "declarations", "thesisbibliography": "bibliography",
    "thesisachivements": "achievements", "printbibliography": "bibliography",
}
GENERATED = re.compile(r"\\(" + "|".join(GENERATORS) + r")\b")
COMMANDS = {
    "cover": {"title", "degree", "author", "subject", "advisor", "date"},
    "committee": {"title", "author", "addcommitteemember", "defensedate", "defenseloc"},
    "reviewers": {"addgeneralreviewer"}, "symbols": {"addsymbol"},
}


def invocation(source: Source, line: int):
    start, end = source.bounds(line)
    match = GENERATED.search(source.clean, start, end)
    if not match or re.search(r"\\(?:newcommand|renewcommand|providecommand|def)\*?\s*\{?\s*$",
                              source.clean[start:match.start()]):
        return None
    return GENERATORS[match[1]], Span(match.start(), match.end(), "text", {"command": match[1]})


def heading_matches(text: str, span: Span) -> bool:
    title = fold(span.meta.get("name", ""))
    return bool(title and fold(text).endswith(title))


class Generated:
    """Appearance distinguishes a title in the contents, cover and chapter.

    Only definitions in the immutable, verified source set are candidates.
    If a name is ambiguous, avoid guessing which definition the user meant.
    """

    def __init__(self, sources: dict[str, Source]):
        self.sources = sources
        self.fields = defaultdict(list)
        self.headings = defaultdict(list)
        self.demos = defaultdict(list)
        self.numbers = {}
        for path, source in sources.items():
            section = subsection = 0
            for span in source.parts:
                command = span.meta.get("command")
                if span.kind == "heading":
                    # In bilingual outlines the chapter number depends on
                    # include order. The local section counters can still
                    # disambiguate repeated names in one chapter.
                    if span.meta.get("argument") == 1:
                        if command == "xchapter":
                            section = subsection = 0
                        elif command == "xsection":
                            section, subsection = section+1, 0
                        elif command == "xsubsection":
                            subsection += 1
                    if command in ("xchapter", "xsection", "xsubsection"):
                        self.numbers[path, span] = tuple(x for x in (section, subsection) if x)
                    name = fold(span.meta.get("name", ""))
                    if name:
                        self.headings[name].append((path, span))
                elif span.kind == "field":
                    value = source.text[span.a:span.b]
                    keys = value.split(",") if command in ("addcommitteemember", "addgeneralreviewer") else [value]
                    for key in keys:
                        normalized = fold(plain(key))
                        if normalized:
                            self.fields[command].append((normalized, path, span))
            # A template can execute example tables from a scratch file which
            # is overwritten for each invocation. The editable copy is here.
            for m in re.finditer(r"\\begin\{texcodefull\}(.*?)\\end\{texcodefull\}", source.clean, re.S):
                for table in source.parts:
                    if table.kind == "table" and m.start() <= table.a < table.b <= m.end():
                        caption = fold(table.meta.get("caption", ""))
                        if caption:
                            self.demos[caption].append((path, table))

    def demo(self, caption: str):
        matches = [item for key, items in self.demos.items() if fold(caption).endswith(key)
                   for item in items]
        return matches[0] if len(matches) == 1 else None

    def contents(self, text: str, role: str, target: tuple[str, int] | None = None):
        entry = re.split(r"(?:[.·…]\s*){2,}", text)[0].strip()
        prefix = re.match(r"^(?:\d+\.)*\d+\s+", entry)
        key = fold(entry[prefix.end():] if prefix else entry)
        candidates = []
        for path, span in self.headings.get(key, ()):
            if target and target != (path, self.sources[path].line(span.a)):
                continue
            arg = span.meta.get("argument")
            if arg and (not (prefix or target) or arg != (2 if role == "contents_en" else 1)):
                continue
            candidates.append((path, span))
        if len(candidates) > 1 and prefix and len({p for p, _ in candidates}) == 1:
            parts = prefix[0].strip().split(".")[1:]
            number = tuple(int(n) for n in parts if len(n) < 7)
            candidates = [c for c in candidates if self.numbers.get(c) == number]
        if len(candidates) == 1:
            path, span = candidates[0]
            return path, span.at_appearance(role)
        return None

    def field(self, text: str, role: str, *, command: str = ""):
        """Match full values first, then uniquely identifiable wrapped lines."""
        key = fold(text)
        if not key:
            return None
        candidates = []
        commands = (command,) if command else COMMANDS.get(role, ())
        for cmd in commands:
            for name, path, span in self.fields[cmd]:
                if name == key:
                    score = (3, len(key))
                elif len(name) >= 2 and name in key:
                    score = (2, len(name))
                elif len(key) >= 5 and key in name:
                    score = (1, len(key))
                else:
                    continue
                candidates.append((score, path, span))
        if candidates:
            best = max(t[0] for t in candidates)
            exact = {(p, s) for score, p, s in candidates if score == best}
            if len(exact) == 1:
                path, span = exact.pop()
                return path, span.at_appearance(role)
        return None

    def resolve(self, path, generator, text, *, language="", target=None):
        role, call = generator
        if role == "contents":
            role = language or role
            match = self.contents(text, role, target)
        else:
            match = self.field(text, role)
        if match:
            return match
        # Class boilerplate may have no editable text at all. Keep the
        # invocation and the rendered words explicit, never an unrelated
        # neighbouring paragraph. Disambiguate different lines of the call.
        if role.startswith("contents"):
            text = re.split(r"(?:[.·…]\s*){2,}", text)[0]
        label = " ".join(text.split())[:180]
        if not fold(label):
            return None
        return path, Span(call.a, call.b, "text", {
            **call.meta, "rendered": label, "appearance": role + "/" + fold(label),
        })
