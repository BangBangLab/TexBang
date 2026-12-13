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


def test_inline_math_and_prose_form_one_exact_quote_but_never_bridge_a_partial_selection():
    text = r"效果提升了 $x\%$，其中 $\alpha$ 和 \(y^2\) 也有所改善。"
    source = Source(text)
    formulas = [r"$x\%$", r"$\alpha$", r"\(y^2\)"]
    prose = text
    for formula in formulas:
        prose = prose.replace(formula, "")
    location = dict(tag="1", line=1, endLine=1)
    blocks = [dict(location, kind="text", text=prose, sourceColumn=2)]
    blocks.extend(dict(location, kind="equation", text=value, sourceColumn=text.index(tex)+2)
                  for tex, value in zip(formulas, ["x%", "α", "y2"]))
    layout = html_layout({"p": source}, {"1": "p"}, blocks)
    ids = list(range(len(layout.hits)))
    assert layout.select(ids) == [("p", Span(0, len(text)))]
    start = text.index(formulas[0])
    stop = start+len(formulas[0])
    assert layout.select(ids[:5]+[ids[-3]]) == [("p", Span(0, stop))]
    assert layout.select([ids[-3]]) == [("p", Span(start, stop, "equation"))]
    assert layout.select(ids[:6]) == [("p", Span(0, start-1)), ("p", Span(stop, stop+1))]
    assert layout.project("p", Span(start, stop)) == [ids[-3]]
    anchor = source.identity(layout.select(ids)[0][1])
    updated = Source("新段落。\n\n" + text.replace("效果提升了", "效果提高了"))
    assert updated.locate(anchor, (6, len(updated.text))) == updated.region(3, 3)


def test_display_math_and_paragraph_boundaries_keep_separate_identities():
    from nexttex.highlights.layout import Hit, Layout

    source = Source("文 $x$\n\n后\n\\[y\\]\n末")
    layout = Layout({"p": source})
    ranges = [source.region(1, 1, 1, 2), source.region(1, 1, 3), source.region(3, 3),
              source.region(4, 4), source.region(5, 5)]
    layout.hits = [Hit("p", span, [i]) for i, span in enumerate(ranges)]
    assert layout.select([0, 1, 2, 3, 4]) == [("p", source.region(1, 1)), *[("p", r) for r in ranges[2:]]]
    assert layout.select([1, 3]) == [("p", ranges[1]), ("p", ranges[3])]


def test_symbol_only_formulas_use_paired_synctex_edges_without_borrowing_a_neighbour(tmp_path, monkeypatch):
    paths = ProjectPaths(tmp_path, tmp_path / "p.tex", tmp_path)
    with gzip.open(paths.synctex, "wt") as f:
        f.write("Input:1:p.tex\nUnit:65781.76\n{1\n(1,1:10,20:50,8,2\n"
                "$1,1:20,=\n$1,1:30,=\n$1,1:40,=\n$1,1:50,=\n}1\n")
    # Neither of these math glyphs survived text extraction.
    words = "".join(f'<word xMin="{x}" yMin="12" xMax="{x+10}" yMax="22">{w}</word>'
                    for x, w in zip([10, 30, 50], "前中后"))
    xml = ('<doc><page width="100" height="100"><line xMin="10" yMin="12" xMax="60" yMax="22">'
           + words + '</line></page></doc>')
    monkeypatch.setattr("nexttex.highlights.pdf.submit._run", lambda _: xml)
    text = r"前 $\star$ 中 $\diamond$ 后"
    layout = pdf_layout(paths, paths.pdf, paths.synctex, {"p.tex": text})
    assert layout.select(list(range(len(layout.hits)))) == [("p.tex", Span(0, len(text)))]
    for x, formula in [(.2, r"$\star$"), (.4, r"$\diamond$")]:
        [hit] = [h for h in layout.hits if h.box[1] == x]
        assert hit.box[3] == pytest.approx(.1)
        assert hit.span.kind == "equation" and text[hit.span.a:hit.span.b] == formula


def test_overlapping_html_windows_tokenize_each_source_line_once(monkeypatch):
    from nexttex.highlights import layout as mapping

    original = mapping.tokens
    scanned = []

    def counted(source, line):
        scanned.append(line)
        return original(source, line)

    monkeypatch.setattr(mapping, "tokens", counted)
    source = Source("\n".join(f"item{i}" for i in range(1, 81)))
    blocks = [dict(tag="1", line=i, endLine=i, text=f"item{i}", kind="text") for i in range(1, 81)]
    layout = html_layout({"p": source}, {"1": "p"}, blocks)
    assert [h.span for h in layout.hits] == [source.region(i, i) for i in range(1, 81)]
    assert scanned == list(range(1, 81))


def test_both_surviving_boundaries_outweigh_a_sticky_range_with_the_right_prefix():
    old = r"效果提升了 $x\%$，其中 $\alpha$ 和 \(y^2\) 也有所改善。重复实验后，效果提升了 $x\%$，本段结束。"
    new = old.replace("重复实验后", "重新测量后").replace("y^2", "z^3")
    source = Source("前文。\n\n" + old + "\n\n另一段文字必须留在框外。\n\n结尾。")
    item = source.identity(source.region(3, 3))
    changed = Source(source.text.replace(old, new))
    assert changed.locate(item, (item["a"], len(changed.text))) == changed.region(3, 3)


def test_generated_numbers_cannot_reproject_a_verified_inline_formula(tmp_path, monkeypatch):
    paths = ProjectPaths(tmp_path, tmp_path / "p.tex", tmp_path)
    with gzip.open(paths.synctex, "wt") as f:
        f.write("Input:1:p.tex\nUnit:65781.76\n{1\n(1,1:10,20:70,8,2\n"
                "$1,1:50,=\n$1,1:60,=\n}1\n")
    words = "".join(f'<word xMin="{x}" yMin="12" xMax="{x+10}" yMax="22">{w}</word>'
                    for x, w in zip([10, 20, 30, 40, 50, 60], "1.提升1倍"))
    xml = ('<doc><page width="100" height="100"><line xMin="10" yMin="12" xMax="70" yMax="22">'
           + words + '</line></page></doc>')
    monkeypatch.setattr("nexttex.highlights.pdf.submit._run", lambda _: xml)
    layout = pdf_layout(paths, paths.pdf, paths.synctex, {"p.tex": "提升 $1$ 倍"})
    [formula] = [hit for hit in layout.hits if hit.span.kind == "equation"]
    assert formula.box[1] == .5
    assert layout.select(list(range(len(layout.hits)))) == [("p.tex", Span(0, 8))]


def test_repeated_outer_boxes_do_not_outvote_the_word_at_a_list_wrap():
    from nexttex.highlights.pdf import _prose_row

    source = Source("注；\n下项 $1$；\n\n\n\n\n\n\n段尾")
    records = [("p", 2, "(", 0, 0, 10), ("p", 1, "k", 0, 0, 0)] + [("p", 9, "(", 0, 0, 50)] * 5
    entries = [(i, c, [], records) for i, c in enumerate("注；")]
    matches = _prose_row(entries, {"p": source}, {})
    assert [span for _, _, span in matches.values()] == [Span(0, 1), Span(1, 2)]
