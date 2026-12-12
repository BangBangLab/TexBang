import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from nexttex import submission_text, webbuild
from nexttex.project import Project


def test_render_uses_expanded_text_and_the_presentation_tex():
    converted = ET.fromstring(r'''<document xmlns="http://dlmf.nist.gov/LaTeXML">
      <title><text font="bold">Atlas</text> for papers</title>
      <abstract>
        <p><text font="bold">Atlas</text> uses <emph>short</emph> text and
        <Math mode="inline" tex="\lVert x\rVert" content-tex="\Norm{x}"/> and
        <Math mode="inline" tex="+\mathdollar 1.67"/>.</p>
        <p>See <ref href="https://example.org/a_(b)">the method</ref> and <text font="typewriter">a_b</text>.</p>
        <equation><Math mode="display" tex="\frac{1}{x}-\mathdollar 2.50"/></equation>
      </abstract>
      <section><title>Body</title><ERROR>\bodyCommand</ERROR></section>
    </document>''')
    assert submission_text._render(converted, "title") == {"text": "Atlas for papers", "formulas": []}
    abstract = submission_text._render(converted, "abstract")
    assert abstract["text"] == (
        r"**Atlas** uses *short* text and $\lVert x\rVert$ and $+\$1.67$." "\n\n"
        "See [the method](<https://example.org/a_(b)>) and `a_b`.\n\n"
        "$$\n" r"\frac{1}{x}-\$2.50" "\n$$"
    )
    assert abstract["formulas"] == [
        {"tex": r"\lVert x\rVert", "display": False},
        {"tex": r"+\$1.67", "display": False},
        {"tex": r"\frac{1}{x}-\$2.50", "display": True},
    ]


@pytest.mark.parametrize(("tex", "expected"), [
    (r"+\char 36\relax 1.67", r"+\$1.67"),
    (r"\char 360\relax", r"\char 360\relax"),
    (r"\char 36\relaxed", r"\char 36\relaxed"),
    (r"\\char 36\relax", r"\\char 36\relax"),
])
def test_oxide_dollars_preserve_other_tex_commands(tex, expected):
    assert submission_text._math_tex(ET.Element("Math", tex=tex)) == expected


@pytest.fixture
def oxide(monkeypatch):
    if not webbuild.converter_binary().is_file():
        pytest.skip("OmniTex managed LaTeXML is not installed")
    cache = webbuild.format_cache_dir()
    if cache.is_dir():
        monkeypatch.setenv("LATEXML_FORMAT_CACHE", str(cache))


def test_expands_live_classes_packages_and_nested_macros(oxide, tmp_path):
    (tmp_path / "paper.cls").write_text(
        r"\ProvidesClass{paper}\LoadClass{article}\newcommand{\PaperType}{\emph{Trial}}",
        encoding="utf-8",
    )
    style = r"""\ProvidesPackage{method}\RequirePackage{amsmath}
\providecommand{\Model}{Old}\renewcommand{\Model}{\textbf{Atlas}}
\def\ratio#1#2{\frac{#1}{#2}}
\newcommand{\Norm}[2][z]{\lVert #2+#1\rVert}
\DeclareMathOperator*{\pickmax}{arg\,max}"""
    (tmp_path / "method.sty").write_text(style, encoding="utf-8")
    (tmp_path / "main.tex").write_text(r"""\documentclass{paper}\usepackage{method}
\begin{document}\input{front}\maketitle
A different part of the manuscript mentions \UnfinishedCommand.
\end{document}""", encoding="utf-8")
    front = r"""\title{\PaperType{} with \Model}
\begin{abstract}
\Model{} uses $\Norm{\ratio{x}{y}}$ and $\pickmax_i f_i$.

Second paragraph with $\Norm[q]{x}$.
\begin{equation} \ratio{1}{q} \end{equation}
\end{abstract}"""
    (tmp_path / "front.tex").write_text(front, encoding="utf-8")
    # An unreferenced file can define the same name for another document.
    (tmp_path / "unrelated.tex").write_text(r"\newcommand{\Model}{Other paper}", encoding="utf-8")
    paper = Project.open(tmp_path)
    live = {"method.sty": style.replace("Atlas", "Boreal"), "front.tex": front.replace("Second", "Live")}
    assert submission_text.extract(paper, "main.tex", "title", live)["text"] == "Trial with Boreal"
    result = submission_text.extract(paper, "main.tex", "abstract", live)
    assert result["text"] == (
        r"**Boreal** uses $\lVert\frac{x}{y}+z\rVert$ and $\operatorname*{arg\,max}_{i}f_{i}$." "\n\n"
        r"Live paragraph with $\lVert x+q\rVert$." "\n\n$$\n" r"\frac{1}{q}" "\n$$"
    )
    assert (tmp_path / "method.sty").read_text(encoding="utf-8") == style


def test_command_form_abstract_and_full_title(oxide, tmp_path):
    template = Path(__file__).resolve().parent.parent / "nexttex/templates/oup"
    root = tmp_path / "paper"
    shutil.copytree(template, root)
    source = root / "main.tex"
    source.write_text(source.read_text(encoding="utf-8").replace(
        r"\title[A Working Title]{A Working Title}", r"\title[Running Head]{The Complete Title}",
    ), encoding="utf-8")
    paper = Project.open(root)
    assert submission_text.extract(paper, "main.tex", "title", {})["text"] == "The Complete Title"
    assert submission_text.extract(paper, "main.tex", "abstract", {})["text"] == (
        "One paragraph saying what the work is, what you did, and what you found. Write it last."
    )


@pytest.mark.parametrize(("body", "expected"), [
    (r"A formula with $\MissingMacro{x}$.", r"\\MissingMacro"),
    (r"See Section~\ref{missing-section}.", "missing-section"),
    (r"We follow \cite{missing-paper}.", "missing-paper"),
])
def test_a_field_with_unresolved_latex_cannot_be_copied(oxide, tmp_path, body, expected):
    source = r"""\documentclass{article}
\title{A usable title}
\begin{document}\maketitle
\begin{abstract}ABSTRACT_BODY\end{abstract}
\end{document}"""
    (tmp_path / "main.tex").write_text(source.replace("ABSTRACT_BODY", body), encoding="utf-8")
    paper = Project.open(tmp_path)
    with pytest.raises(submission_text.ConversionError, match=expected):
        submission_text.extract(paper, "main.tex", "abstract", {})
    assert submission_text.extract(paper, "main.tex", "title", {})["text"] == "A usable title"


def test_a_missing_input_does_not_make_a_partial_abstract_copyable(oxide, tmp_path):
    (tmp_path / "main.tex").write_text(r"""\documentclass{article}
\begin{document}
\begin{abstract}Before \input{missing-abstract-text} after.\end{abstract}
\end{document}""", encoding="utf-8")
    with pytest.raises(submission_text.ConversionError, match="missing-abstract-text"):
        submission_text.extract(Project.open(tmp_path), "main.tex", "abstract", {})
