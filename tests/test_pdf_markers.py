"""Physical landmark checks against real TeX, SyncTeX and Poppler outputs."""

import shutil
import subprocess
from pathlib import Path

import pytest

from nexttex.pdf_markers import analyze


def _paper(root, sources, *, engine="pdflatex", bibliography=None):
    if not shutil.which(engine) or not shutil.which("pdftotext"):
        pytest.skip(f"{engine} and Poppler are needed for the physical page fixtures")
    for name, text in sources.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    command = [engine, "-halt-on-error", "-interaction=nonstopmode", "-synctex=1", "main.tex"]
    for argv in [command, *([[bibliography, "main"]] if bibliography else []), command, command]:
        proc = subprocess.run(argv, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        assert proc.returncode == 0, proc.stdout.decode(errors="replace")[-2200:]
    return analyze(root / "main.pdf", "main.tex", sources, project_root=root,
                   synctex=root / "main.synctex.gz", aux=(root / "main.aux").read_text(encoding="utf-8"))


def eight_page_sources():
    """The PDF/sidebar acceptance paper: six body pages, with the appendix on physical 7."""
    main = r"""\documentclass{article}
\usepackage{hyperref}
\begin{document}
\tableofcontents
\clearpage
\pagenumbering{roman}
\section{Methods}\label{sec:methods}
A calibrated instrument measured the initial signal.
\clearpage
\section{Results}
The second experiment used a longer baseline.
\clearpage
\section{Verification}
An independent sensor verified every observation.
\clearpage
\section{Discussion}
The response varied linearly with the source intensity.
\clearpage
\section{Conclusion}
The control group provided the final comparison.
% \appendix
\begin{verbatim}
\appendix
\end{verbatim}
\clearpage
\input{chapters/extra}
\end{document}"""
    extra = r"""\appendix
\section{Spectral calibration}\label{app:spectrum}
The spectrum contains narrow peaks at the instrument frequencies.
\clearpage
\section{Additional values}\label{app:values}
The supplementary run confirmed the calibration."""
    return {"main.tex": main, "chapters/extra.tex": extra, "unused.tex": r"\appendix \section{Unrelated paper}"}


def test_eight_pages_physical_reset_toc_false_positives_and_immutable_sources(tmp_path):
    sources = eight_page_sources()
    analysis = _paper(tmp_path, sources)
    assert analysis.total == 8
    assert analysis.body()["lastBodyPage"] == 6
    a = analysis.locate("/appendix")
    assert a == analysis.locate(r"\appendix") and a["status"] == "found"
    assert analysis.locate_preset("appendix") == a
    assert [(c["page"], c["shared"], c["file"]) for c in a["candidates"]] == [(7, False, "chapters/extra.tex")]
    assert analysis.locate(r"\label{app:spectrum}")["candidates"][0]["page"] == 7
    assert analysis.locate("app:values")["candidates"][0]["page"] == 8
    assert analysis.locate("Unrelated paper")["status"] == "unresolved"
    (tmp_path / "chapters/extra.tex").write_text("Edited after the build")
    assert analysis.locate("Spectral calibration")["candidates"][0]["page"] == 7


def test_shared_appendix_page_in_two_columns_without_hyperref_and_repeated_source(tmp_path):
    sources = {"main.tex": r"""\documentclass[twocolumn]{article}
\begin{document}
\section{Trial}
This paragraph contains the first measured signal.
\clearpage
\section{Trial}
The instrument also recorded a final calibration sample.
\newpage
\appendix
\section{Control data}\label{app:control}
A control measurement starts the appendix in the second column.
\end{document}"""}
    a = _paper(tmp_path, sources)
    assert (a.total, a.body()["lastBodyPage"]) == (2, 2)
    assert a.locate("/appendix")["candidates"][0]["shared"] is True
    assert a.locate("app:control")["candidates"][0]["page"] == 2
    matches = a.locate(r"\section{Trial}")
    assert matches["status"] == "choose"
    assert [(m["line"], m["page"]) for m in matches["candidates"]] == [(3, 1), (6, 2)]
    assert len({m["key"] for m in matches["candidates"]}) == 2


def test_local_and_final_bibliography(tmp_path):
    sources = {"main.tex": r"""\documentclass{article}
\begin{document}
Opening text for the first stage of the experiment.
\clearpage
\begin{thebibliography}{9}
\bibitem{local} An intermediate report on the first stage.
\end{thebibliography}
\clearpage
\section{Second stage}
The regular paper resumes after the local bibliography.
\clearpage
\begin{thebibliography}{9}
\bibitem{last} The final reference of the paper.
\end{thebibliography}
\end{document}"""}
    a = _paper(tmp_path, sources)
    assert a.total == 4
    assert (a.body()["basis"], a.body()["lastBodyPage"]) == ("boundary", 3)
    refs = a.locate(r"\begin{thebibliography}")["candidates"]
    assert [(r["line"], r["page"]) for r in refs] == [(5, 2), (12, 4)]
    assert a.locate_preset("references") == {"status": "choose", "candidates": refs}


def test_bibtex_and_shared_reference_page(tmp_path):
    if not shutil.which("bibtex"):
        pytest.skip("bibtex required")
    sources = {"main.tex": r"""\documentclass{article}
\begin{document}
\section{Measurement}
The final result confirms the baseline~\cite{sample}.
\bibliographystyle{plain}
\bibliography{sources}
\end{document}""", "sources.bib": "@book{sample,author={A. Author},title={A published result},publisher={Press},year={2024}}"}
    a = _paper(tmp_path, sources, bibliography="bibtex")
    assert a.body()["lastBodyPage"] == 1
    assert a.locate(r"\bibliography")["candidates"][0]["shared"] is True
    assert a.locate_preset("references") == a.locate(r"\bibliography")


def test_no_boundary_and_a_declaration_that_printed_nothing(tmp_path):
    source = r"""\documentclass{article}
\begin{document}
An ordinary finished paper.
\end{document}"""
    a = _paper(tmp_path, {"main.tex": source})
    assert (a.body()["basis"], a.body()["lastBodyPage"]) == ("entire", 1)
    source = source.replace(r"\end{document}", "\\appendix\n\\end{document}")
    a = _paper(tmp_path, {"main.tex": source})
    assert a.locate("/appendix")["status"] == "unresolved"
    assert a.body()["basis"] == "ambiguous" and a.body()["lastBodyPage"] is None


def test_chinese_biblatex_custom_title_and_bilingual_appendix(tmp_path):
    for command, package in (("biber", "biblatex.sty"), ("xelatex", "ctexart.cls")):
        if not shutil.which(command) or not shutil.which("kpsewhich") or subprocess.run(
            ["kpsewhich", package], stdout=subprocess.DEVNULL
        ).returncode:
            pytest.skip("Requires XeLaTeX, ctex and biblatex/biber")
    sources = {"main.tex": r"""\documentclass[UTF8]{ctexart}
\usepackage{biblatex}
\addbibresource{sources.bib}
\begin{document}
\section{实验方法}
本研究使用多个样本独立测量实验结果。\cite{wang}
\clearpage
\printbibliography[title={研究文献}]
\clearpage
\appendix
\section{标定曲线 Calibration}\label{app:cjk}
这里提供额外的实验分析与测量步骤。
\end{document}""", "sources.bib": "@book{wang,author={Wang, Xi},title={Sensor Design},publisher={Press},year={2024}}"}
    a = _paper(tmp_path, sources, engine="xelatex", bibliography="biber")
    assert a.total == 3
    assert (a.body()["basis"], a.body()["lastBodyPage"]) == ("boundary", 1)
    assert a.locate(r"\printbibliography")["candidates"][0]["page"] == 2
    assert a.locate_preset("references") == a.locate(r"\printbibliography")
    assert a.locate_preset("appendix") == a.locate(r"\appendix")
    assert a.locate("app:cjk")["candidates"][0]["page"] == 3


def test_no_poppler_or_synctex_still_has_pdf_geometry_and_destinations(tmp_path, monkeypatch):
    sources = eight_page_sources()
    _paper(tmp_path, sources)
    from nexttex import pdf_markers
    monkeypatch.setattr(pdf_markers.submit, "_run", lambda _: None)
    a = analyze(tmp_path / "main.pdf", "main.tex", sources, project_root=tmp_path,
                aux=(tmp_path / "main.aux").read_text())
    assert a.total == 8
    assert a.body()["basis"] == "ambiguous" and a.body()["lastBodyPage"] is None
    label = a.locate("app:spectrum")["candidates"][0]
    assert label["page"] == 7 and label["shared"] is None


def test_deferred_body_figure_is_counted_even_after_appendix_begins(tmp_path):
    sources = {"main.tex": r"""\documentclass{article}
\usepackage{hyperref}
\renewcommand{\floatpagefraction}{0.95}
\begin{document}
\section{Measurements}
Measurements from the first phase of the experiment.
\begin{figure}[p]
\rule{2cm}{1cm}
\caption{Measured signal with calibration}\label{fig:signal}
\end{figure}
\newpage
\appendix
\section{Further results}
Supplementary notes on the calibration.
\newpage
This second appendix page explains the model assumptions.
\clearpage
\end{document}"""}
    a = _paper(tmp_path, sources)
    first_appendix = a.locate("/appendix")["candidates"][0]["page"]
    figure = a.locate("fig:signal")["candidates"][0]["page"]
    assert figure > first_appendix
    assert a.body()["lastBodyPage"] == figure


def test_standalone_label_inherits_an_earlier_link_but_marks_the_later_page(tmp_path, monkeypatch):
    sources = {"main.tex": r"""\documentclass{article}
\usepackage{hyperref}
\begin{document}
\section{Opening}\label{opening}
First page.
\newpage
\pagenumbering{roman}Second page in the same section.
\newpage
\label{cut-start}
\section*{Extra ideas}
The third physical page begins here.
\newpage
The fourth physical page.
\end{document}"""}
    a = _paper(tmp_path, sources, engine="xelatex")
    aux = (tmp_path / "main.aux").read_text()
    assert r"\newlabel{cut-start}{{1}{ii}{Opening}{section.1}" in aux
    assert a.locate("opening")["candidates"][0]["page"] == 1
    cut = a.locate(r"\label{cut-start}")["candidates"][0]
    assert (cut["line"], cut["page"], cut["shared"], cut["lastBodyPage"]) == (9, 3, False, 2)
    from nexttex import pdf_markers
    monkeypatch.setattr(pdf_markers.submit, "_run", lambda _: None)
    fallback = analyze(tmp_path / "main.pdf", "main.tex", sources, project_root=tmp_path, aux=aux)
    assert fallback.locate("cut-start")["status"] == "unresolved"


@pytest.mark.parametrize("switch,last_body,basis", [
    ("", 4, "entire"),
    (r"\withsupplementtrue", 2, "boundary"),
])
def test_custom_conditional_appendix_uses_the_executed_branch(tmp_path, switch, last_body, basis):
    source = r"""\documentclass{article}
\newif\ifwithsupplement
SWITCH
\begin{document}
\section{Introduction}First page of the main text.
\newpage
Second main page.
\newpage
\ifwithsupplement
\appendix
\fi
\section{Conclusions}
Third page of the document.
\newpage
Final text on page four.
\end{document}""".replace("SWITCH", switch)
    a = _paper(tmp_path, {"main.tex": source}, engine="xelatex")
    assert (a.body()["basis"], a.body()["lastBodyPage"], a.total) == (basis, last_body, 4)


@pytest.mark.parametrize("ending,last_body,basis", [
    (r"\section{Conclusions}The main article resumes.\newpage The last page of the main article.", 4, "entire"),
    (r"\begin{thebibliography}{1}\bibitem{a} The final reference.\end{thebibliography}", 1, "boundary"),
])
def test_closed_appendices_only_end_the_body_when_terminal(tmp_path, ending, last_body, basis):
    source = r"""\documentclass{article}
\usepackage{appendix}
\begin{document}
\section{Results}Main text on page one.
\newpage
\begin{appendices}
\section*{Appendix A}Details for the first section.
\end{appendices}
\newpage
ENDING
\end{document}""".replace("ENDING", ending)
    a = _paper(tmp_path, {"main.tex": source}, engine="xelatex")
    assert a.locate(r"\begin{appendices}")["candidates"][0]["page"] == 2
    assert (a.body()["basis"], a.body()["lastBodyPage"]) == (basis, last_body)


def test_equation_anchor_and_opaque_conditional_are_distinguished(tmp_path):
    sources = {"main.tex": r"""\documentclass{article}
\usepackage{hyperref}
\newif\ifwithsupplement
\newcommand{\enablesupplement}{\withsupplementtrue}
\begin{document}
\section{Opening}The first physical page.
\newpage
\begin{equation}
 E=mc^2
 \label{eq:energy}
\end{equation}
\newpage
\ifwithsupplement\appendix\fi
\section{Conclusions}Normal conclusions on page three.
\end{document}"""}
    a = _paper(tmp_path, sources)
    assert a.locate("eq:energy")["candidates"][0]["page"] == 2
    assert (a.body()["basis"], a.body()["lastBodyPage"]) == ("ambiguous", None)
    assert a.locate("/appendix")["status"] == "unresolved"
