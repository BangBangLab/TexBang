"""Generated front matter, repeated headings and tables with collapsed SyncTeX lines."""
import gzip
from pathlib import Path
import shutil
import subprocess

import pytest

from nexttex.compile import ProjectPaths
from nexttex.highlights.generated import Generated
from nexttex.highlights.layout import html_layout
from nexttex.highlights.pdf import pdf_layout
from nexttex.highlights.source import Source, Span

MAIN = r"""\title{同一标题}{A shared title}
\thesistitles
\thesiscommittes
\thesistableofcontens
\thesisglossarylist
\thesisdeclarations"""
CHAPTER = r"""\xchapter{说明}{Examples}
\xsection{背景}{Context}
\xsubsection{背景}{Context}
\xsubsection{背景}{Context}
\xsection{摘要}{Abstract}"""


def block(n, text, kind="text", **options):
    return dict(tag="0", line=n, endLine=n, text=text, kind=kind, **options)


def test_two_printings_of_one_title_remain_distinct_after_editing_the_definition():
    blocks = [block(2, "同一标题"), block(3, "同一标题"), block(2, "A shared title")]
    src = Source(MAIN)
    layout = html_layout({"p": src}, {"0": "p"}, blocks)
    spans = [s for _, s in layout.select([0, 1, 2])]
    assert [(s.meta["appearance"], s.meta["argument"]) for s in spans] == [
        ("cover", 1), ("cover", 2), ("committee", 1)]
    assert layout.project("p", spans[-1]) == [1]
    assert layout.project("p", Span(spans[0].a, spans[0].b)) == [0]
    later = Source("% more\n" + MAIN.replace("同一标题", "更新标题"))
    located = later.locate(src.identity(spans[-1]))
    assert later.text[located.a:located.b] == "更新标题"
    assert located.meta["appearance"] == "committee"


def test_contents_links_use_their_language_and_destination_and_do_not_leak_to_the_chapter():
    sources = {"p": Source(MAIN), "c": Source(CHAPTER)}
    blocks = [
        block(4, "4 说明", "contents", targetTag="1", targetLine=1),
        block(4, "4 Examples", "contents", language="contents_en", targetTag="1", targetLine=1),
        block(4, "4.1.2 背景", "contents", targetTag="1", targetLine=4),
        dict(block(1, "4 说明", "heading"), tag="1"),
        block(4, "摘要", "contents"),
        block(6, "第一条声明\n第二条声明"),
    ]
    layout = html_layout(sources, {"0": "p", "1": "c"}, blocks)
    entries = [(h.path, sources[h.path].line(h.span.a), h.span.meta.get("argument")) for h in layout.hits]
    assert entries == [("c", 1, 1), ("c", 1, 2), ("c", 4, 1), ("c", 1, 1),
                       ("p", 4, None), ("p", 6, None), ("p", 6, None)]
    for i, hit in enumerate(layout.hits):
        assert layout.project(hit.path, hit.span) == [i]
    generated = layout.select([5, 6])
    assert [s.meta["rendered"] for _, s in generated] == ["第一条声明", "第二条声明"]
    assert all(s.meta["command"] == "thesisdeclarations" for _, s in generated)
    row = Generated(sources).contents("4.1.1 背景 .... 30", "contents")
    assert row and sources["c"].line(row[1].a) == 3


def test_ambiguous_names_do_not_choose_an_unrelated_chapter_or_field():
    sources = {"a": Source(CHAPTER), "b": Source(CHAPTER), "p": Source(MAIN), "q": Source(MAIN)}
    gen = Generated(sources)
    assert gen.contents("2 说明 ... 22", "contents") is None
    assert gen.contents("2 说明 ... 22", "contents", ("a", 1))[0] == "a"
    assert gen.contents("2 其他说明 ... 22", "contents") is None
    assert gen.field("同一标题", "committee") is None


def test_temporary_html_table_needs_an_unambiguous_verified_caption_and_cell():
    table = r"""\begin{texcodefull}
\begin{table}
\caption{Metrics}
\begin{tabularx}{\linewidth}{Xr}
Name & Count \\
Selected & 9 \\
\end{tabularx}
\end{table}
\end{texcodefull}"""
    src = Source(table)
    blocks = [block(1, "Table 4 Metrics", "caption"), block(1, "Selected", "table_cell", row=2, column=1),
              block(1, "absent", "table_cell", row=2, column=2)]
    layout = html_layout({"a": src}, {}, blocks)
    assert [h.span.kind for h in layout.hits] == ["caption", "table_cell"]
    assert src.line(layout.hits[1].span.a) == 6
    assert html_layout({"a": src, "b": src}, {}, blocks).hits == []
    assert html_layout({"a": src}, {}, blocks[1:]).hits == []


def test_glossary_is_resolved_without_granting_it_an_oxide_tag():
    glossary = Source(r"\addsymbol[1]{$v$}{系统速度}")
    layout = html_layout({"p": Source(MAIN), "symbols": glossary}, {"0": "p"},
                         [block(5, "系统速度", "table_cell", row=1, column=2)])
    [hit] = layout.hits
    assert hit.path == "symbols" and hit.span.meta["argument"] == 2
    assert glossary.text[hit.span.a:hit.span.b] == "系统速度"


@pytest.mark.parametrize("opening,title", [
    (r"\begin{chineseabstract}", "摘    要"),
    (r"\begin{englishabstract}", "ABSTRACT"),
    (r"\begin{abstract}", "Abstract"),
    (r"\thesisacknowledegment", "致  谢"),
    (r"\thesisdecision", "答辩委员会会议决议"),
])
def test_generated_heading_and_body_cannot_borrow_each_others_glyphs(opening, title):
    body = "需要核实摘要。 Abstract and acknowledgments. 致谢与会议决议。"
    src = Source(opening + "\n% optional note\n" + body)
    layout = html_layout({"p": src}, {"0": "p"}, [block(1, title, "heading"), block(3, body)])
    heading = src.region(1, 1)
    assert heading.kind == "heading"
    assert layout.project("p", heading) == [0]
    assert layout.select([0]) == [("p", heading)]
    ids = layout.project("p", src.region(3, 3))
    assert ids and {layout.hits[i].box[0] for i in ids} == {1}
    assert layout.select(ids) == [("p", src.region(3, 3))]
    later = Source("% inserted\n" + src.text)
    assert later.locate(src.identity(heading)) == later.region(2, 2)


def test_unresolved_structure_does_not_search_the_next_paragraph_for_a_shared_word():
    src = Source("\\customheading\n需要核实摘要。")
    layout = html_layout({"p": src}, {"0": "p"}, [block(1, "摘要", "heading")])
    assert layout.hits == []


def test_a_split_pdf_heading_excludes_body_and_folio_with_the_same_locator(tmp_path, monkeypatch):
    # The class assigns all four baselines to one source command. Exercise
    # both the generated-region pass and the subsequent word fallback.
    paths = ProjectPaths(tmp_path, tmp_path / "p.tex", tmp_path)
    with gzip.open(paths.synctex, "wt") as f:
        f.write("Input:1:p.tex\nUnit:65781.76\n{1\n")
        for y in [66, 129, 161, 792]:
            f.write(f"(1,1:74,{y}:448,14,6\n")
        f.write("}1\n")
    lines = [("致谢", 275, 58, 315, 68), ("致", 274, 116, 290, 132),
             ("谢", 306, 116, 322, 132), ("致谢中主要感谢导师。", 98, 152, 264, 164),
             ("31", 513, 786, 522, 795)]
    rows = []
    for text, x, y, r, b in lines:
        bounds = f'xMin="{x}" yMin="{y}" xMax="{r}" yMax="{b}"'
        rows.append(f"<line {bounds}><word {bounds}>{text}</word></line>")
    xml = '<doc><page width="595" height="842">' + "".join(rows) + "</page></doc>"
    monkeypatch.setattr("nexttex.highlights.pdf.submit._run", lambda _: xml)
    layout = pdf_layout(paths, paths.pdf, paths.synctex, {"p.tex": r"\thesisacknowledegment"})
    heading = layout.sources["p.tex"].region(1, 1)
    ids = layout.project("p.tex", heading)
    assert [layout.hits[i].box[2]*842 for i in ids] == pytest.approx([116, 116])


def test_caption_on_a_grid_locator_matches_only_its_own_float():
    src = Source(r"""\begin{table}
\caption{标题层级}
\begin{tabular}{ll}
层级 & 标题 \\
\end{tabular}
\end{table}
\begin{table}
\caption{另一表}
\end{table}""")
    layout = html_layout({"p": src}, {"0": "p"}, [
        block(3, "表 1 标题层级", "caption"), block(3, "另一表", "caption")])
    assert len(layout.hits) == 1
    assert layout.select([0]) == [("p", src.region(2, 2))]


@pytest.mark.parametrize("insert", ["Added nearby.\n\n", "Added nearby.\\par\n"])
def test_a_replacement_can_insert_an_unrelated_paragraph_and_edit_the_selected_one(insert):
    old = "First words with a long distinctive continuation."
    src = Source("Prior.\n\n" + old + "\n\nLater.")
    item = src.identity(src.region(3, 3))
    new = old.replace("First", "Other")
    changed = Source(src.text.replace(old, insert + new))
    for sticky in (None, (item["a"], item["a"] + len(insert + new))):
        span = changed.locate(item, sticky)
        assert changed.text[span.a:span.b] == new


def test_xdv_generated_pages_wrapping_and_repeated_cells_are_located_by_printed_position(tmp_path):
    for name in ("xelatex", "latexmk", "xdvipdfmx", "pdftotext", "fc-match"):
        if not shutil.which(name):
            pytest.skip(f"{name} required")
    if "Noto Serif CJK SC" not in subprocess.check_output(
            ["fc-match", "-f", "%{family}", "Noto Serif CJK SC"], text=True):
        pytest.skip("needs the CJK test font")
    paths = ProjectPaths(tmp_path, tmp_path / "main.tex", tmp_path / "build")
    text = (Path(__file__).parents[1] / "e2e/papers/highlights.tex").read_text(encoding="utf-8")
    paths.main.write_text(text, encoding="utf-8")
    subprocess.run(["latexmk", "-pdfxe", "-outdir=build", "-synctex=1", "-interaction=batchmode",
                    "-no-shell-escape", "main.tex"], cwd=tmp_path, timeout=70, check=True, capture_output=True)
    layout = pdf_layout(paths, paths.pdf, paths.synctex, {"main.tex": text})
    src = layout.sources["main.tex"]
    title = next(h for h in layout.hits if h.box[0] == 1)
    assert src.text[title.span.a:title.span.b] == "文字定位实验"
    toc = [h for h in layout.hits if h.box[0] == 2 and h.span.kind == "heading"]
    assert {src.line(h.span.a) for h in toc} == {15, 17}
    assert all(h.span.meta["appearance"] == "contents" for h in toc)
    assert {layout.hits[i].box[0] for i in layout.project("main.tex", src.region(15, 15))} == {3}
    prose = [i for i, h in enumerate(layout.hits) if h.box[0] == 3 and .17 < h.box[2] < .23]
    assert layout.select(prose) == [("main.tex", src.region(16, 16))]
    cells = sorted((h for h in layout.hits if h.span.kind == "table_cell" and text[h.span.a:h.span.b] == "3"),
                   key=lambda h: (round(h.box[2], 3), h.box[1]))
    assert [(h.span.meta["rowIndex"], h.span.meta["columnIndex"]) for h in cells] == [
        (2, 2), (2, 3), (3, 2), (3, 3)]
    ids = [i for i, h in enumerate(layout.hits) if h.span.kind == "table_cell"]
    assert layout.select(ids)[0][1].kind == "tabularx"
