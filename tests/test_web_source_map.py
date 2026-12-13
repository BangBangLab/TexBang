"""The HTML reader can resolve only the project sources read by its own build."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from threading import Barrier
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from nexttex import webbuild, webmap
from nexttex.project import Project


def test_private_decoder_uses_only_original_inputs_and_the_editors_line_encoding(tmp_path):
    stage = tmp_path / "staging"
    snapshot = stage / "source"
    published = stage / "published"
    project = tmp_path / "manuscript"
    project.mkdir()
    snapshot.mkdir(parents=True)
    published.mkdir()
    files = {"main.tex": b"hello\r\n" + "甲😀乙".encode() + b"\r", "changed.tex": b"old",
             "local.sty": b"private style", ".ssh/private.tex": b"key", "nested/chapter.inc": b""}
    for name, data in files.items():
        target = project / name
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(data)
    roots = webbuild._snapshot(Project.open(project), snapshot, hashlib.sha256())
    (snapshot / "changed.tex").write_text("generated in place")
    (snapshot / "generated.tex").write_text("generated")
    entries = list(files) + ["generated.tex"]
    log = [f"Info:source-map:source [{tag}] {snapshot / name}" for tag, name in enumerate(entries)]
    log.append(f"Info:source-map:source [8] {project / 'main.tex'}")
    log.extend(f"Info:source-map:source [9] {snapshot / source}" for source in ("main.tex", "nested/chapter.inc"))
    (stage / "source-map.log").write_text("\n".join(log), encoding="utf-8")
    webmap.publish(stage, published, "a" * 64, "main.tex", roots)
    decoded = json.loads(webmap.private_map(published, "main.tex").read_text())
    assert set(decoded["sources"]) == {"0", "4"}
    assert decoded["sources"]["0"] == {
        "path": "main.tex", "sha256": hashlib.sha256("hello\n甲😀乙\n".encode()).hexdigest(),
        "lines": ["a430d84680aabd0b", "fcbf431c9906c501", "cbf29ce484222325"],
    }
    assert decoded["sources"]["4"]["lines"] == ["cbf29ce484222325"]
    private = json.dumps(decoded, ensure_ascii=False)
    assert str(tmp_path) not in private and "hello" not in private and "甲😀乙" not in private


def test_concurrent_builds_publish_the_same_complete_reader_and_source_map(tmp_path, monkeypatch):
    project = tmp_path / "paper"
    project.mkdir()
    main = project / "main.tex"
    main.write_text("Only the first source version.")
    paper = Project.open(project)
    store = tmp_path / "builds"
    monkeypatch.setattr(webbuild, "store", lambda _: store)
    rendezvous = Barrier(2)

    def convert(source, snapshot, site, _options, _stop, context):
        assert context.store_dir == store
        assert context.project_id == paper.id
        (snapshot.parent / "source-map.log").write_text(f"Info:source-map:source [0] {source}\n")
        (site / "index.html").write_text('<p data-sourcepos="0:1:1">Reading</p>')
        rendezvous.wait(timeout=3)
        return ""

    def pack(site, archive, _options):
        with ZipFile(archive, "w") as package:
            package.write(site / "index.html", "index.html")

    monkeypatch.setattr(webbuild, "_convert", convert)
    monkeypatch.setattr(webbuild, "_pack", pack)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = (pool.submit(webbuild.build, paper, main) for _ in range(2))
        build = first.result(timeout=6)
        assert second.result(timeout=6) == build
    assert list(store.iterdir()) == [store / build]
    assert json.loads(webmap.private_map(store / build, "main.tex").read_bytes())["sources"]["0"]["path"] == "main.tex"
    assert (store / build / "website.zip").is_file()


def test_converter_error_exposes_only_status_counts(tmp_path, monkeypatch):
    snapshot, site = tmp_path / "source", tmp_path / "site"
    snapshot.mkdir()
    site.mkdir()
    monkeypatch.setenv("TEXBANG_SANDBOX_MODE", "off")

    def failing(command, **kwargs):
        assert command.count("--source-map") == 1
        assert f"--log={tmp_path / 'source-map.log'}" in command
        kwargs["stdout"].write(
            b"Info:source-map:source [0] /private/root/main.tex\n"
            b"private manuscript text and lib/path/writing-style.sty\n"
            b"Conversion failed: 1 fatal error; 1 missing file[private-identity.sty]\n")
        return SimpleNamespace(returncode=1, poll=lambda: 1)

    monkeypatch.setattr(webbuild.subprocess, "Popen", failing)
    with pytest.raises(webbuild.BuildError) as error:
        webbuild._convert_cli(snapshot / "main.tex", snapshot, site, [])
    assert str(error.value) == "1 fatal error; 1 missing file"


def test_converter_reports_missing_binary_cleanly(tmp_path, monkeypatch):
    snapshot, site = tmp_path / "source", tmp_path / "site"
    snapshot.mkdir()
    site.mkdir()
    missing = tmp_path / "absent" / "latexml_oxide"
    monkeypatch.setenv("TEXBANG_SANDBOX_MODE", "off")
    monkeypatch.setattr(webbuild, "converter_binary", lambda: missing)
    with pytest.raises(webbuild.BuildError, match="not installed"):
        webbuild._convert_cli(snapshot / "main.tex", snapshot, site, [])


def test_converter_binary_honors_env_override(tmp_path, monkeypatch):
    fake = tmp_path / "latexml_oxide"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("TEXBANG_LATEXML_OXIDE", str(fake))
    assert webbuild.converter_binary() == fake


class _Locators(HTMLParser):
    def __init__(self):
        super().__init__()
        self.nodes = []

    def handle_starttag(self, tag, attrs):
        location = dict(attrs).get("data-sourcepos")
        if location:
            self.nodes.append((tag, location))


@pytest.mark.skipif(not webbuild.converter_binary().is_file(),
                    reason="the packaged ar5iv converter is not installed")
def test_immutable_native_html_map_and_offline_archive(tmp_path, monkeypatch):
    project = tmp_path / "writer"
    project.mkdir()
    main = project / "main.tex"
    main.write_text("\\documentclass{article}\n\\begin{document}\n"
                    "\\input{A/研究 notes}\n\\input{B/研究 notes}\n\\end{document}\n", encoding="utf-8")
    chapter = (r"\section{甲😀乙}" + "\nChinese 第一段。\n\n" + r"\begin{itemize}" + "\n"
               + r"\item 一" + "\n" + r"\item 二" + "\n" + r"\end{itemize}" + "\n\n"
               + r"\begin{equation}" + "\nx^2+y^2=z^2\n" + r"\end{equation}" + "\n")
    for folder, contents in (("A", chapter), ("B", "\\section{Second title}\nSecond.\n")):
        (project / folder).mkdir()
        (project / folder / "研究 notes.tex").write_text(contents, encoding="utf-8")
    paper = Project.open(project)
    store = tmp_path / "web-builds"
    monkeypatch.setattr(webbuild, "store", lambda _: store)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    build = webbuild.build(paper, main)
    output = store / build
    private = webmap.private_map(output, "main.tex")
    decoded = json.loads(private.read_bytes())
    assert (decoded["build"], decoded["document"], decoded["version"]) == (build, "main.tex", 1)
    by_path = {entry["path"]: tag for tag, entry in decoded["sources"].items()}
    assert set(by_path) == {"main.tex", "A/研究 notes.tex", "B/研究 notes.tex"}
    a, b = by_path["A/研究 notes.tex"], by_path["B/研究 notes.tex"]
    assert a != b and decoded["sources"][a]["lines"][0] == "6fe699907e7e6876"
    html = (output / "site/index.html").read_text(encoding="utf-8")
    parser = _Locators()
    parser.feed(html)
    assert ("h2", f"{a}:1:1-{a}:1:14") in parser.nodes
    assert any(tag == "h2" and pos.startswith(f"{b}:1:") for tag, pos in parser.nodes)
    assert any(tag == "li" and pos.startswith(f"{a}:5:") for tag, pos in parser.nodes)
    assert ("math", f"{a}:9:1-{a}:11:15") in parser.nodes
    assert not any(tag in {"mi", "mo", "mn"} for tag, _ in parser.nodes)
    assert str(tmp_path) not in html and "研究 notes.tex" not in html
    with ZipFile(output / "website.zip") as archive:
        assert archive.read("index.html").decode() == html
        assert not any("source-map" in name or name.endswith((".tex", ".log")) for name in archive.namelist())
    assert not list(output.rglob("*.log"))
    monkeypatch.setattr(webbuild, "_convert", lambda *_: pytest.fail("cached build was recompiled"))
    assert webbuild.build(paper, main) == build


def test_indirect_manuscript_inputs_have_a_verified_digest_but_no_navigation_tag(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (tmp_path / "source-map.log").write_text("")
    paths = [root / name for name in ("symbols.tex", "changed.tex", "other.tex")]
    for p in paths:
        p.write_bytes(b"symbol\r\n")
    inputs = {p.relative_to(root): hashlib.sha256(p.read_bytes()).digest() for p in paths[:2]}
    paths[1].write_text("changed")
    webmap.publish(tmp_path, tmp_path, "a"*64, "main.tex", inputs,
                   indirect=tuple(p.relative_to(root) for p in paths))
    data = json.loads(webmap.private_map(tmp_path, "main.tex").read_text())
    assert data["sources"] == {}
    assert [e["path"] for e in data["indirect"]] == ["symbols.tex"]
    assert data["indirect"][0]["sha256"] == hashlib.sha256(b"symbol\n").hexdigest()
