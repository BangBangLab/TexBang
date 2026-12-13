"""Verify selected source, including the two-stage XeLaTeX path used by the editor."""
import gzip
import shutil
import subprocess

import pytest

from nexttex.compile import ProjectPaths
from nexttex.highlights.layout import html_layout
from nexttex.highlights.pdf import _records, pdf_layout
from nexttex.highlights.source import Source, Span

PROSE = "引用位置出现问号时，请先检查文档。再次引用前需要重新编译，编译后再检查。"


def test_coarse_html_column_does_not_skip_the_first_character_or_jump_to_a_repeat():
    src = Source(PROSE)
    layout = html_layout({"paper.tex": src}, {"7": "paper.tex"}, [
        dict(tag="7", line=1, endLine=1, sourceColumn=2, kind="text", text=PROSE),
    ])
    assert [(hit.box[1], hit.span.a) for hit in layout.hits] == [(i, i) for i in range(len(PROSE))]
    assert layout.select(list(range(len(layout.hits)))) == [("paper.tex", Span(0, len(PROSE)))]
    assert layout.select([4, 5, 6, 7, 8]) == [("paper.tex", Span(4, 9))]


def test_rendered_words_around_a_macro_align_without_stealing_later_words():
    text = "开头" + r"\ref{other}" + "后面的词语。\n下一行另有重复的词语。"
    rendered = "开头重复后面的词语。下一行另有重复的词语。"
    layout = html_layout({"p.tex": Source(text)}, {"1": "p.tex"}, [
        dict(tag="1", line=1, endLine=1, sourceColumn=2, kind="text", text=rendered),
    ])
    found = {h.box[1]: h.span.a for h in layout.hits}
    assert found[0] == 0 and 2 not in found
    assert found[4] == text.index("后面")
    assert found[rendered.rindex("重复")] == text.index("重复")


def test_synctex_origin_is_applied_once_including_reused_baselines(tmp_path):
    paths = ProjectPaths(tmp_path, tmp_path / "p.tex", tmp_path)
    with gzip.open(paths.synctex, "wt") as f:
        f.write("Input:1:p.tex\nOutput:xdv\nMagnification:1000\nUnit:1\n"
                "X Offset:4736287\nY Offset:-4736287\nContent:\n{1\n"
                "(1,1:0,9472574:4736287,0,0\ng1,1:4736287,=\n}1\n")
    first, second = _records(paths, paths.synctex, {"p.tex": Source("title")})
    assert first[4:7] == pytest.approx((72, 72, 72), abs=.001)
    assert second[4:6] == pytest.approx((144, 72), abs=.001)


def test_real_xdv_rebuild_maps_a_wrapped_paragraph_to_its_own_source(tmp_path):
    for name in ("xelatex", "latexmk", "xdvipdfmx", "pdftotext", "fc-match"):
        if not shutil.which(name):
            pytest.skip(f"{name} required")
    if "Noto Serif CJK SC" not in subprocess.check_output(
            ["fc-match", "-f", "%{family}", "Noto Serif CJK SC"], text=True):
        pytest.skip("needs the CJK test font")
    paths = ProjectPaths(tmp_path, tmp_path / "paper.tex", tmp_path / "build")
    para = PROSE + "\n将这些词语安排到下一行，检查文档开头与结尾是否一致。"
    text = r"""\documentclass{article}
\usepackage{fontspec}
\setmainfont{Noto Serif CJK SC}
\XeTeXlinebreaklocale "zh"
\setlength{\textwidth}{190pt}
\begin{document}
""" + para + "\n\n" + "后文也将提到引用、编译、文档和检查。\n" + r"\end{document}"
    paths.main.write_text(text, encoding="utf-8")
    subprocess.run(["latexmk", "-pdfxe", "-outdir=build", "-synctex=1", "-interaction=batchmode",
                    "-no-shell-escape", "paper.tex"], cwd=tmp_path, timeout=70, check=True, capture_output=True)
    with gzip.open(paths.synctex, "rt") as stream:
        assert "Output:xdv" in stream.read()
    layout = pdf_layout(paths, paths.pdf, paths.synctex, {"paper.tex": text})
    # Choose by physical reading order, independent of the returned source line.
    count = len(para.replace("\n", ""))
    hits = layout.hits[:count]
    assert len(hits) == count
    assert [h.span.a for h in hits] == [text.index(para)+i for i, c in enumerate(para) if not c.isspace()]
    assert layout.select(list(range(count))) == [
        ("paper.tex", Span(text.index(para), text.index(para) + len(para)))]


def test_a_baseline_can_span_two_source_lines_with_a_repeated_word_in_the_next_paragraph():
    from nexttex.highlights.pdf import _prose_row

    source = Source("前半句，\n将两个部分合并。\n\n后文将再次提及。")
    # The enclosing SyncTeX hbox points to the empty line after the paragraph.
    records = [("p.tex", n, "(", 0, 0, 50) for n in (3, 2, 1)]
    entries = [(i, c, [], records) for i, c in enumerate("半句，将两个部分")]
    pairs = _prose_row(entries, {"p.tex": source}, {})
    assert [span.a for _, _, span in pairs.values()] == [1, 2, 3, 5, 6, 7, 8, 9]
