"""The documents name things, and the things have to exist.

Every document in this repository is full of file paths, HTTP routes and
environment variables, written as running prose rather than as a reference
table. That is deliberate and it is why they are worth reading, but it means
a rename moves the code and leaves a document quietly describing a world
that no longer exists. Nothing looked, which is the same failure that let
three hundred em dashes and a stale palette accumulate, and the fix is the
same shape: something that looks on every run.

These are not tests of the prose. A sentence can be wrong in ways no test
can see, and the way to catch that is still to read the passage next to the
code. What is checked here is only the part that is mechanical: a name that
is written as a name.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parent.parent

DOCUMENTS = [
    "README.md",
    "TRACKER.md",
    "ROADMAP.md",
    "REVIEW.md",
    "docs/architecture.md",
    "docs/design.md",
    "docs/testing.md",
    "docs/first-session.md",
    "docs/guide.md",
    "docs/texbang-guide.md",
    "docs/keyboard.md",
    "docs/project-context.md",
    "docs/bug-reports.md",
    "docs/style-guide.md",
    "CLAUDE.md",
]

# Paths that are real and are not in this repository, each for its own
# reason. Anything not listed here has to exist, so adding to this list is a
# deliberate act rather than a way past a failure.
NOT_OURS = {
    # Inside a writer's own project or their own state directory, created at
    # runtime. `.nexttex/` is gitignored precisely so none of this is here.
    ".nexttex/collab/share.json",
    "shares/",
    ".nexttex/dictionary.txt",
    ".nexttex/previews.json",
    # Examples of what a writer's project holds, in the passage about the
    # agent drawing a figure from a dataset.
    "figures/plot.png",
    "scripts/figure.py",
    # A URL path being discussed, not a file on disk.
    "/logo.svg",
    # Claude Code's own configuration, in the writer's home or in a project
    # they have opened. The review names it where it explains what the agent
    # reads; nothing in this repository writes it.
    ".claude/settings.json",
    # The per-machine companion to `CLAUDE.md`: Claude Code reads it beside
    # the tracked file, and it is gitignored, so it exists only on the
    # machine that wrote it and never where CI runs this test.
    "CLAUDE.local.md",
}

# `yml` joined the list late: the four workflows had been named in the
# documents for weeks with nothing checking the names.
NAMED_FILE = re.compile(
    r"`([A-Za-z0-9_./-]+\.(?:py|ts|tsx|css|json|sh|ps1|md|html|svg|ico|png|txt|yml|yaml))`"
)
NAMED_ROUTE = re.compile(r"`(/api/[A-Za-z0-9_/{}.-]+)`")
NAMED_VARIABLE = re.compile(r"\b(?:NEXTTEX|TEXBANG)_[A-Z0-9_]+")


def documents() -> list[tuple[str, str]]:
    # A review's findings are in REVIEW.md only while a fix run works
    # through them; the file is deleted when the last is fixed.
    return [(name, (ROOT / name).read_text(encoding="utf-8")) for name in DOCUMENTS
            if name != "REVIEW.md" or (ROOT / name).exists()]


def test_every_file_a_document_names_is_there():
    """Only names carrying a directory, because a bare `store.ts` is usually
    prose about a module rather than a path, and there are two of some of
    those."""
    missing = []
    for name, text in documents():
        for found in sorted(set(NAMED_FILE.findall(text))):
            if "/" not in found or found in NOT_OURS:
                continue
            if not (ROOT / found).exists():
                missing.append(f"{name} names {found}")
    assert not missing, "\n".join(missing)


def _routes() -> set[str]:
    """Read the real FastAPI HTTP and WebSocket routing table, not regexes."""
    from server import main as server_main
    from server.acl import collect_api_routes
    from starlette.routing import WebSocketRoute

    placeholder = re.compile(r"\{[^}]+\}")
    found = {
        placeholder.sub("{}", path)
        for _method, path in collect_api_routes(server_main.app)
    }
    for route in server_main.app.routes:
        if isinstance(route, WebSocketRoute) and route.path.startswith("/api/"):
            found.add(placeholder.sub("{}", route.path))
    return found


def test_every_route_a_document_names_is_served():
    """A renamed route is the worst of these to get wrong: the document reads
    like instructions, and following them gets a 404 rather than a hint that
    the name has moved."""
    placeholder = re.compile(r"\{[^}]+\}")
    served = _routes()
    assert served, "no routes found, so this test is not testing anything"

    wrong = []
    for name, text in documents():
        for found in sorted(set(NAMED_ROUTE.findall(text))):
            shape = placeholder.sub("{}", found)
            if shape in served or shape.rstrip("/") in served:
                continue
            wrong.append(f"{name} names {found}")
    assert not wrong, "\n".join(wrong)


def test_every_variable_a_document_names_is_read_somewhere():
    """`NEXTTEX_*` and `TEXBANG_*` form this application's configuration
    surface, so a document naming one that nothing reads is telling somebody
    to set a variable that will do nothing at all, silently."""
    code = []
    for pattern in ("nexttex", "server", "texbang", "scripts", "bench", "e2e", "tests"):
        base = ROOT / pattern
        for directory, folders, files in os.walk(base):
            # Playwright removes trace directories as workers finish.
            # Prune generated trees before traversal, even on Python 3.10.
            folders[:] = [f for f in folders if f not in {"node_modules", "test-results", "playwright-report"}]
            for name in files:
                path = Path(directory) / name
                if path.suffix in {".py", ".ts", ".tsx", ".sh", ".ps1"}:
                    code.append(path.read_text(encoding="utf-8", errors="ignore"))
    cli_script = ROOT / "texbang_cli.py"
    if cli_script.is_file():
        code.append(cli_script.read_text(encoding="utf-8", errors="ignore"))
    for path in (ROOT / "frontend" / "src").rglob("*.ts*"):
        code.append(path.read_text(encoding="utf-8", errors="ignore"))
    defined = set(NAMED_VARIABLE.findall("\n".join(code)))
    assert defined, "no variables found, so this test is not testing anything"

    unknown = []
    for name, text in documents():
        for found in sorted(set(NAMED_VARIABLE.findall(text))):
            if found not in defined:
                unknown.append(f"{name} names {found}")
    assert not unknown, "\n".join(unknown)


def test_the_benchmark_table_quotes_the_budgets_that_are_set():
    """The guide's table has a budget column, and it is a transcription.

    The table lived in the README until the redesign of 1 October 2026,
    which moved the long account of the build into `docs/guide.md`.

    It was wrong: the interface bundle was listed against 782 kB when
    `bench/thresholds.json` had held 800 since the agent panel rework, so a
    reader comparing the two numbers in that row was comparing a measurement
    from one run against a budget from an older one. Only the budget column
    is checked. The measured column is a measurement and will differ on
    every machine, which is the point of it being labelled measured.
    """
    import json

    thresholds = json.loads((ROOT / "bench" / "thresholds.json").read_text())
    readme = (ROOT / "docs" / "guide.md").read_text(encoding="utf-8")

    def cell(key: str) -> str:
        """The budget as the table writes it.

        The table is read by a person, so a budget of 4000 ms is written as
        `4 s`. That is the only rule, and deriving the expected string rather
        than listing it is the whole point: a hardcoded expectation would
        just be a second transcription, green while the README and the
        thresholds disagreed with each other.
        """
        value = thresholds[key]
        if key.endswith("_kb"):
            return f"{value:g} kB"
        if value >= 1000 and value % 1000 == 0:
            return f"{value // 1000:g} s"
        return f"{value:g} ms"

    rows = {
        "Chapter build, as an edit triggers": "compile.chapter_ms",
        "Full build with `biber`": "compile.full_ms",
        "Full symbol scan": "symbols.scan_ms",
        "Symbol lookup, cached": "symbols.cached_ms",
        "Opening a project": "project.open_ms",
        "Recording a version": "history.record_ms",
        "Rebuilding a transcript": "transcript.items_ms",
        "Project file tree": "project.tree_ms",
        "A collaborator's edit, applied": "collab.ingest_ms",
        "A settled edit written to disk": "collab.edit_to_disk_ms",
        "The same, with its version recorded": "collab.edit_to_disk_with_history_ms",
        "Whole project as a zip": "download.zip_ms",
        "Interface bundle": "bundle.initial_kb",
    }
    for label, key in rows.items():
        assert key in thresholds, f"{key} is no longer a budget"
        row = next(
            (line for line in readme.splitlines() if line.startswith(f"| {label} |")),
            None,
        )
        assert row, f"the benchmark table no longer has a row for {label}"
        stated = row.rstrip().rsplit("|", 2)[1].strip()
        assert stated == cell(key), (
            f"{label}: the table says {stated}, thresholds.json says {cell(key)}"
        )


def test_the_two_places_that_quote_a_tier_time_agree():
    """R-007. `scripts/check.sh` and `docs/testing.md` both tell a reader
    how long the tiers take, and they drifted apart and away from the
    truth: the header said the Python tier took seven seconds when it took
    a hundred and thirty-six, and the guide said the fast tier took twenty
    seconds when it took nearly three minutes.

    A measured number cannot be checked from here, since it depends on the
    machine. What can be checked is that the two files say the same thing,
    which is the failure that let them drift by an order of magnitude in
    different directions without anybody noticing.
    """
    script = (ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
    guide = (ROOT / "docs" / "testing.md").read_text(encoding="utf-8")

    for phrase in ("about nine minutes", "about five"):
        assert phrase in script, f"check.sh no longer says {phrase!r}"
    for phrase in ("about five minutes", "about fifteen minutes"):
        assert phrase in guide, f"docs/testing.md no longer says {phrase!r}"

    # The browser tier is the bulk of `--all`, so the two files' figures
    # have to be consistent with each other: nine minutes of browser and
    # five of the fast tier inside fifteen of everything, as measured on 29
    # September 2026 at six workers sharing a server each, where the same
    # tier had taken an hour at two (Q-041 had found twelve become
    # twenty-two before that).
    assert "about fifteen minutes" in guide and "about nine minutes" in script


def test_the_file_row_menu_in_the_design_document_is_the_menu_that_is_built():
    """R-075 and R-117. Section 5's list of the file row's menu has drifted
    twice, and the second time was inside the correction for the first.

    The paragraph is checked rather than merely read because it is the one
    passage in this document that has now been wrong three times: it named
    a Duplicate that was never built, then said Duplicate was never built
    after it had been, and all the while omitted the one item on that menu
    a writer cannot undo.
    """
    design = (ROOT / "docs" / "design.md").read_text(encoding="utf-8")
    tree = (ROOT / "frontend" / "src" / "panes" / "FileTree.tsx").read_text(
        encoding="utf-8"
    )

    assert "delete version history" in design.lower(), (
        "section 5 lists the row menu without the item that destroys history"
    )
    assert '["purge",' in tree and "Delete version history" in tree, (
        "the row menu no longer has the item section 5 promises"
    )
    assert "Duplicate was specified and never built" not in design, (
        "the design document still says Duplicate was never built; it is on "
        "the tab strip"
    )


def test_the_welcome_message_has_as_many_buttons_as_the_document_claims():
    """R-117. Two passages count them, and a third button was added
    without either being touched."""
    design = (ROOT / "docs" / "design.md").read_text(encoding="utf-8")
    welcome = (ROOT / "frontend" / "src" / "welcome.ts").read_text(encoding="utf-8")

    built = welcome.count("label:")
    assert built == 3, f"welcome.ts now offers {built} buttons"
    for claim in ("three paragraphs and two buttons", "its two instructions as"):
        assert claim not in design, (
            f"the design document still says {claim!r} about the welcome message"
        )


def test_the_measured_bundle_in_the_readme_is_close_to_the_one_on_disk():
    """R-076. The budget column of that table has been checked since
    `1143527`; the measured column in the same row has not, and it drifted.

    Every other measured figure in the table belongs to the machine that
    took it and cannot be checked from here. This one does not: it is the
    size of `frontend/dist`, so it is the same number wherever it is read,
    and it was 788.0 in the README against 791.7 on disk. The table has
    been in `docs/guide.md` since the README redesign of 1 October 2026.

    Skipped when there is no build, because the fast tier does not make
    one and a test that fails for the absence of an artefact it did not
    ask for is a test people learn to ignore.
    """
    from bench import bench

    measured = bench.bundle_size()
    if measured is None:
        pytest.skip("frontend/dist has not been built")

    readme = (ROOT / "docs" / "guide.md").read_text(encoding="utf-8")
    row = next(
        (line for line in readme.splitlines() if line.startswith("| Interface bundle |")),
        None,
    )
    assert row, "the benchmark table no longer has an interface bundle row"
    stated = float(row.split("|")[2].strip().removesuffix(" kB"))
    on_disk = measured["median"]
    # Half a percent, not one. The drift that prompted this was 788.0
    # against 791.7, which is 0.47 percent, so a one percent tolerance
    # would have been green for exactly the fault it was written for. The
    # figure is machine-independent, so the only slack it needs is the
    # rounding to a tenth of a kilobyte.
    assert abs(stated - on_disk) / on_disk < 0.005, (
        f"docs/guide.md says {stated} kB and frontend/dist is {on_disk} kB"
    )


# --- the guide's index, and every anchor ------------------------------------


def _readme_index():
    """The generator, imported by path: `scripts/` is not a package."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "readme_index", ROOT / "scripts" / "readme_index.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


#: The documents a reader follows anchors through: the README, and the
#: three documents its long sections moved into on 1 October 2026.
ANCHORED = ["README.md", "docs/guide.md", "docs/keyboard.md"]


def _anchors(module, path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    anchors = {module.slug(title) for _level, title in module.headings(text)}
    # A `#` title and a `####` heading are not in the index; each still has
    # an anchor.
    anchors |= {
        module.slug(line.lstrip("#"))
        for line in text.splitlines()
        if re.match(r"^(#|####) ", line)
    }
    return anchors


def test_every_link_within_the_readme_reaches_a_heading():
    """A `#anchor` was the one kind of link nothing checked.

    Since the README redesign of 1 October 2026 most of its links point
    into another document, `docs/guide.md#the-agent` say, so a link with a
    file and an anchor is followed to that file's headings too.
    """
    module = _readme_index()
    missing = []
    for name in ANCHORED:
        path = ROOT / name
        text = path.read_text(encoding="utf-8")
        for target, anchor in re.findall(r"\]\(([^)#\s]*)#([^)\s]+)\)", text):
            if target.startswith("http"):
                continue
            where = (path.parent / target).resolve() if target else path
            if not where.exists():
                missing.append(f"{name} -> {target} (no such file)")
                continue
            if anchor not in _anchors(module, where):
                missing.append(f"{name} -> {target or name}#{anchor}")
    assert not missing, "links to headings that are not there: " + ", ".join(missing)


def test_the_guide_index_names_every_section_in_order():
    """The index is generated, so it can be checked rather than trusted.

    It was the README's until the redesign of 1 October 2026, which left
    the README short enough for GitHub's own outline and moved the long
    sections, and the need for an index, into `docs/guide.md`.
    """
    module = _readme_index()
    text = (ROOT / "docs" / "guide.md").read_text(encoding="utf-8")
    assert module.current(text) == module.wanted(text), (
        "the guide's Contents index is behind its headings; "
        "run scripts/readme_index.py"
    )


def test_every_primitive_the_style_guide_lists_is_exported_by_the_kit():
    """The style guide's table of the kit is what a later session builds
    from, so a primitive it names has to exist, in the file it names, as an
    export.  The table's first cell holds the names in backticks and the
    second the file under `frontend/src/ui/`."""
    guide = (ROOT / "docs" / "style-guide.md").read_text(encoding="utf-8")
    rows = [line for line in guide.splitlines() if line.startswith("| `")]
    assert rows, "the guide's kit table was not found"
    missing = []
    for row in rows:
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        if len(cells) < 2 or not cells[1].endswith(".tsx`"):
            continue
        names = re.findall(r"`([A-Za-z]+)`", cells[0])
        module = ROOT / "frontend" / "src" / "ui" / cells[1].strip("`")
        if not module.exists():
            missing.append(f"{cells[1]} is not in the kit")
            continue
        source = module.read_text(encoding="utf-8")
        for name in names:
            if not re.search(rf"export (?:const|function) {name}\b", source):
                missing.append(f"{name} is not exported by {cells[1]}")
    assert not missing, "\n".join(missing)


def test_every_mcp_tool_is_documented_in_texbang_guide():
    """Every MCP tool exposed by `texbang/mcp_server.py` must be documented in
    `docs/texbang-guide.md`, and the guide must not name nonexistent tools."""
    from texbang.mcp_server import TOOLS_SPEC

    guide = (ROOT / "docs" / "texbang-guide.md").read_text(encoding="utf-8")
    code_tools = {tool["name"] for tool in TOOLS_SPEC}
    doc_tools = set(re.findall(r"`(texbang_[a-z0-9_]+)`", guide))
    assert doc_tools == code_tools, (
        f"MCP tool mismatch: undocumented={sorted(code_tools - doc_tools)}, "
        f"phantom={sorted(doc_tools - code_tools)}"
    )


def test_cli_flags_and_subcommands_in_docs_exist():
    """Documented CLI flags on `server/run.py` and subcommands on
    `texbang_cli.py` must stay in sync with the real argument parsers."""
    from server.run import build_arg_parser

    guide = (ROOT / "docs" / "texbang-guide.md").read_text(encoding="utf-8")
    parser = build_arg_parser()
    known_flags = set(parser._option_string_actions.keys())
    for flag in ("--host", "--port", "--instance", "--version", "--report", "--log-to-state"):
        assert flag in known_flags, f"server/run.py missing documented flag {flag}"
        assert f"`{flag}`" in guide, f"docs/texbang-guide.md omits server/run.py flag {flag}"

    cli_source = (ROOT / "texbang_cli.py").read_text(encoding="utf-8")
    defined_cmds = set(re.findall(r'sub\.add_parser\("([a-z0-9-]+)"', cli_source))
    assert defined_cmds == {"init-admin", "invite", "list-users", "backup"}
    for cmd in sorted(defined_cmds):
        assert f"./texbang-cli {cmd}" in guide, (
            f"docs/texbang-guide.md omits ./texbang-cli subcommand {cmd}"
        )
