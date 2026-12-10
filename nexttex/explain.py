"""What a LaTeX error actually means, without asking a model.

The error pane used to show what TeX said, which for most of these is a
sentence written for somebody debugging TeX rather than somebody writing a
thesis.  "Missing $ inserted" does not tell a chemist that they typed an
underscore in ordinary prose, and "Undefined control sequence" does not
say which command or that the usual cause is a missing package.

None of this needs an agent, and it must not: a writer who runs NextTex
with no model at all should still be told where the build broke and what
to do about it.  This is a table of the errors that actually happen,
matched against the parsed log.

Two design rules the table obeys:

*   **Never guess a fix that edits.**  Every entry says what is wrong and
    what to look for.  None of them silently rewrites anything -- that is
    the agent's job, and it asks first.
*   **The first error is the one worth reading.**  TeX cascades: one
    unclosed brace produces a dozen complaints from the paragraphs after
    it, and a writer who starts at the bottom of the list fixes noise.
    `summarise` says which one to start with and why.
"""

from __future__ import annotations

import re
from typing import Awaitable, Callable, Iterable

# (pattern, title, what it means, what to do about it).
#
# Order matters: the first match wins, so anything specific goes above the
# general case it would otherwise be swallowed by.
RULES: list[tuple[re.Pattern, str, str, str]] = [
    (
        re.compile(r"Undefined control sequence", re.I),
        "A command LaTeX does not know",
        "The command shown below was not defined by anything this document "
        "loads. Almost always it is either a typo, or a command that needs a "
        "package the preamble does not have yet.",
        "Check the spelling first. If it is spelt right, find which package "
        "provides it and add \\usepackage for it near the top of the file.",
    ),
    (
        re.compile(r"Missing \$ inserted", re.I),
        "Maths outside maths mode",
        "Something that only means anything in maths, usually _ or ^ and "
        "sometimes \\alpha or \\times, was used in ordinary prose.",
        "Put the expression between dollar signs, or write \\_ if you meant a "
        "literal underscore in text.",
    ),
    (
        re.compile(r"Double (superscript|subscript)", re.I),
        "Two superscripts or subscripts in a row",
        "An expression has two ^ or two _ applied to the same thing, which "
        "LaTeX cannot typeset because it does not know which order you meant.",
        "Group them with braces: x^{a^b}, or x_{\\text{a},\\text{b}}.",
    ),
    (
        re.compile(r"Extra alignment tab has been changed", re.I),
        "Too many columns in a table row",
        "A row has more & separators than the table was declared to have "
        "columns.",
        "Count the & in that row against the column specification in "
        "\\begin{tabular}{...}. A stray & inside a cell needs \\&.",
    ),
    (
        re.compile(r"Misplaced alignment tab character &", re.I),
        "An & outside a table",
        "The & character separates table columns, so LaTeX will not accept "
        "one in ordinary text.",
        "Write \\& if you meant the symbol itself.",
    ),
    (
        # minted's sentence, which pythontex and svg repeat in their own
        # words around the same flag.  The fix is a permission, not an edit.
        re.compile(r"-shell-escape", re.I),
        "This package needs shell escape",
        "The package runs a program during the build, which LaTeX only "
        "allows with -shell-escape. NextTex never passes that flag on its "
        "own, because a project is not always your own work.",
        "Put `shell_escape = true` in nexttex.toml so the project asks for "
        "it, then allow it for this project on this computer from the row "
        "that appears here, or from Settings.",
    ),
    (
        # fontspec's own words, which polyglossia repeats because it loads
        # fontspec first.  The engine is the fix, not the package.
        re.compile(r"fontspec package requires either XeTeX or", re.I),
        "This package needs xelatex or lualatex",
        "fontspec, and polyglossia which loads it, can only use the fonts "
        "on your computer under XeTeX or LuaTeX. This build ran pdflatex.",
        "Put `% !TeX program = xelatex` (or `lualatex`) on the first line "
        "of the main file, or choose the engine for the whole project in "
        "Settings, and build again.",
    ),
    (
        # fontspec fails when a named system or TeX Live font is missing from
        # fontconfig (common on Ubuntu/Debian when TeX Live's font directories
        # are not registered in /etc/fonts/conf.d).
        re.compile(
            r"fontspec\s+Error:.*font\s+['\"`]?[^'\"`]+['\"`]?\s+cannot\s+be\s+found"
            r"|The\s+font\s+\"[^\"]+\"\s+cannot\s+be\s+found",
            re.I,
        ),
        "A font the document asks for is not available",
        "fontspec asked the system font index (fontconfig) for a font that is "
        "not installed or not indexed on this machine.",
        "Install the missing font or switch the document to an installed font "
        "(such as a fontset option for ctex). On Linux with TeX Live, ensure "
        "TeX Live's OpenType/TrueType font directories are registered with "
        "fontconfig and run `fc-cache -f`.",
    ),
    (
        re.compile(r"File [`'\"]?([^'\"]+\.sty)", re.I),
        "A package that is not installed",
        "The preamble asks for a package this TeX installation does not have.",
        "The Install button here installs it into the TeX your builds use. "
        "By hand that is `tlmgr install <name>` on TeX Live or TinyTeX, "
        "and `miktex packages install <name>` on MiKTeX. Then build again.",
    ),
    (
        re.compile(r"File [`'\"]?([^'\"]+\.cls)", re.I),
        "A document class that is not installed",
        "\\documentclass names a class this TeX installation does not have.",
        "The Install button here installs it into the TeX your builds use. "
        "By hand that is `tlmgr install <name>` on TeX Live or TinyTeX, "
        "and `miktex packages install <name>` on MiKTeX. Then build again.",
    ),
    (
        re.compile(r"File [`'\"]?([^'\"]+)['\"]? not found", re.I),
        "A file the document refers to is missing",
        "Usually a figure: the path in \\includegraphics does not match "
        "anything in the project.",
        "Check the path and the extension against the file list. Paths are "
        "relative to the main document, and they are case-sensitive.",
    ),
    (
        re.compile(r"Environment ([^\s]+) undefined", re.I),
        "An environment LaTeX does not know",
        "A \\begin{...} names an environment nothing has defined, which "
        "normally means the package that provides it is not loaded.",
        "Add the \\usepackage that defines it, or check the spelling.",
    ),
    (
        re.compile(r"\\begin\{([^}]*)\} on input line (\d+) ended by", re.I),
        "An environment that never ends",
        "A \\begin has no matching \\end, so LaTeX ran to the end of "
        "something else looking for it.",
        "Go to the line named below and add the \\end that belongs to it.",
    ),
    (
        re.compile(r"(Too many \}'s|Missing \} inserted|Missing \{ inserted)", re.I),
        "Unbalanced braces",
        "A { has no matching }, or the other way round. Everything after the "
        "mistake is likely to be reported as an error too, so this is the "
        "only one worth reading.",
        "Look at the line below and count the braces on it.",
    ),
    (
        re.compile(r"Runaway argument", re.I),
        "A command argument that never closed",
        "LaTeX started reading an argument and hit the end of a paragraph "
        "before the closing brace.",
        "The line below is where it started. A missing } is the usual cause.",
    ),
    (
        re.compile(r"Citation [`'\"]?([^'\"]+)['\"]? .*undefined", re.I),
        "A citation with nothing behind it",
        "The key in \\cite is not in the bibliography: either it is not in "
        "the .bib file, or the bibliography has not been rebuilt since it "
        "was added.",
        "Check the key against the .bib file. If it is there, press Rebuild: "
        "a new citation needs a full pass through biber.",
    ),
    (
        re.compile(r"Reference [`'\"]?([^'\"]+)['\"]? .*undefined", re.I),
        "A cross-reference with no label",
        "\\ref points at a \\label that does not exist, or that was added "
        "since the last full build.",
        "Check the label name. If it exists, press Rebuild, because cross-references "
        "need two passes to settle.",
    ),
    (
        re.compile(r"There were undefined references", re.I),
        "Some references have not settled yet",
        "LaTeX needs more than one pass to resolve references and citations.",
        "Press Rebuild. If it persists, one of the labels really is missing.",
    ),
    (
        re.compile(r"Label .* multiply defined", re.I),
        "The same label twice",
        "Two \\label commands use one name, so every \\ref to it points at "
        "whichever came last.",
        "Rename one of them.",
    ),
    (
        re.compile(r"Missing number, treated as zero", re.I),
        "A length or count that is not a number",
        "A command that wanted a number got something else, often a missing "
        "value, or a unit written without its number.",
        "Check the command below for an empty or malformed argument.",
    ),
    (
        re.compile(r"Illegal unit of measure", re.I),
        "A measurement without a unit",
        "A length was given as a bare number. LaTeX needs a unit: pt, cm, "
        "in, em, \\textwidth.",
        "Add the unit, e.g. 0.8\\textwidth rather than 0.8.",
    ),
    (
        re.compile(r"perhaps a missing \\item", re.I),
        "Something inside a list that is not an item",
        "Text appears directly inside itemize, enumerate or description "
        "without an \\item in front of it.",
        "Put \\item before it, or move it outside the list.",
    ),
    (
        re.compile(r"Unicode character", re.I),
        "A character this font cannot set",
        "A character in the source, often a dash, a curly quote or an "
        "accented letter pasted from a word processor, has no definition in "
        "the current encoding.",
        "Retype it, or load \\usepackage[utf8]{inputenc} with a font that "
        "covers it. Text pasted from Word is the usual source.",
    ),
    (
        re.compile(r"Command .* already defined", re.I),
        "A command defined twice",
        "\\newcommand was used for a name that already exists, either your "
        "own or one from a package.",
        "Rename yours, or use \\renewcommand if replacing it is deliberate.",
    ),
    (
        re.compile(r"Missing \\begin\{document\}", re.I),
        "Text before the document starts",
        "Something that typesets appears in the preamble, above "
        "\\begin{document}, often a stray character or an unclosed comment.",
        "Look just above \\begin{document} for text that is not a "
        "\\usepackage or a setting.",
    ),
    (
        re.compile(r"(Emergency stop|Fatal error occurred)", re.I),
        "LaTeX gave up",
        "The run stopped rather than carrying on with errors, which means "
        "something earlier made the rest of the document unreadable.",
        "Fix the first error above this one; this message is its consequence.",
    ),
    (
        re.compile(r"Overfull \\hbox", re.I),
        "A line that runs into the margin",
        "A line could not be broken within the text width. It is cosmetic, "
        "the document still typesets.",
        "Usually a long word, URL or inline equation. \\sloppy, a manual "
        "hyphenation, or rewording the sentence all fix it.",
    ),
    (
        re.compile(r"Underfull \\hbox", re.I),
        "A line stretched to fit",
        "LaTeX padded a line more than it likes to. Cosmetic.",
        "Safe to ignore unless the spacing looks visibly wrong.",
    ),
]


#: Commands a paper pastes in before its preamble loads the package that
#: defines them.  A pasted booktabs table is `\toprule` on the first
#: build, and the general rule above says "find which package provides
#: it"; this names it.  Keyed on the command TeX echoed in the context
#: line, since the message itself says only "Undefined control sequence".
PACKAGE_FOR: list[tuple[re.Pattern, str, str]] = [
    (re.compile(r"\\(?:top|mid|bottom|cmid)rule\b"), "booktabs", "a table with the three rules"),
    (re.compile(r"\\includegraphics\b"), "graphicx", "an image"),
    (re.compile(r"\\(?:si|SI|num|qty|unit)\b"), "siunitx", "a number with its unit"),
    (re.compile(r"\\(?:cref|Cref)\b"), "cleveref", "a reference that names its kind"),
    (re.compile(r"\\(?:citep|citet)\b"), "natbib", "an author-year citation"),
    (re.compile(r"\\(?:textcolor|color)\b"), "xcolor", "coloured text"),
    (re.compile(r"\\(?:url|href)\b"), "hyperref", "a link"),
    (re.compile(r"\\multirow\b"), "multirow", "a cell spanning rows"),
]
UNDEFINED_COMMAND = re.compile(r"Undefined control sequence", re.I)


def explain(message: str, context: str | None = None) -> dict | None:
    """What one message means, or None when there is nothing useful to add.

    `context` is the source line TeX echoed with the message, which is
    where the command an "Undefined control sequence" is about appears;
    when that command is one a known package defines, the answer names
    the package rather than telling the writer to go and find it."""
    if context and UNDEFINED_COMMAND.search(message or ""):
        for pattern, package, what in PACKAGE_FOR:
            found = pattern.search(context)
            if found:
                return {
                    "title": f"A command from the {package} package",
                    "detail": f"{found.group(0)} is {what}, and the {package} package that defines "
                              "it is not loaded by this document's preamble.",
                    "fix": f"Add \\usepackage{{{package}}} near the top of the main file.",
                }
    for pattern, title, detail, fix in RULES:
        if pattern.search(message or ""):
            return {"title": title, "detail": detail, "fix": fix}
    return None


#: The file a "not found" names, when it is one a package manager could
#: supply.  Only the name, never a path: `figures/plot.png' not found` is
#: a missing figure and no package provides it.
MISSING_FILE = re.compile(
    r"File [`'\"]?([A-Za-z0-9][A-Za-z0-9._-]*\.(?:sty|cls|def|fd|bst|clo|ldf))['\"]? not found",
    re.I,
)


def missing_file(message: str) -> str:
    """The style, class or definition file a message says is missing, or ""."""
    found = MISSING_FILE.search(message or "")
    return found.group(1) if found else ""


def annotate(diagnostics: Iterable[dict]) -> list[dict]:
    """The same diagnostics, each with an explanation where one exists,
    and the name of the missing file where the row can offer to install
    it."""
    out = []
    for item in diagnostics:
        message = item.get("message", "")
        found = explain(message, item.get("context"))
        row = {**item, "explain": found} if found else dict(item)
        missing = missing_file(message)
        if missing:
            row["missingFile"] = missing
        out.append(row)
    return out


def summarise(diagnostics: list[dict]) -> dict | None:
    """Where to start, and why that one.

    TeX cascades: one unclosed brace produces complaints from every
    paragraph after it, and a writer who starts at the bottom of the list
    spends the evening fixing consequences.  This names the first error in
    document order, which is nearly always the cause.
    """
    errors = [item for item in diagnostics if item.get("severity") == "error"]
    if not errors:
        return None

    # The first one, in the order the log gave them, which is the order the
    # engine met them in. It used to be `min` over `(file, line)`, which is
    # alphabetical by filename: with `chapters/one.tex` and `main.tex` both
    # carrying an error, the one to start from was whichever file sorted
    # first, and the docstring above and the README both say document
    # order. `parse` appends in the order it reads the log, so this is
    # already the answer and the sort was undoing it.
    first = errors[0]
    found = explain(first.get("message", ""), first.get("context"))
    rest = len(errors) - 1
    headline = found["title"] if found else first.get("message", "The build failed")
    return {
        "headline": headline,
        "message": first.get("message", ""),
        "file": first.get("file"),
        "line": first.get("line"),
        "detail": found["detail"] if found else "",
        "fix": found["fix"] if found else "",
        "others": rest,
        # The card says "the Install button here", so it carries the
        # button: the file it would install, as the row has it.
        "missingFile": missing_file(first.get("message", "")),
        # Said plainly, because it is the part people get wrong: the list
        # below the first error is usually its own consequence.
        "note": (
            f"{rest} more error{'s' if rest != 1 else ''} followed it. "
            "LaTeX reports everything after a mistake as a mistake too, so "
            "fix this one and rebuild before reading the rest."
        ) if rest else "",
    }


async def document_to_build(
    named: str,
    documents: Callable[[], list[str]],
    adopt: Callable[[str], Awaitable[str]] | None,
) -> tuple[str, str]:
    """The document the agent's `compile` builds, or why it builds none.

    Returns `(name, refusal)`, and exactly one of them says something
    when a name was given. A name already on the strip is its own answer.
    Any other is handed to `adopt`, which puts a root on the strip, or
    the root that reads a part, and says which; until it existed the tool
    refused every root the writer had closed, though the prompt calls
    every root a document. Without `adopt` the name is refused as before,
    because the session builds the document on screen for a name it does
    not know and the report would carry the wrong name.
    """
    if not named or named in documents():
        return named, ""
    reason = ""
    if adopt is not None:
        try:
            return await adopt(named), ""
        except (LookupError, ValueError, PermissionError) as error:
            reason = f" ({error})"
    known = ", ".join(documents()) or "none yet"
    return "", (f"{named} is not a document this project builds{reason}. "
                f"The documents are: {known}.")


def compile_report(document: str, payload: dict) -> str:
    """One line saying what a build did, and the errors under it.

    The agent used to hear "Built cleanly" whenever the error count was
    zero, while the log held every citation as undefined: warnings were
    never mentioned, so a build that produced a PDF full of question marks
    read as finished.  The counts are the answer now, and the name of the
    document, since a project can hold several and the tool builds one.
    """
    name = document or str(payload.get("document") or "") or "the document"
    if payload.get("outcome") == "timeout":
        return timeout_report(name, payload)
    if payload.get("outcome") not in (None, "ok", "errors"):
        return f"{name}: the build did not finish ({payload.get('outcome')})."
    counts = [f"{payload.get('errorCount', 0)} errors",
              f"{payload.get('warningCount', 0)} warnings"]
    cited = payload.get("undefinedCitations") or []
    referred = payload.get("undefinedReferences") or []
    if cited:
        counts.append(f"{len(cited)} undefined citations ({', '.join(cited[:5])}"
                      + (", ..." if len(cited) > 5 else "") + ")")
    if referred:
        counts.append(f"{len(referred)} undefined references")
    if payload.get("overfull"):
        counts.append(f"{payload['overfull']} overfull boxes")
    if payload.get("hiddenWarnings"):
        counts.append(f"{payload['hiddenWarnings']} warnings hidden by nexttex.toml")
    pages = payload.get("pages")
    head = f"{name}: " + (f"{pages} pages, " if pages else "")
    seconds = (payload.get("durationMs") or 0) / 1000
    line = head + ", ".join(counts) + f", {seconds:.1f} s"
    scope = payload.get("scope")
    if scope and scope != "full":
        # The agent's own build is never scoped, but a build the writer's
        # typing started can supersede it and hand it this result instead.
        line += (f". This build typeset only {scope} (\\includeonly), so the "
                 "page and warning counts are for that part; compile again "
                 "for the whole document")
    if payload.get("bibliographyStale"):
        line += ". The engine asked for the bibliography to be rerun; the next build will."
    if payload.get("recovered"):
        line += (f". {payload['recovered']}, so the build files were cleared and it was "
                 "built again from nothing; nothing in the source needs changing for that")
    if payload.get("joined"):
        line += (". This is the build that was already running, joined "
                 "rather than started again")
    errors = [d for d in payload.get("diagnostics", []) if d.get("severity") == "error"]
    if errors:
        line += "\n" + "\n".join(
            f"{d.get('file')}:{d.get('line')}, {d.get('message')}" for d in errors
        )
    return line


def ago(seconds: float) -> str:
    """A duration in the unit a person would say it in."""
    seconds = max(0.0, float(seconds))
    if seconds < 180:
        return f"{seconds:.0f} s"
    if seconds < 90 * 60:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"


def timeout_report(name: str, payload: dict) -> str:
    """What the agent hears when the watchdog stopped a build.

    It used to hear "the build did not finish (timeout)" and nothing
    else, and on the thesis it called `compile` five times in a row, each
    call starting the same full pass from nothing.  So this says how long
    the build ran, which limit stopped it and what that suggests, what
    PDF is left, and that the last finished build's problems are still
    in `compile_diagnostics`.
    """
    seconds = (payload.get("durationMs") or 0) / 1000
    line = f"{name}: the build was stopped after {ago(seconds)}"
    stalled = payload.get("stalledAfter")
    ceiling = payload.get("ceiling")
    if payload.get("stopped") == "stalled":
        line += (" because its build files had not changed for "
                 f"{ago(stalled) if stalled else 'too long'}, so it looked stuck: "
                 "look for what could hang it, such as a loop in a macro, a "
                 "package waiting for input or a figure that never finishes. "
                 "Compiling again will most likely stop the same way")
    elif payload.get("stopped") == "ceiling":
        line += (" because it was still running at the "
                 f"{ago(ceiling) if ceiling else 'longest a build may run'} limit, "
                 "though its files were still changing. Something is making "
                 "it repeat work, such as a rerun that never settles or a log "
                 "that grows without end")
    else:
        line += " before it finished"
    age = payload.get("pdfAge")
    if age is not None:
        line += (f". The PDF on disk is from the last build that finished, "
                 f"{ago(age)} ago, and compile_diagnostics still lists that "
                 "build's problems")
    elif "pdfAge" in payload:
        line += ". There is no PDF from an earlier build"
    if payload.get("joined"):
        line += (". This was the build already running, joined rather than "
                 "started again")
    return line + "."


def build_status_lines(status: list[dict]) -> list[str]:
    """The head of `compile_diagnostics`: for each document, a build that
    is running or waiting, a build the watchdog stopped, and the newest
    build that finished, with its counts and how long ago.

    Without it the tool listed problems and never said which build they
    came from, so after a stopped build the agent could not tell a stale
    list from a fresh one, and while a build ran it could not tell that
    one was running.
    """
    lines: list[str] = []
    for item in status:
        name = str(item.get("document") or "the document")
        if item.get("queued"):
            lines.append(f"{name}: a build is waiting for its turn.")
        elif item.get("running") is not None:
            lines.append(
                f"{name}: a build has been running for {ago(item['running'])}; "
                "ask again once it ends to see what it found."
            )
        stopped = item.get("timedOut")
        if stopped:
            why = {"stalled": "it stopped making progress",
                   "ceiling": "it ran past the limit"}.get(
                       str(stopped.get("stopped") or ""), "it did not finish")
            lines.append(
                f"{name}: the newest build was stopped {ago(item.get('timedOutAgo') or 0)} "
                f"ago because {why}, after {ago((stopped.get('durationMs') or 0) / 1000)}."
            )
        finished = item.get("finished")
        if finished:
            report = compile_report(name, finished).split("\n", 1)[0]
            lines.append(
                f"Last finished build, {ago(item.get('finishedAgo') or 0)} ago: {report}."
                if not report.endswith(".") else
                f"Last finished build, {ago(item.get('finishedAgo') or 0)} ago: {report}"
            )
    return lines
