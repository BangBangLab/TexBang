"""Round trips between the two previews and edited manuscript sources."""
import shutil
import subprocess

import pytest

from nexttex.compile import ProjectPaths
from nexttex.highlights.layout import html_layout
from nexttex.highlights.pdf import pdf_layout
from nexttex.highlights.source import Source, Span

PAPER = r"""\documentclass{article}
\begin{document}
A precision test with precision repeated.

\begin{table}[ht]
\centering
\caption{Ablation results}\label{tab:ablation}
\begin{tabular}{lrr}
Method & Acc & F1 \\
Baseline & 91.2 & 91.2 \\
Ours & 92.4 & 91.2 \\
\end{tabular}
\end{table}
\begin{equation} E=mc^2 \label{eq:mass} \end{equation}
\end{document}
"""


def preview(tmp_path, engine, text):
    if not shutil.which(engine) or not shutil.which("pdftotext"):
        pytest.skip("requires TeX and Poppler")
    paths = ProjectPaths(root=tmp_path, main=tmp_path / "demo.tex", build_dir=tmp_path)
    paths.main.write_text(text, encoding="utf-8")
    subprocess.run([engine, "-interaction=batchmode", "-no-shell-escape", "-synctex=1", "demo.tex"],
                   check=True, cwd=tmp_path, timeout=40, capture_output=True)
    return pdf_layout(paths, paths.pdf, paths.synctex, {"demo.tex": text})


def grid(source):
    blocks = [dict(tag="7", line=8, endLine=12, kind="table_cell", row=p.meta["rowIndex"],
                   column=p.meta["columnIndex"], text=source.text[p.a:p.b])
              for p in source.parts if p.kind == "table_cell"]
    return html_layout({"demo.tex": source}, {"7": "demo.tex"}, blocks)


@pytest.mark.parametrize("engine", ["pdflatex", "xelatex", "lualatex"])
def test_pdf_to_html_and_back_distinguishes_repeated_table_values(engine, tmp_path):
    pdf = preview(tmp_path, engine, PAPER)
    src = pdf.sources["demo.tex"]
    html = grid(src)
    cells = [(i, h.span) for i, h in enumerate(pdf.hits) if h.span.kind == "table_cell"]
    assert len(cells) == 9
    assert [(s.meta["rowIndex"], s.meta["columnIndex"]) for _, s in cells] == [
        (row, col) for row in (1, 2, 3) for col in (1, 2, 3)
    ]
    [(path, cell)] = pdf.select([cells[5][0]])
    assert cell.meta["row"] == "Baseline" and cell.meta["column"] == "F1"
    assert cell.meta["label"] == "tab:ablation"
    assert html.project(path, cell) == [5]
    assert pdf.project(path, html.select([5])[0][1]) == [cells[5][0]]
    [(path, table)] = pdf.select([i for i, _ in cells])
    assert (table.kind, table.meta["caption"]) == ("table", "Ablation results")
    assert html.project(path, table) == list(range(9))
    words = [h.span.a for h in pdf.hits if PAPER[h.span.a:h.span.b] == "precision"]
    assert words == [PAPER.index("precision"), PAPER.rindex("precision")]
    assert any(h.span.kind == "equation" and h.span.meta["label"] == "eq:mass" for h in pdf.hits)
    changed = PAPER.replace("A precision", "A longer introduction.\n\nA precision").replace(
        "Acc & F1", "F1 & Acc").replace("91.2 & 91.2", "97.5 & 91.2")
    later = preview(tmp_path, engine, changed)
    edited = later.sources[path].locate(src.identity(cell), (cell.a, cell.b))
    assert changed[edited.a:edited.b] == "97.5"
    [hit] = later.project(path, edited)
    assert later.hits[hit].span.meta["columnIndex"] == 2


def test_removed_row_and_ambiguous_words_are_not_transferred_to_other_values():
    src = Source(PAPER)
    cell = grid(src).hits[5].span
    changed = Source("\n".join(line for line in PAPER.splitlines() if "Baseline" not in line))
    assert changed.locate(src.identity(cell), (cell.a, cell.b)) is None
    old = Source("original target only")
    item = old.identity(Span(9, 15))
    assert Source("target target").locate(item) is None
    assert Source("original revised phrase only").locate(item) == Span(9, 23)


def test_html_unicode_cell_grouping_and_whitespace():
    text = "章节 🙂 标注\n" + PAPER
    src = Source(text)
    html = html_layout({"a.tex": src}, {"1": "a.tex"}, [
        dict(tag="1", line=1, endLine=1, kind="text", text="章节 🙂 标注"),
    ])
    assert html.select([3, 4]) == [("a.tex", Span(5, 7))]
    assert html.select([3], "after") == [("a.tex", Span(6, 6, "gap"))]
    assert src.region(1, 1, 6, 8) == Span(5, 7)
    for args in [(0, 1), (1, 2, -1), (1, 1, 3, 2), (1, 1, 1, 9)]:
        with pytest.raises(ValueError):
            src.region(*args)


def test_identical_word_surviving_elsewhere_does_not_hide_a_rewrite_or_deletion():
    text = "Old line about accuracy.\n\nAnother paragraph mentions accuracy too."
    src = Source(text)
    at = text.index("accuracy")
    item = src.identity(Span(at, at + 8))
    removed = Source(text.replace("accuracy", "", 1))
    assert removed.locate(item, (at, at)) is None
    edited = Source(text.replace("accuracy", "precision", 1))
    updated = edited.locate(item, (at, at))
    assert edited.text[updated.a:updated.b] == "precision"


def test_live_unicode_positions_survive_multiple_edits_and_a_file_rename():
    from pycrdt import Doc, Text
    from server.collab.highlights import anchor, describe

    class Store:
        files = {"id": {"path": "chapter.tex"}}
        doc = Doc({"text": Text("开头 🙂 第一段的内容。\n\n第二段正文需要修改，这里是结尾。")})

        def file_id_for(self, path):
            return "id"

        def body(self, file_id):
            return self.doc["text"]

    store = Store()
    body = store.body("id")
    at = str(body).index("需要修改")
    item = anchor(store, "chapter.tex", Span(at, at+4))
    body.insert(0, "新章节\n")
    body.insert(0, "又一章 🙂\n")
    store.files["id"]["path"] = "intro.tex"
    result = describe(store, item, agent=True)
    assert (result["file"], result["startLine"], result["startColumn"]) == ("intro.tex", 5, 6)
    assert result["selectedText"] == "需要修改"
    start = len(str(body)[:str(body).index("需要修改")].encode())
    del body[start:start+len("需要修改".encode())]
    body.insert(start, "应该完善")
    assert describe(store, item, agent=True)["selectedText"] == "应该完善"


def test_table_parser_keeps_multicolumn_and_escaped_separators_in_one_cell():
    text = r"""\begin{table}
\begin{tabular}{lrr}
\toprule
Name & Rate & Score \\
\midrule
A \& B & \multicolumn{2}{c}{not available} \\
\bottomrule
\end{tabular}
\caption{Sample}\label{tab:sample}
\end{table}"""
    src = Source(text)
    cells = [p for p in src.parts if p.kind == "table_cell"]
    assert len(cells) == 5
    assert cells[-1].meta["column"] == "Rate"
    assert cells[-1].meta["colspan"] == 2
    assert cells[-1].meta["caption"] == "Sample"


def test_html_uses_unicode_source_columns_when_identical_phrases_share_a_line():
    text = "第一处：这里。第二处：这里。"
    src = Source(text)
    offset = text.rindex("这里")
    html = html_layout({"chapter.tex": src}, {"2": "chapter.tex"}, [
        dict(line=1, endLine=1, sourceColumn=offset+1, tag="2", kind="text", text="这里"),
    ])
    assert html.select([0, 1]) == [("chapter.tex", Span(offset, offset+2))]


def test_inline_math_in_a_cell_keeps_the_table_identity(tmp_path):
    paper = PAPER.replace("91.2 & 91.2", r"$91.2$ & \textbf{91.2}")
    pdf = preview(tmp_path, "pdflatex", paper)
    cells = [hit.span for hit in pdf.hits if hit.span.kind == "table_cell"]
    assert [c.meta["column"] for c in cells if c.meta["row"] == "Baseline"] == ["Method", "Acc", "F1"]
    assert pdf.select([i for i, hit in enumerate(pdf.hits) if hit.span.kind == "table_cell"])[0][1].kind == "table"


def test_a_full_figure_and_its_image_have_separate_source_ranges(tmp_path):
    if not shutil.which("kpsewhich") or subprocess.run(["kpsewhich", "example-image-a.pdf"],
                                                       capture_output=True).returncode:
        pytest.skip("TeX Live example-image-a is unavailable")
    paper = r"""\documentclass{article}
\usepackage{graphicx}
\begin{document}
The figure is here.
\begin{figure}[h]
\centering
\includegraphics[width=3cm]{example-image-a}
\caption{An included chart}\label{fig:demo}
\end{figure}
\end{document}
"""
    pdf = preview(tmp_path, "pdflatex", paper)
    [image] = [i for i, hit in enumerate(pdf.hits) if hit.span.kind == "image"]
    selected = pdf.select([image])[0][1]
    assert selected.meta["label"] == "fig:demo"
    assert selected.meta["name"] == "example-image-a"
    assert pdf.hits[image].box[3] == pytest.approx(85/612, abs=.01)
    whole = pdf.select([i for i, hit in enumerate(pdf.hits) if hit.span.kind in ("caption", "image")])
    assert len(whole) == 1 and whole[0][1].kind == "figure"


def test_a_renamed_header_keeps_its_own_box():
    src = Source(PAPER)
    header = grid(src).hits[1].span
    edited = Source(PAPER.replace("Acc & F1", "Accuracy & F1"))
    current = edited.locate(src.identity(header))
    assert current.meta["column"] == "Accuracy"
    assert edited.text[current.a:current.b] == "Accuracy"


@pytest.mark.parametrize("engine", ["pdflatex", "xelatex", "lualatex"])
def test_pdf_command_fragments_custom_definitions_and_wrappers_share_the_source(engine, tmp_path):
    paragraph = r"Study \LaTeX{} with \emph{lshort}, \TeX{} and \LaTeX."
    custom = r"Using \productName{} with \houseStyle{two words}."
    text = r"""\documentclass{article}
\newcommand{\productName}{Example Project}
\newcommand{\houseStyle}[1]{\textbf{#1}}
\begin{document}
""" + paragraph + "\n\n" + custom + "\n" + r"\end{document}"
    layout = preview(tmp_path, engine, text)
    # Use the physical rows. A missed command must fail even if other words
    # on either side of its location still have good source positions.
    ids = [i for i, h in enumerate(layout.hits) if h.box[2] < .25]
    assert [text[s.a:s.b] for _, s in layout.select(ids)] == [paragraph, custom]
    for call in (r"\LaTeX{}", r"\emph{lshort}", r"\TeX{}", r"\productName{}", r"\houseStyle{two words}"):
        start = text.index(call, text.index(paragraph))
        span = Span(start, start+len(call))
        hits = layout.project("demo.tex", span)
        assert hits and layout.select(hits) == [("demo.tex", span)]
