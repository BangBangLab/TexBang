"""Telling the writer what went wrong, without a model.

The rule this defends: NextTex is a LaTeX editor before it is an AI tool,
and somebody running it with no agent at all must still be told where the
build broke and what the message means.
"""

import pytest

from nexttex.explain import RULES, annotate, explain, summarise


@pytest.mark.parametrize("message,expected", [
    ("! Undefined control sequence.", "A command LaTeX does not know"),
    ("! Missing $ inserted.", "Maths outside maths mode"),
    ("! Double superscript.", "Two superscripts or subscripts in a row"),
    ("! Extra alignment tab has been changed to \\cr.", "Too many columns in a table row"),
    ("! Misplaced alignment tab character &.", "An & outside a table"),
    ("! LaTeX Error: File `mhchem.sty' not found.", "A package that is not installed"),
    ("Fatal Package fontspec Error: The fontspec package requires either XeTeX or",
     "This package needs xelatex or lualatex"),
    ('! Package fontspec Error: The font "FandolSong" cannot be found.',
     "A font the document asks for is not available"),
    ("! LaTeX Error: File `figures/plot.png' not found.",
     "A file the document refers to is missing"),
    ("! LaTeX Error: Environment chemfig undefined.",
     "An environment LaTeX does not know"),
    ("! Too many }'s.", "Unbalanced braces"),
    ("Runaway argument?", "A command argument that never closed"),
    ("Citation `knuth1984' on page 1 undefined", "A citation with nothing behind it"),
    ("Reference `sec:results' on page 2 undefined", "A cross-reference with no label"),
    ("There were undefined references.", "Some references have not settled yet"),
    ("LaTeX Warning: Label `eq:one' multiply defined.", "The same label twice"),
    ("! Missing number, treated as zero.", "A length or count that is not a number"),
    ("! Illegal unit of measure (pt inserted).", "A measurement without a unit"),
    ("! LaTeX Error: Something's wrong--perhaps a missing \\item.",
     "Something inside a list that is not an item"),
    ("! Package inputenc Error: Unicode character — (U+2014)",
     "A character this font cannot set"),
    ("! LaTeX Error: Command \\note already defined.", "A command defined twice"),
    ("! LaTeX Error: Missing \\begin{document}.", "Text before the document starts"),
    ("! Emergency stop.", "LaTeX gave up"),
    ("Overfull \\hbox (12.0pt too wide) in paragraph at lines 4--6",
     "A line that runs into the margin"),
    ("Underfull \\hbox (badness 10000) in paragraph at lines 9--10",
     "A line stretched to fit"),
])
def test_the_errors_that_actually_happen_are_explained(message, expected):
    found = explain(message)
    assert found and found["title"] == expected


def test_every_rule_says_what_to_do_as_well_as_what_is_wrong():
    """A message that names a problem and stops is the thing this exists to
    replace."""
    for _pattern, title, detail, fix in RULES:
        assert detail.strip() and fix.strip(), title
        assert detail.endswith(".") and fix.endswith("."), title


@pytest.mark.parametrize("context, package", [
    ("l.12     \\toprule", "booktabs"),
    ("l.40 \\includegraphics[width=0.8\\linewidth]{figures/a.png}", "graphicx"),
    ("l.7 The value is \\SI{3}{\\metre}.", "siunitx"),
    ("l.9 See \\cref{fig:one}.", "cleveref"),
])
def test_an_undefined_command_a_package_defines_names_the_package(context, package):
    """A pasted booktabs table is \\toprule on the first build, and the
    general rule said to go and find the package; the context line TeX
    echoes says which command, and this says which package."""
    found = explain("Undefined control sequence", context)
    assert found and found["title"] == f"A command from the {package} package"
    assert f"\\usepackage{{{package}}}" in found["fix"]
    marked = annotate([{"severity": "error", "message": "Undefined control sequence", "context": context}])
    assert marked[0]["explain"]["title"] == found["title"]


def test_an_undefined_command_nobody_knows_gets_the_general_rule():
    found = explain("Undefined control sequence", "l.3 \\frobnicate{x}")
    assert found and found["title"] == "A command LaTeX does not know"


def test_something_unrecognised_is_left_alone_rather_than_guessed_at():
    assert explain("! Something nobody has ever seen before.") is None
    marked = annotate([{"severity": "error", "message": "nonsense here"}])
    assert "explain" not in marked[0]


def test_annotating_keeps_everything_the_editor_already_used():
    marked = annotate([
        {"severity": "error", "message": "! Undefined control sequence.",
         "file": "main.tex", "line": 12, "context": "\\usepacakge"},
    ])
    assert marked[0]["file"] == "main.tex" and marked[0]["line"] == 12
    assert marked[0]["context"] == "\\usepacakge"
    assert marked[0]["explain"]["title"] == "A command LaTeX does not know"


def test_the_summary_names_the_first_error_not_the_loudest():
    """TeX cascades: one unclosed brace makes every paragraph after it
    complain, and starting at the bottom of the list fixes noise.

    The list is in the order `parse` read the log, which is the order the
    engine met the errors in. This fixture used to be in the other order,
    which no real log produces: it was shaped that way to exercise a sort
    over `(file, line)` that has since been removed, because on more than
    one file that sort is alphabetical rather than document order.
    """
    found = summarise([
        {"severity": "error", "message": "! Too many }'s.",
         "file": "main.tex", "line": 40},
        {"severity": "error", "message": "! Emergency stop.",
         "file": "main.tex", "line": 300},
        {"severity": "warning", "message": "Overfull \\hbox",
         "file": "main.tex", "line": 4},
    ])
    assert found["line"] == 40
    assert found["headline"] == "Unbalanced braces"
    assert found["others"] == 1
    assert "fix this one and rebuild" in found["note"]


def test_the_summary_follows_the_log_and_not_the_alphabet():
    """This test used to assert the bug, and passed for a year.

    It was `test_the_summary_orders_by_file_then_line`, and it asserted
    that of an error in `chapters/02.tex` and one in `chapters/01.tex` the
    summary names the second, because `01` sorts before `02`. That is only
    the right answer when the filenames happen to sort into the order the
    document includes them in, which is true of the numbered chapters in
    this fixture and of nothing else. `main.tex` and `chapters/one.tex`
    sort the wrong way round, and the preamble is where a cascade almost
    always starts.

    The log's order is the engine's order, and the engine reads the
    document. So the answer is the first error in the list, and the
    fixture below is in the order a log would give them.
    """
    found = summarise([
        {"severity": "error", "message": "! Missing $ inserted.",
         "file": "chapters/01.tex", "line": 90},
        {"severity": "error", "message": "! Too many }'s.",
         "file": "chapters/02.tex", "line": 5},
    ])
    assert found["file"] == "chapters/01.tex"


def test_the_preamble_wins_over_a_chapter_that_sorts_before_it():
    """The case the old sort got backwards, and the one that matters.

    A broken preamble in `main.tex` makes every chapter complain. Sorted
    alphabetically, `chapters/one.tex` comes first and the writer is sent
    to fix a consequence.
    """
    found = summarise([
        {"severity": "error", "message": "! Undefined control sequence.",
         "file": "main.tex", "line": 5},
        {"severity": "error", "message": "! Undefined control sequence.",
         "file": "chapters/one.tex", "line": 2},
    ])
    assert found["file"] == "main.tex"


def test_a_build_with_no_errors_has_nothing_to_summarise():
    assert summarise([{"severity": "warning", "message": "Overfull \\hbox"}]) is None
    assert summarise([]) is None


def test_one_error_alone_does_not_claim_others_followed():
    found = summarise([
        {"severity": "error", "message": "! Missing $ inserted.",
         "file": "main.tex", "line": 12},
    ])
    assert found["others"] == 0 and found["note"] == ""


def test_the_error_to_start_from_is_the_first_one_the_engine_met():
    """Document order, which is what the docstring and the README both say.

    It was `min` over `(file, line)`, which is alphabetical by filename. A
    thesis whose preamble is broken in `main.tex` and whose chapter is
    broken as a consequence was told to start in `chapters/one.tex`,
    because `c` sorts before `m`. That is precisely backwards: the note
    beside it says the list below the first error is usually its own
    consequence.

    Nothing caught it because every test project has one file.
    """
    from nexttex.explain import summarise

    # The order `parse` produces: the engine read main.tex first.
    diagnostics = [
        {"severity": "error", "file": "main.tex", "line": 5,
         "message": "Undefined control sequence."},
        {"severity": "error", "file": "chapters/one.tex", "line": 2,
         "message": "Undefined control sequence."},
    ]

    start = summarise(diagnostics)
    assert start is not None
    assert start["file"] == "main.tex", (
        f"told to start in {start['file']}, which is alphabetical order"
    )
    assert start["line"] == 5
    assert start["others"] == 1


def test_a_warning_is_never_the_place_to_start():
    from nexttex.explain import summarise

    assert summarise([
        {"severity": "warning", "file": "a.tex", "line": 1, "message": "Overfull"},
    ]) is None


def test_a_build_report_names_the_document_and_counts_what_the_log_said():
    """The agent used to hear "Built cleanly" whenever the error count was
    zero, while every citation in the PDF was a question mark: warnings
    were never mentioned.  The counts are the answer now."""
    from nexttex.explain import compile_report

    payload = {
        "outcome": "ok", "durationMs": 1900, "pages": 28,
        "errorCount": 0, "warningCount": 3,
        "undefinedCitations": ["smith2020", "jones2021"],
        "undefinedReferences": [], "overfull": 1,
        "bibliographyStale": False, "diagnostics": [],
    }
    line = compile_report("cas_paper/x.tex", payload)
    assert line == (
        "cas_paper/x.tex: 28 pages, 0 errors, 3 warnings, "
        "2 undefined citations (smith2020, jones2021), 1 overfull boxes, 1.9 s"
    )
    assert "Built cleanly" not in line


def test_a_build_report_puts_the_errors_under_the_line():
    from nexttex.explain import compile_report

    payload = {
        "outcome": "errors", "durationMs": 400, "pages": None,
        "errorCount": 1, "warningCount": 0,
        "diagnostics": [
            {"severity": "error", "file": "main.tex", "line": 4, "message": "Missing $ inserted."},
        ],
    }
    assert compile_report("", payload) == (
        "the document: 1 errors, 0 warnings, 0.4 s\nmain.tex:4, Missing $ inserted."
    )


def test_a_build_that_did_not_finish_says_so():
    from nexttex.explain import compile_report

    assert compile_report("main.tex", {"outcome": "no_engine"}) == (
        "main.tex: the build did not finish (no_engine)."
    )
    assert compile_report("main.tex", {"outcome": "timeout"}) == (
        "main.tex: the build was stopped after 0 s before it finished."
    )


def test_the_summary_names_the_missing_package_file_its_card_installs():
    """Its fix says "the Install button here", so the card needs the file
    the button installs (13 November 2026, the laptop)."""
    found = summarise([
        {"severity": "error", "message": "LaTeX Error: File `newtxtext.sty' not found.",
         "file": "formatting.tex", "line": None},
        {"severity": "error", "message": "Emergency stop.", "file": "formatting.tex", "line": 37},
    ])
    assert found["missingFile"] == "newtxtext.sty"
    assert summarise([
        {"severity": "error", "message": "! Missing $ inserted.", "file": "main.tex", "line": 1},
    ])["missingFile"] == ""


def test_a_build_report_says_when_it_typeset_only_part_of_the_document():
    """The thesis's agent was told "95 pages, 0 errors" for a 310-page
    thesis: the build was an `\\includeonly` slice of the chapter the writer
    had open, and the report said nothing about that (19 November 2026)."""
    from nexttex.explain import compile_report

    payload = {
        "outcome": "ok", "durationMs": 2000, "pages": 95, "scope": "chapters/04",
        "errorCount": 0, "warningCount": 2, "diagnostics": [],
    }
    line = compile_report("main.tex", payload)
    assert line.startswith("main.tex: 95 pages, 0 errors, 2 warnings, 2.0 s. ")
    assert "only chapters/04" in line and "whole document" in line
    assert "only" not in compile_report("main.tex", {**payload, "scope": "full"})


def test_a_stopped_build_says_how_long_why_and_what_pdf_is_left():
    """"main.tex: the build did not finish (timeout)." was all the agent
    heard, and it compiled again five times; now it hears the time, the
    limit, what that limit suggests, and the age of the PDF left."""
    from nexttex.explain import compile_report

    stalled = compile_report("main.tex", {
        "outcome": "timeout", "durationMs": 121_000, "stopped": "stalled",
        "stalledAfter": 120, "ceiling": 1200, "pdfAge": 420,
    })
    assert stalled.startswith("main.tex: the build was stopped after 121 s")
    assert "had not changed for 120 s" in stalled
    assert "7 min ago" in stalled and "compile_diagnostics" in stalled
    assert "most likely stop the same way" in stalled

    ceiling = compile_report("main.tex", {
        "outcome": "timeout", "durationMs": 1_200_000, "stopped": "ceiling",
        "ceiling": 1200, "pdfAge": None,
    })
    assert "20 min limit" in ceiling and "no PDF from an earlier build" in ceiling


def test_a_joined_build_says_it_was_joined():
    from nexttex.explain import compile_report

    line = compile_report("main.tex", {
        "outcome": "ok", "durationMs": 118_000, "pages": 297,
        "errorCount": 0, "warningCount": 2, "joined": True,
    })
    assert line.startswith("main.tex: 297 pages, 0 errors, 2 warnings, 118.0 s")
    assert "already running, joined" in line


def test_the_build_status_names_the_running_stopped_and_finished_builds():
    from nexttex.explain import build_status_lines

    lines = build_status_lines([{
        "document": "main.tex", "running": 95.0, "queued": False,
        "timedOut": {"stopped": "stalled", "durationMs": 121_000},
        "timedOutAgo": 300.0,
        "finished": {"outcome": "ok", "durationMs": 118_000, "pages": 297,
                     "errorCount": 0, "warningCount": 12},
        "finishedAgo": 900.0,
    }, {"document": "si.tex", "running": None, "queued": True,
        "timedOut": None, "finished": None}])

    assert lines == [
        "main.tex: a build has been running for 95 s; ask again once it "
        "ends to see what it found.",
        "main.tex: the newest build was stopped 5 min ago because it stopped "
        "making progress, after 121 s.",
        "Last finished build, 15 min ago: main.tex: 297 pages, 0 errors, "
        "12 warnings, 118.0 s.",
        "si.tex: a build is waiting for its turn.",
    ]
