"""Unit and integration tests for the modular HTML build pipeline (speed and fidelity)."""

from __future__ import annotations

import re
import shutil
import time
from pathlib import Path
from zipfile import ZipFile

import pytest

from nexttex import paperhtml, webassets, webbuild, webdiagrams, webworker
from nexttex.project import Project


# --- paperhtml post-processing ------------------------------------------------


def test_normalize_listing_lines_strips_xslt_whitespace_and_preserves_code_indent():
    raw = (
        '<html><head></head><body>'
        '<div id="LST1.2" class="ltx_listing ltx_lstlisting">'
        '<div id="lstnumberx1" class="ltx_listingline">\n'
        '              <span class="ltx_tag ltx_tag_listingline">1</span>\n'
        '              \n'
        '              \n'
        '            <span class="ltx_text ltx_lst_keyword">def</span>'
        '<span class="ltx_text ltx_lst_space"> </span>foo():\n'
        '</div>'
        '<div id="lstnumberx2" class="ltx_listingline">\n'
        '              <span class="ltx_tag ltx_tag_listingline">2</span>\n'
        '              \n'
        '            <span class="ltx_text ltx_lst_space">    </span>return 1\n'
        '</div>'
        '<div id="alg1.l0" class="ltx_listingline">\n'
        '            <span class="ltx_tag ltx_tag_listingline">'
        '<span class="ltx_text ltx_font_bold">Require:</span></span>\n'
        '          Matrix x\n'
        '</div>'
        '</div></body></html>'
    )
    rendered = paperhtml.render(raw)
    assert '<div id="lstnumberx1" class="ltx_listingline"><span class="ltx_tag ltx_tag_listingline">1</span><span class="ltx_text ltx_lst_keyword">def</span>' in rendered
    assert '<div id="lstnumberx2" class="ltx_listingline"><span class="ltx_tag ltx_tag_listingline">2</span><span class="ltx_text ltx_lst_space">    </span>return 1</div>' in rendered
    assert '<div id="alg1.l0" class="ltx_listingline"><span class="ltx_tag ltx_tag_listingline"><span class="ltx_text ltx_font_bold">Require:</span></span>Matrix x</div>' in rendered
    assert paperhtml.render(rendered) == rendered


def test_math_spacing_keywords_punctuation_and_multiproof_qed():
    raw = (
        '<html><head></head><body>'
        '<div class="ltx_keywords"><h6 class="ltx_title ltx_title_keywords">Index Terms:\u00a0</h6>alpha</div>'
        '<div class="ltx_keywords"><h6 class="ltx_title ltx_title_keywords">Keywords</h6>beta</div>'
        '<math><mrow><mi>x</mi><mo>\u2062</mo><mi>y</mi></mrow></math>'
        '<math><mrow><mi>sin</mi><mo>\u2061</mo><mi>x</mi></mrow></math>'
        '<math><mrow><mi>sin</mi><mo>\u2061</mo><mrow><mo>(</mo><mi>x</mi><mo>)</mo></mrow></mrow></math>'
        '<div class="ltx_proof"><h6 class="ltx_title_proof">Proof.</h6>'
        '<div class="ltx_para"><p class="ltx_p">First paragraph.</p></div>'
        '<div class="ltx_para"><p class="ltx_p"><span class="ltx_text">Second paragraph.\n∎</span></p></div>'
        '</div></body></html>'
    )
    rendered = paperhtml.render(raw)
    assert 'class="ltx_title ltx_title_keywords ltx_has_punct">Index Terms:' in rendered
    assert 'class="ltx_title ltx_title_keywords">Keywords</h6>' in rendered
    assert '<mo lspace="0em" rspace="0em">\u200b</mo>' in rendered
    assert '<mi>sin</mi><mo lspace="0em" rspace="0.167em">\u2061</mo><mi>x</mi>' in rendered
    assert '<mi>sin</mi><mo>\u2061</mo><mrow><mo>(</mo>' in rendered
    assert '<span class="ltx_qed" aria-hidden="true">□</span></span></p></div></div>' in rendered
    assert paperhtml.render(rendered) == rendered


# --- webassets font subsetting and fast ZIP cache -----------------------------


def test_pack_site_reuses_static_fonts_zip_and_cjk_subset_cache(tmp_path):
    cache_dir = tmp_path / "cache"
    fonts_stamp = (webbuild.BUILD_CONFIG / "fonts.sha256").read_bytes()
    profile = ["--css=https://cdn.jsdelivr.net/gh/dginev/ar5iv-css@0.9.6/css/ar5iv-fonts.min.css"]

    for idx in (1, 2):
        site = tmp_path / f"site_{idx}"
        site.mkdir()
        (site / "ar5iv.css").write_text("body{}", encoding="utf-8")
        (site / "index.html").write_text(
            '<!DOCTYPE html><html><head>'
            '<link rel="stylesheet" href="ar5iv.css">'
            '<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/dginev/ar5iv-css@0.9.6/css/ar5iv-fonts.min.css">'
            '</head><body><p>测试中文排版。</p></body></html>',
            encoding="utf-8",
        )
        archive = tmp_path / f"website_{idx}.zip"
        webassets.pack_site(
            site,
            archive,
            profile,
            fonts_dir=webbuild.FONTS,
            cache_dir=cache_dir,
            fonts_stamp=fonts_stamp,
            render_page=lambda html, page: paperhtml.render(html, page=page),
            error_cls=webbuild.BuildError,
        )
        assert (site / "omnitex-fonts" / "cjk-sc.otf").is_file()
        assert (site / "omnitex-fonts" / "cjk-sc.otf").stat().st_size < 100_000
        with ZipFile(archive) as zf:
            assert zf.testzip() is None
            names = set(zf.namelist())
            assert {"index.html", "ar5iv.css", "omnitex-fonts/fonts.css", "omnitex-fonts/cjk.css"} <= names
            assert "data:font/woff2;base64," in zf.read("omnitex-fonts/fonts.css").decode("utf-8")
            assert "data:font/otf;base64," in zf.read("omnitex-fonts/cjk.css").decode("utf-8")

    cached_cjk = list((cache_dir / "cjk-fonts").glob("cjk-*.otf"))
    cached_zips = list((cache_dir / "web-assets").glob("fonts-base-*.zip"))
    assert len(cached_cjk) == 1
    assert len(cached_zips) == 1


# --- webworker source-map recovery, today helper, and stage sync --------------


def test_recover_source_map_paths_handles_duplicate_basenames_and_rejects_ambiguity(tmp_path):
    stage = tmp_path / "stage"
    (stage / "A").mkdir(parents=True)
    (stage / "B").mkdir(parents=True)
    main = stage / "main.tex"
    a_notes = stage / "A" / "notes.tex"
    b_notes = stage / "B" / "notes.tex"
    bbl = stage / "main.bbl"
    for p in (main, a_notes, b_notes, bbl):
        p.write_text("x", encoding="utf-8")

    log = (
        f"(Processing content {main}...\n"
        f"(Processing content {a_notes}... )\n"
        f"(Processing content {b_notes}... )\n"
        f"(Processing content {bbl}... ) )\n"
    )
    matched = webworker.recover_source_map_paths(
        ["main.tex", "notes.tex", "notes.tex", "main.bbl"], log, stage, main
    )
    assert matched == [main.resolve(), a_notes.resolve(), b_notes.resolve(), bbl.resolve()]

    # If sources reports only one duplicate basename while two were processed, refuse ambiguity.
    ambiguous = webworker.recover_source_map_paths(["main.tex", "notes.tex"], log, stage, main)
    assert ambiguous is None


def test_restore_today_macro_preserves_lines_comments_and_definitions():
    en_src = (
        "\\documentclass{article}\n"
        "% \\today in comment stays untouched\n"
        "\\renewcommand{\\today}{Keep}\n"
        "\\date{\\today}\n"
        "\\begin{document}\n"
        "Date: \\today.\n"
        "\\end{document}\n"
    )
    en_out = webworker._restore_today_macro(en_src)
    assert en_out.count("\n") == en_src.count("\n")
    assert "% \\today in comment stays untouched" in en_out
    assert "\\renewcommand{\\today}{Keep}" in en_out
    assert "\\date{\\today}" not in en_out
    assert re.search(r"Date: [A-Z][a-z]+ \d+, 20\d\d\.", en_out)

    zh_src = "\\documentclass{ctexart}\n\\newcommand{\\D}{\\today}\n\\begin{document}\\D\\end{document}\n"
    zh_out = webworker._restore_today_macro(zh_src)
    assert zh_out.count("\n") == zh_src.count("\n")
    assert re.search(r"\\newcommand\{\\D\}\{20\d\d年\d+月\d+日\}", zh_out)


def test_sync_stage_updates_changed_files_and_clears_stale_converted_graphics(tmp_path):
    snap = tmp_path / "snap"
    stage = tmp_path / "stage"
    snap.mkdir()
    (snap / "main.tex").write_text("v1", encoding="utf-8")
    (snap / "fig.pdf").write_bytes(b"%PDF-1.4 v1")
    tracked: dict[str, tuple[int, bytes]] = {}

    webworker._sync_stage(snap, stage, tracked)
    # Simulate latexml_oxide generating a converted SVG beside fig.pdf.
    (stage / "fig.svg").write_text("<svg/>", encoding="utf-8")
    # Unchanged pdf preserves generated fig.svg.
    webworker._sync_stage(snap, stage, tracked)
    assert (stage / "fig.svg").is_file()

    # Modifying fig.pdf invalidates stale fig.svg.
    (snap / "fig.pdf").write_bytes(b"%PDF-1.4 v2")
    webworker._sync_stage(snap, stage, tracked)
    assert not (stage / "fig.svg").is_file()


# --- webdiagrams detection and line-count preservation ------------------------


def test_find_eligible_diagrams_filters_safely():
    src = r"""\documentclass{article}
\usepackage{pgfplots}
\begin{document}
% \begin{tikzpicture}\begin{axis}\addplot coordinates{(0,0)};\end{axis}\end{tikzpicture}
\begin{lstlisting}
\begin{tikzpicture}\begin{axis}\addplot coordinates{(0,0)};\end{axis}\end{tikzpicture}
\end{lstlisting}
\begin{tikzpicture}
  \draw (0,0) -- (1,1);
\end{tikzpicture}
\begin{tikzpicture}
  \begin{axis}
    \addplot coordinates {(0,1) (1,2)};
  \end{axis}
\end{tikzpicture}
\begin{tikzpicture}
  \begin{axis}
    \addplot coordinates {(0,1)};
    \node at (0,0) {See \ref{eq:1}};
  \end{axis}
\end{tikzpicture}
\end{document}
"""
    found = webdiagrams.find_eligible_diagrams(src)
    assert len(found) == 1
    assert "\\addplot coordinates {(0,1) (1,2)};" in found[0].snippet
    repl = webdiagrams._line_preserving_replacement("_texbang_diagrams/a.svg", found[0].snippet)
    assert repl.count("\n") == found[0].snippet.count("\n")


# --- fresh BibTeX .bbl reuse helper -------------------------------------------


def test_fresh_bibtex_bbl_respects_freshness_and_skips_biblatex(tmp_path):
    project_dir = tmp_path / "paper"
    project_dir.mkdir()
    (project_dir / "main.tex").write_text("\\documentclass{article}\\begin{document}x\\end{document}\n")
    bib = project_dir / "refs.bib"
    bib.write_text("@article{k,title={T}}\n")
    project = Project.open(project_dir)
    project.build_dir.mkdir(exist_ok=True)
    bbl = project.build_dir / "main.bbl"

    # Biblatex .bbl must be skipped.
    bbl.write_text("% $ biblatex auxiliary file $\n\\begingroup\\endgroup\n")
    files = webbuild._manifest(project)
    assert webbuild._fresh_bibtex_bbl(project, Path("main.tex"), files) is None

    # Valid BibTeX .bbl newer than refs.bib is reused.
    time.sleep(0.02)
    valid_bbl = "\\begin{thebibliography}{1}\n\\bibitem{k} Author.\n\\end{thebibliography}\n"
    bbl.write_text(valid_bbl)
    assert webbuild._fresh_bibtex_bbl(project, Path("main.tex"), files) == valid_bbl.encode()

    # Stale .bbl older than edited refs.bib is skipped.
    time.sleep(0.02)
    bib.write_text("@article{k,title={Updated}}\n")
    files = webbuild._manifest(project)
    assert webbuild._fresh_bibtex_bbl(project, Path("main.tex"), files) is None


# --- End-to-end fidelity and speed integration tests --------------------------


@pytest.mark.skipif(
    not webbuild.converter_binary().is_file(),
    reason="latexml_oxide converter is not installed",
)
def test_end_to_end_ctex_cjknumb_moderncv_and_fast_cache_hit(tmp_path, monkeypatch):
    store_root = tmp_path / "web-builds"
    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(webbuild, "store", lambda pid: store_root / pid)
    monkeypatch.setattr(webbuild, "cache_root", lambda: cache_dir)

    try:
        # 1. Chinese ctexbook + CJKnumb + listings
        zh_dir = tmp_path / "zh"
        zh_dir.mkdir()
        (zh_dir / "main.tex").write_text(
            "\\documentclass{ctexbook}\n"
            "\\usepackage{CJKnumb,listings}\n"
            "\\renewcommand\\thesection{\\CJKnumber{\\arabic{section}}、}\n"
            "\\begin{document}\n"
            "\\tableofcontents\n"
            "\\chapter{绪论}\n"
            "\\section{背景}\n"
            "日期：\\today。\n"
            "\\begin{lstlisting}[numbers=left]\n"
            "x = 1\n"
            "y = 2\n"
            "\\end{lstlisting}\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        zh_proj = Project.open(zh_dir)
        bid = webbuild.build(zh_proj, zh_dir / "main.tex")
        html = (store_root / zh_proj.id / bid / "site" / "index.html").read_text(encoding="utf-8")
        assert "ltx_ERROR" not in html
        assert "第1章" in html
        assert "一、" in html
        assert re.search(r"20\d\d年\d+月\d+日", html)
        assert '<span class="ltx_tag ltx_tag_listingline">1</span>' in html
        # Verify cache hit avoids snapshot copying.
        monkeypatch.setattr(webbuild, "_snapshot", lambda *_: pytest.fail("cache hit copied snapshot"))
        assert webbuild.build(zh_proj, zh_dir / "main.tex") == bid
        monkeypatch.undo()
        monkeypatch.setattr(webbuild, "store", lambda pid: store_root / pid)
        monkeypatch.setattr(webbuild, "cache_root", lambda: cache_dir)
        webbuild.close_project(zh_proj.id)

        # 2. moderncv template renders cleanly with zero errors and full entries
        cv_dir = tmp_path / "cv"
        shutil.copytree(Path(__file__).resolve().parent.parent / "nexttex/templates/cv", cv_dir)
        cv_proj = Project.open(cv_dir)
        cv_bid = webbuild.build(cv_proj, cv_dir / "main.tex")
        cv_html = (store_root / cv_proj.id / cv_bid / "site" / "index.html").read_text(encoding="utf-8")
        assert "ltx_ERROR" not in cv_html
        assert "Your Name" in cv_html
        assert "Your University" in cv_html
        assert "The thesis, in one sentence." in cv_html
        webbuild.close_project(cv_proj.id)
    finally:
        webworker.shutdown_all()
