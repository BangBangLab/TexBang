"""The writing instructions, and what overrides them."""

from nexttex.agent import SYSTEM_PROMPT, VOICE_PRECEDENCE, ProjectAgent


def agent(tmp_path, voice: bool):
    project = tmp_path / "p"
    (project / ".nexttex").mkdir(parents=True)
    return ProjectAgent(
        project,
        project / ".nexttex",
        context_prompt=lambda: "## The author's writing voice\n\nShort sentences.",
        has_voice=lambda: voice,
    )


def test_the_prompt_names_the_tells_it_is_trying_to_avoid():
    for tell in ("delve", "It is important to note", "plays a crucial role"):
        assert tell in SYSTEM_PROMPT


def test_it_asks_for_variation_not_just_correctness():
    assert "Vary their length" in SYSTEM_PROMPT
    assert "Let paragraphs be different lengths" in SYSTEM_PROMPT


def test_a_voice_description_is_told_to_win(tmp_path):
    options = agent(tmp_path, voice=True)._options()
    assert VOICE_PRECEDENCE in options.system_prompt
    assert "the author's voice wins" in options.system_prompt


def test_without_one_the_precedence_note_is_not_paid_for(tmp_path):
    options = agent(tmp_path, voice=False)._options()
    assert VOICE_PRECEDENCE not in options.system_prompt


def test_a_distillation_says_where_to_put_what_it_writes(tmp_path):
    """Nothing downstream can read a summary that was only spoken.  The
    prompt asked for the text and never named a file, so the model replied
    in the chat, the summary was never written, and the panel went on saying
    the documents still needed reading."""
    from nexttex.context import ProjectContext

    context = ProjectContext(tmp_path / "state")
    context.add("style", "handbook.txt", b"Margins are 1.5 inches on the left.")
    prompt, output = context.distillation_request("style")
    assert str(output) in prompt
    assert "Write" in prompt
    assert output == context.style_summary


def test_a_voice_distillation_names_its_own_file(tmp_path):
    from nexttex.context import ProjectContext

    context = ProjectContext(tmp_path / "state")
    context.add("voice", "paper.txt", b"We measured the gap and found it small.")
    prompt, output = context.distillation_request("voice")
    assert str(output) in prompt
    assert output == context.voice_summary


# --- the two rules with no exceptions -------------------------------------
#
# Standing instructions, not preferences: an em dash is banned outright, and
# a paragraph is one line in the file. Both are asserted against every agent
# that writes, because the guidance used to live in the Claude agent's
# prompt and nowhere else -- so choosing OpenAI in the settings card quietly
# chose a different standard of prose from the same button.

from nexttex.openai_agent import SYSTEM_PROMPT as OPENAI_PROMPT  # noqa: E402
from nexttex.writing import PROSE                                # noqa: E402

WRITING_AGENTS = {"claude": SYSTEM_PROMPT, "openai": OPENAI_PROMPT}


def test_every_agent_is_told_not_to_use_an_em_dash():
    for name, prompt in WRITING_AGENTS.items():
        assert "Never use an em dash" in prompt, name


def test_every_agent_is_told_a_paragraph_is_one_line():
    for name, prompt in WRITING_AGENTS.items():
        assert "Write each paragraph as one line" in prompt, name
        # The reason, not just the rule: a rule with a reason survives being
        # weighed against something else, and this one is weighed against
        # "match the document's existing conventions" on every edit.
        assert "reflow" in prompt, name


def test_every_agent_gets_the_same_writing_standard():
    """One copy, so the two cannot drift apart again."""
    for name, prompt in WRITING_AGENTS.items():
        assert PROSE in prompt, name


def test_the_rules_do_not_use_the_thing_they_ban():
    """A prompt containing an em dash is telling and showing different things."""
    assert "—" not in PROSE
    for name, prompt in WRITING_AGENTS.items():
        assert "—" not in prompt, name


def test_a_voice_description_cannot_lift_them(tmp_path):
    """`VOICE_PRECEDENCE` hands the author's voice the last word, which
    would otherwise hand it these two as well."""
    options = agent(tmp_path, voice=True)._options()
    assert "no exceptions are the exception" in options.system_prompt


def test_a_project_cannot_add_tool_servers_of_its_own(tmp_path):
    """R-056. A project is somebody else's data.

    The SDK reads a `.mcp.json` from the working directory unless told not
    to, and the working directory is the project root. A file in a project
    naming a program to run is the same class of thing as a `nexttex.toml`
    naming a compiler, which this app validates rather than trusts, and the
    tools it would add arrive inside the session with whatever the fence
    happens to make of names it has never seen.
    """
    options = agent(tmp_path, voice=False)._options()

    assert options.strict_mcp_config is True


def test_the_compile_tool_reports_the_counts_and_refuses_an_unknown_document(tmp_path):
    """The agent heard "Built cleanly" while every citation was a question
    mark, and it could only ever build the document on screen."""
    import asyncio

    from nexttex.compile import CompileResult, Outcome
    from nexttex.latexlog import Diagnostic, ParsedLog

    built: list[str | None] = []

    async def compile_now(document=None):
        built.append(document)
        log = ParsedLog(pages=12)
        log.diagnostics.append(Diagnostic(
            severity="warning",
            message="Citation `smith2020' on page 1 undefined on input line 4.",
        ))
        return CompileResult(Outcome.OK, log, None, 1.2, "full", "full")

    subject = ProjectAgent(
        tmp_path, tmp_path / ".nexttex", compile_now=compile_now,
        documents=lambda: ["main.tex", "esi.tex"],
        diagnostics=lambda: [
            {"severity": "error", "file": "main.tex", "line": 3,
             "message": "Missing $ inserted.", "document": "main.tex"},
            {"severity": "warning", "file": "esi.tex", "line": 9,
             "message": "Overfull \\hbox (3pt too wide)", "document": "esi.tex"},
        ],
    )
    found = {"compile": subject.compile_tool,
             "compile_diagnostics": lambda args: _sync(subject.diagnostics_tool(args))}

    answer = asyncio.run(found["compile"]({"document": "esi.tex"}))
    assert built == ["esi.tex"]
    assert answer["content"][0]["text"] == (
        "esi.tex: 12 pages, 0 errors, 1 warnings, 1 undefined citations (smith2020), 1.2 s"
    )
    refused = asyncio.run(found["compile"]({"document": "nope.tex"}))
    assert built == ["esi.tex"]
    assert "nope.tex is not a document this project builds" in refused["content"][0]["text"]

    grouped = asyncio.run(found["compile_diagnostics"]({}))["content"][0]["text"]
    assert grouped.splitlines() == [
        "main.tex:",
        "  error: main.tex:3, Missing $ inserted.",
        "esi.tex:",
        "  warning: esi.tex:9, Overfull \\hbox (3pt too wide)",
    ]


def test_the_compile_tool_puts_a_closed_root_on_the_strip_and_builds_it(tmp_path):
    """After a restart the strip held only main.tex, and `compile` refused
    the resume beside it that it had built four days before. The tool asks
    the session to adopt a name it does not hold and builds what comes
    back; a path that leaves the project is still refused."""
    import asyncio

    from nexttex.compile import CompileResult, Outcome
    from nexttex.latexlog import ParsedLog

    strip = ["main.tex"]
    built: list[str | None] = []

    async def compile_now(document=None):
        built.append(document)
        return CompileResult(Outcome.OK, ParsedLog(pages=2), None, 0.3, "full", "full")

    async def adopt(name):
        if name.startswith(".."):
            raise PermissionError(f"path escapes the project: {name}")
        strip.append(name)
        return name

    subject = ProjectAgent(tmp_path, tmp_path / ".nexttex", compile_now=compile_now,
                           documents=lambda: list(strip), adopt_document=adopt)
    named = "35-xai/xai-resume.tex"
    answer = asyncio.run(subject.compile_tool({"document": named}))
    assert built == [named] and strip == ["main.tex", named]
    assert answer["content"][0]["text"].startswith(f"{named}: 2 pages")
    refused = asyncio.run(subject.compile_tool({"document": "../elsewhere.tex"}))
    assert built == [named]
    assert "path escapes the project" in refused["content"][0]["text"]


async def _sync(value):
    return value


def test_the_compile_tool_asks_for_a_clean_build_and_says_when_one_recovered(tmp_path):
    """An agent that meets a damaged `.aux` used to try to delete it, and
    Claude Code refuses a write to a file named `aux`; `clean` asks
    NextTex to do it.  A build that recovered on its own says so, so the
    agent does not look for the fault in the writer's source."""
    import asyncio

    from nexttex.compile import CompileResult, Outcome
    from nexttex.latexlog import ParsedLog

    asked: list[dict] = []

    async def compile_now(**kwargs):
        asked.append(kwargs)
        return CompileResult(
            Outcome.OK, ParsedLog(pages=2), None, 1.0, "full", "full",
            recovered="si.aux was damaged",
        )

    subject = ProjectAgent(
        tmp_path, tmp_path / ".nexttex", compile_now=compile_now,
        documents=lambda: ["main.tex", "si.tex"],
    )

    answer = asyncio.run(subject.compile_tool({"document": "si.tex", "clean": True}))

    assert asked == [{"document": "si.tex", "clean": True}]
    text = answer["content"][0]["text"]
    assert "si.aux was damaged" in text
    assert "nothing in the source needs changing" in text
    asyncio.run(subject.compile_tool({}))
    assert asked[-1] == {}


def test_the_agent_is_told_never_to_run_the_engine_itself():
    """The reporting agent ran `bibtex main` in build/ by hand beside the
    builds NextTex was running."""
    from nexttex.agent import SYSTEM_PROMPT

    assert "Never run pdflatex" in SYSTEM_PROMPT
    assert "clean: true" in SYSTEM_PROMPT


def test_nexttex_s_own_tools_load_up_front(tmp_path):
    """A thesis's agent spent nine calls loading compile, remember and
    replace_range through ToolSearch before it could use them."""
    options = agent(tmp_path, voice=False)._options()
    assert options.env.get("ENABLE_TOOL_SEARCH") == "false"


def test_the_prompt_keeps_edits_of_the_writing_out_of_the_shell(tmp_path):
    """72 edits of a thesis's .tex files went through sed or a heredoc,
    past the check that the text being changed is still there."""
    options = agent(tmp_path, voice=False)._options()
    assert "never with sed, a Python" in options.system_prompt


def test_the_diagnostics_tool_lists_a_repeated_row_once(tmp_path):
    """The thesis's agent read main.tex lines 55, 89 and 154 twice in one
    listing (19 November 2026). The session no longer keeps the duplicate,
    and the tool drops one if it ever comes back."""
    row = {"severity": "warning", "file": "main.tex", "line": 55,
           "message": "Suppressing link with empty target", "document": "main.tex"}
    subject = ProjectAgent(tmp_path, tmp_path / ".nexttex",
                           diagnostics=lambda: [row, dict(row), {**row, "line": 89}])
    text = subject.diagnostics_tool({})["content"][0]["text"]
    assert text.splitlines() == [
        "main.tex:",
        "  warning: main.tex:55, Suppressing link with empty target",
        "  warning: main.tex:89, Suppressing link with empty target",
    ]


def test_compile_diagnostics_says_which_build_its_list_came_from(tmp_path):
    """After a stopped build the tool listed nothing and said the build was
    clean.  It now heads the list with the builds, and an empty list under
    a stopped build with nothing finished before it is not called clean."""
    from nexttex.agent import ProjectAgent

    stopped = {"document": "main.tex", "running": None, "queued": False,
               "timedOut": {"stopped": "stalled", "durationMs": 121_000},
               "timedOutAgo": 60.0, "finished": None, "finishedAgo": None}
    subject = ProjectAgent(tmp_path, tmp_path / ".nexttex",
                           diagnostics=lambda: [], build_status=lambda: [stopped])
    text = subject.diagnostics_tool({})["content"][0]["text"]
    assert text.splitlines() == [
        "main.tex: the newest build was stopped 60 s ago because it stopped "
        "making progress, after 121 s.",
        "No build has finished since the project was opened, so there is "
        "nothing to list yet.",
    ]

    finished = {**stopped, "finished": {"outcome": "ok", "durationMs": 118_000,
                                        "pages": 297, "errorCount": 0,
                                        "warningCount": 0},
                "finishedAgo": 600.0}
    subject.build_status = lambda: [finished]
    text = subject.diagnostics_tool({})["content"][0]["text"]
    assert text.splitlines()[-2:] == [
        "Last finished build, 10 min ago: main.tex: 297 pages, 0 errors, "
        "0 warnings, 118.0 s.",
        "The last finished build produced no errors or warnings.",
    ]
