"""Synthetic class fixtures keep site-specific templates out of the test tree."""

from pathlib import Path

import pytest

from nexttex import webthesis


def test_snapshot_preserves_coordinates_and_restores_bytes_on_error(tmp_path):
    main = tmp_path / "main.tex"
    cls = tmp_path / "XJTU-thesis.cls"
    raw = (b"\\documentclass[\r\nmaster,% ]\r\n]{XJTU-thesis}\r\n"
           b"% \\title{ignored}\r\n\\title{First}{Second}\r\n"
           b"  \\author{A}{B}\r\n\\begin{document}\r\n\\title{body}")
    original = br"\renewcommand{\title}[2]{}" + b"\r\n" + br"\renewcommand{\author}[2]{}"
    main.write_bytes(raw)
    cls.write_bytes(original)
    hashes = {Path("main.tex"): b"one", Path(cls.name): b"two", Path("other"): b"three"}
    with pytest.raises(RuntimeError):
        with webthesis.prepare(main, tmp_path, hashes) as enabled:
            assert enabled
            assert hashes == {Path("other"): b"three"}
            patched = main.read_bytes()
            assert len(patched) == len(raw)
            assert br"\nxttl{First}{Second}" in patched and br"\nxauth{A}{B}" in patched
            assert br"\title{ignored}" in patched and patched.endswith(br"\title{body}")
            assert br"\newcommand{\nxauth}[2]" in cls.read_bytes()
            raise RuntimeError("cancel conversion")
    assert main.read_bytes() == raw and cls.read_bytes() == original


@pytest.mark.parametrize("source", [
    br"\documentclass{article}\begin{document}",
    b"% \\documentclass{XJTU-thesis}\n\\documentclass{book}\\begin{document}",
    br"\documentclass{XJTU-thesis}\newcommand{\nxauth}{}\begin{document}",
])
def test_other_classes_and_existing_aliases_are_untouched(tmp_path, source):
    main = tmp_path / "main.tex"
    main.write_bytes(source)
    (tmp_path / "XJTU-thesis.cls").write_bytes(
        br"\renewcommand{\title}[2]{}\renewcommand{\author}[2]{}")
    with webthesis.prepare(main, tmp_path, {}) as enabled:
        assert not enabled
        assert main.read_bytes() == source


def test_rendered_headings_supply_links_without_reparsing_math_or_raw_html(tmp_path):
    source = tmp_path / "c1.tex"
    source.write_text("\\xchapter{绪论}{Intro <script> & more}", encoding="utf-8")
    html = (
        '<article class="ltx_document" data-sourcepos="0:1:1-0:3:4">'
        '<section id="zh" class="ltx_chapter"><h2>目&nbsp;录</h2>'
        '<div><p id="contents">声明</p></div></section>'
        '<section id="en" class="ltx_chapter"><h2>CONTENTS</h2>'
        '<div><p>Declarations</p></div></section>'
        '<section id="Ch1" class="ltx_chapter"><h2>1 绪论</h2>'
        '<section id="Ch1.S1" class="ltx_section"><h3>1.1 <em>A &amp; B</em></h3>'
        '<math><mi>x</mi></math></section></section></article>'
    )
    rendered = webthesis.present(html, [source])
    assert 'href="#Ch1">1 绪论' in rendered
    assert 'href="#Ch1">1 Intro &lt;script&gt; &amp; more' in rendered
    assert rendered.count('href="#Ch1.S1">1.1 A &amp; B') == 2
    assert '<script>' not in rendered and 'href="#zh"' not in rendered
    assert '<math><mi>x</mi></math>' in rendered
    assert 'data-sourcepos="0:1:1-0:3:4"' in rendered
    assert '<p id="contents">' in rendered
    assert webthesis.present(rendered, [source]) == rendered
