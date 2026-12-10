"""When the preview waits longer.

The rule: a half-typed equation is not an error.  Reporting it as one while
the writer is still typing it is the most irritating thing a live preview
can do, so the build waits until the construct closes.
"""

from pathlib import Path

from server.session import mid_construct

SETTLED = r"""\documentclass{article}
\begin{document}
The gap is $\Delta E$ and the rate is $k$.
\begin{equation}
  E = mc^2
\end{equation}
\end{document}
"""


def test_a_finished_document_is_not_held():
    assert mid_construct(SETTLED) is False


def test_an_unclosed_dollar_holds_the_build():
    assert mid_construct(SETTLED.replace("$k$", "$k")) is True


def test_a_begin_without_its_end_holds_the_build():
    assert mid_construct(SETTLED.replace("\\end{equation}", "")) is True


def test_a_mismatched_environment_holds_the_build():
    assert mid_construct(SETTLED.replace("\\end{equation}", "\\end{align}")) is True


def test_an_escaped_dollar_is_not_a_delimiter():
    """A price is not the start of an equation."""
    assert mid_construct(SETTLED.replace("The gap", "It cost \\$5. The gap")) is False


def test_the_preamble_is_not_counted():
    """A package's own braces are not the writer's unfinished work."""
    assert mid_construct("\\usepackage{amsmath}\n" + SETTLED) is False


def test_temporary_files_are_not_announced_as_changes():
    """Several tools write through a sibling temp file. Telling the browser
    that main.tex.tmp.31337.abcdef changed makes it reload a path that has
    never existed."""
    import re

    source = (Path(__file__).resolve().parent.parent / "server" / "runtime.py").read_text()
    watcher = source[source.index("async def watch_projects"):source.index("async def reap_once")]
    assert '".tmp." in path.name' in watcher
    assert re.search(r'"\.nexttex-tmp",\s*"\.part",\s*"\.swp"', watcher)


def test_a_brace_without_its_partner_holds_the_build():
    """The thesis's writer was shown "File ended while scanning use of
    \\revised" from a build that ran while a brace was half deleted."""
    assert mid_construct(SETTLED.replace("rate is", "rate \\revised{is")) is True


def test_braces_in_comments_verbatim_and_escapes_are_not_counted():
    held = SETTLED.replace(
        "The gap",
        "A set \\{x\\} % an open { in a comment\n"
        "\\verb|{| and \\begin{verbatim}\n{{\n\\end{verbatim}\nThe gap",
    )
    assert mid_construct(held) is False


def test_a_chapter_without_a_document_of_its_own_is_counted_whole():
    assert mid_construct("\\section{One}\nSee \\emph{this.\n") is True
    assert mid_construct("\\section{One}\nSee \\emph{this}.\n") is False
