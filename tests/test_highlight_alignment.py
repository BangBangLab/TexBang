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


@pytest.mark.parametrize(("command", "printed"), [
    (r"\clist{\footnote{}}", r"\footnote{}"),
    (r"\clist[blue]{\textbf{文字}}", r"\textbf{文字}"),
    (r"\verb|\footnote{}|", r"\footnote{}"),
    (r"\lstinline[language=TeX]!\footnote{}!", r"\footnote{}"),
    (r"\mintinline{tex}{\footnote{}}", r"\footnote{}"),
])
def test_literal_code_is_selectable_alone_or_as_part_of_the_sentence(command, printed):
    second = r"\clist{\footnotetext{}}"
    phrase = f"脚注可通过 {command} 自动编号生成"
    text = phrase + f"，也可使用 {second} 手动添加脚注。"
    rendered = text.replace(command, printed).replace(second, r"\footnotetext{}")
    src = Source(text)
    layout = html_layout({"p": src}, {"1": "p"}, [
        dict(tag="1", line=1, endLine=1, sourceColumn=2, kind="text", text=rendered),
    ])

    def within(a, b):
        return [i for i, h in enumerate(layout.hits) if a <= h.box[1] and h.box[2] <= b]

    start = rendered.index(printed)
    stop = start + len(printed)
    code = within(start, stop)
    target = Span(text.index(command), text.index(command)+len(command))
    assert code and layout.select(code) == [("p", target)]
    assert layout.project("p", target) == code
    assert layout.hits[code[0]].box[1] == start and layout.hits[code[-1]].box[2] == stop
    before_comma = within(0, rendered.index("，"))
    assert layout.select(before_comma) == [("p", Span(0, len(phrase)))]
    assert layout.select([i for i in before_comma if i not in code]) == [
        ("p", Span(0, 5)), ("p", Span(target.b+1, len(phrase)))]
    assert layout.select(within(0, len(rendered))) == [("p", src.region(1, 1))]


def test_inline_examples_hide_fake_structure_and_protect_percent_signs_from_comment_stripping():
    code = r"\verb|100% $x$ \section{demo} \begin{table}|"
    body = f"示例 {code} 后文 $y$"
    src = Source(body + r" % \clist{\footnote{}}")
    assert [src.text[s.a:s.b] for s in src.parts] == ["$y$"]
    layout = html_layout({"p": src}, {"1": "p"}, [
        dict(tag="1", line=1, endLine=1, kind="text", text=body.replace(code, code[6:-1]).replace("$y$", "")),
        dict(tag="1", line=1, endLine=1, kind="equation", text="y", sourceColumn=len(body)-1),
    ])
    assert layout.select(list(range(len(layout.hits)))) == [("p", Span(0, len(body)))]
    assert not layout.project("p", Span(len(body), len(src.text)))


def test_identical_code_samples_keep_their_own_positions_and_table_cell_identity():
    code = r"\clist{\footnote{}}"
    text = f"甲{code}乙{code}丙\n\n" + r"\begin{tabular}{cc}" + code + r" & 2 \\ \end{tabular}"
    source = Source(text)
    layout = html_layout({"p": source}, {"1": "p"}, [
        dict(tag="1", line=1, endLine=1, kind="text", text=r"甲\footnote{}乙\footnote{}丙"),
    ])
    slashes = [i for i, h in enumerate(layout.hits) if h.box[1] in (1, 13)]
    assert [layout.hits[i].span.a for i in slashes] == [text.index(code), text.index(code, 2)]
    from nexttex.highlights.layout import tokens
    first = next(s for w, _, s in tokens(source, 3) if w == "footnote")
    assert first.kind == "table_cell" and first.meta["columnIndex"] == 1


def test_mathml_annotation_does_not_reproject_literal_backslashes_and_braces():
    code = r"\clist{\num{3.45d-4}}"
    src = Source(f"使用{code}得到" + r"\num{3.45d-4}。")
    loc = dict(tag="1", line=1, endLine=1)
    layout = html_layout({"p": src}, {"1": "p"}, [
        dict(loc, kind="text", text=r"使用\num{3.45d-4}得到 。"),
        dict(loc, kind="equation", text=r"3.45×10−43.45\text{\times}{10}^{-4}"),
    ])
    target = Span(2, 2+len(code))
    ids = layout.project("p", target)
    assert ids and {layout.hits[i].box[0] for i in ids} == {0}
    assert layout.select(ids) == [("p", target)]


def test_code_in_a_neighbouring_listing_cannot_borrow_the_inline_example(tmp_path, monkeypatch):
    paths = ProjectPaths(tmp_path, tmp_path / "p.tex", tmp_path)
    with gzip.open(paths.synctex, "wt") as f:
        f.write("Input:1:p.tex\nUnit:65781.76\n{1\n"
                "(1,1:10,20:70,8,2\n(1,2:10,45:70,8,2\n(1,3:10,70:70,8,2\n}1\n")
    # The neighbouring rows contain the exact command, then a stray brace.
    # Neither has a SyncTeX record pointing at the inline call on line 2.
    rows = "".join(f'<line xMin="10" yMin="{y-8}" xMax="80" yMax="{y+2}">'
                   f'<word xMin="10" yMin="{y-8}" xMax="80" yMax="{y+2}">{word}</word></line>'
                   for y, word in [(20, r"\subfigg{}"), (45, r"\subfigg{}"), (70, "}")])
    xml = f'<doc><page width="100" height="100">{rows}</page></doc>'
    monkeypatch.setattr("nexttex.highlights.pdf.submit._run", lambda _: xml)
    text = "\\subfigg{}\n\\clist{\\subfigg{}}\n}"
    layout = pdf_layout(paths, paths.pdf, paths.synctex, {"p.tex": text})
    target = layout.sources["p.tex"].region(2, 2)
    ids = layout.project("p.tex", target)
    assert len(ids) == 4
    assert {layout.hits[i].box[2] for i in ids} == {.37}


@pytest.mark.parametrize(("command", "printed"), [
    (r"\emph{lshort}", "lshort"),
    (r"\textbf{粗体 \emph{里层} 结尾}", "粗体 里层 结尾"),
    (r"\customStyle[compact]{任意名称}", "任意名称"),
    (r"\href{https://example.org}{链接文本}", "链接文本"),
    (r"\textcolor[HTML]{005500}{深色}", "深色"),
    (r"\other{\strong{50\% \& \#1}}", "50% & #1"),
    (r"\TeX{}", "TeX"),
    (r"\MyProduct", "MyProduct"),
    (r"\productName{}", "A different name"),
    (r"\texttt{\textbackslash mymacro}", r"\mymacro"),
    (r"\url{https://example.org/a_b%20file}", "https://example.org/a_b%20file"),
    (r"\cref{sec:example}", "章节 4.2"),
    (r"\ref{table:ablation}", "5"),
    (r"\cite{paper}", "[7]"),
    (r"\crefrange{sec:one}{sec:two}", "第 1 至 2 节"),
    (r"\customSymbol{172}", "①"),
    (r"\ldots", "…"),
    (r"\{", "{"),
    (r"\_", "_"),
])
def test_printed_commands_select_balanced_source_and_keep_every_printed_piece(command, printed):
    text, rendered = f"前文 {command} 后文。", f"前文 {printed} 后文。"
    src = Source(text)
    layout = html_layout({"p": src}, {"1": "p"}, [
        dict(tag="1", line=1, endLine=1, kind="text", text=rendered)])
    inside = [i for i, h in enumerate(layout.hits) if 3 <= h.box[1] < 3+len(printed)]
    selected = Span(3, 3+len(command))
    assert inside and layout.select(inside) == [("p", selected)]
    assert layout.project("p", selected) == inside
    assert layout.select(list(range(len(layout.hits)))) == [("p", Span(0, len(text)))]
    outside = [i for i in range(len(layout.hits)) if i not in inside]
    assert layout.select(outside) == [("p", Span(0, 2)), ("p", Span(selected.b+1, len(text)))]


def test_nested_calls_are_closed_only_when_every_word_is_selected():
    text = r"甲\custom{第一段 \textit{重要词} 末尾}乙"
    rendered = "甲第一段 重要词 末尾乙"
    src = Source(text)
    layout = html_layout({"p": src}, {"1": "p"}, [
        dict(tag="1", line=1, endLine=1, kind="text", text=rendered)])

    def selected(letters):
        ids = [i for i, h in enumerate(layout.hits) if rendered[h.box[1]] in letters]
        return [text[s.a:s.b] for _, s in layout.select(ids)]

    assert selected("重要") == ["重要"]
    assert selected("重要词") == [r"\textit{重要词}"]
    assert selected("甲第末尾乙") == ["甲", "第", "末尾", "乙"]
    assert selected(rendered[1:-1]) == [text[1:-1]]
    assert selected(rendered) == [text]
    # Source annotations stay literal even when they cover a whole argument.
    start = text.index("重要词")
    ids = layout.project("p", Span(start, start+3), contained=True)
    assert len(ids) == 3 and all(layout.hits[i].span.a >= start for i in ids)


@pytest.mark.parametrize("gap", [r"\label{internal}", r"\input{other}", r"\par", r"\one \two", "省略的文字"])
def test_two_text_matches_do_not_authorize_swallowing_an_unrelated_gap(gap):
    text = f"前 {gap} 后"
    layout = html_layout({"p": Source(text)}, {"1": "p"}, [
        dict(tag="1", line=1, endLine=1, kind="text", text="前 生成 后")])
    assert [text[s.a:s.b] for _, s in layout.select(list(range(len(layout.hits))))] == ["前", "后"]
