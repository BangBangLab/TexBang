"""The live reader shares immutable exports while retaining the page's security policy."""
import asyncio
import hashlib
import json
import threading
from io import BytesIO
from zipfile import ZipFile

from fastapi import HTTPException
from starlette.testclient import TestClient

from nexttex import paperhtml, webbuild, webmap
from nexttex.project import Project
from server import main


def test_build_with_private_locations_keeps_the_previous_producers_pages_and_zip(
    client, project, project_dir, tmp_path, monkeypatch
):
    paper = Project.open(project_dir)
    source = project_dir / "main.tex"
    store = tmp_path / "builds"
    bindings = tmp_path / "bindings"
    bindings.mkdir()
    monkeypatch.setattr(webbuild, "store", lambda _: store)
    monkeypatch.setattr(webbuild, "BINDINGS", bindings)
    profile = (webbuild.BUILD_CONFIG / "ar5iv-profile.json").read_bytes()
    options = json.loads(profile)
    assert "--source-map" not in options
    fonts = (webbuild.BUILD_CONFIG / "fonts.sha256").read_bytes()
    old = {}
    # An already-running older worker reads the shared profile at build
    # time. Both its normal profile and one edited during an upgrade can
    # leave website.zip as a successful cache hit without any source map.
    for index, policy in enumerate((profile, json.dumps([*options, "--source-map"]).encode())):
        digest = hashlib.sha256(b"OmniTex-web-4\0oxide-0.8.0\0" + policy + fonts + b"main.tex\0")
        digest.update(paperhtml.VERSION.encode() + b"\0")
        snapshot = tmp_path / f"old-snapshot-{index}"
        snapshot.mkdir()
        webbuild._snapshot(paper, snapshot, digest)
        key = digest.hexdigest()
        archived = store / key
        (archived / "site").mkdir(parents=True)
        html = f"Archived page {index}".encode()
        (archived / "site/index.html").write_bytes(html)
        (archived / paperhtml.VERSION).touch()
        with ZipFile(archived / "website.zip", "w") as archive:
            archive.writestr("index.html", html)
        old[key] = html, (archived / "website.zip").read_bytes()

    def mapped(main, snapshot, site, _options, _stop, context):
        assert context.project_id == paper.id
        (snapshot.parent / "source-map.log").write_text(f"Info:source-map:source [0] {main}\n")
        (site / "index.html").write_text('<p data-sourcepos="0:1:1">New paper</p>')
        return ""

    def pack(site, destination, _options):
        with ZipFile(destination, "w") as archive:
            archive.write(site / "index.html", "index.html")

    monkeypatch.setattr(webbuild, "_convert", mapped)
    monkeypatch.setattr(webbuild, "_pack", pack)
    new = webbuild.build(paper, source)
    assert new not in old
    api = f"/api/projects/{project['id']}"
    params = {"document": "main.tex"}
    assert client.get(f"{api}/web-source-map/{new}", params=params).json()["sources"]["0"]["path"] == "main.tex"
    for key, (html, archive) in old.items():
        assert client.get(f"{api}/web-builds/{key}/site/index.html").content == html
        assert client.get(f"{api}/web-builds/{key}/website.zip").content == archive
        assert client.get(f"{api}/web-source-map/{key}", params=params).status_code == 404


def test_only_the_requested_document_can_be_embedded(client, project, tmp_path, monkeypatch):
    build_id = "a" * 64
    site = tmp_path / "web" / build_id / "site"
    site.mkdir(parents=True)
    (site / "index.html").write_text("<p>Hello</p>")
    (site / "paper.css").write_text("p{color:black}")
    with ZipFile(site.parent / "website.zip", "w") as bundle:
        bundle.write(site / "index.html", "index.html")
    monkeypatch.setattr(webbuild, "store", lambda _: site.parent.parent)
    base = f"/api/projects/{project['id']}/web-builds/{build_id}"
    old = client.get(f"{base}/site/index.html")
    embedded = client.get(f"{base}/site/index.html?embed=1")
    assert old.content == embedded.content == b"<p>Hello</p>"
    assert old.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in old.headers["content-security-policy"]
    assert embedded.headers["x-frame-options"] == "SAMEORIGIN"
    policy = embedded.headers["content-security-policy"]
    assert "frame-ancestors 'self'" in policy
    assert "script-src 'none'" in policy and "form-action 'none'" in policy
    css = client.get(f"{base}/site/paper.css?embed=1")
    assert css.headers["x-frame-options"] == "DENY" and "immutable" in css.headers["cache-control"]
    archive = client.get(f"{base}/website.zip")
    with ZipFile(BytesIO(archive.content)) as bundle:
        assert bundle.read("index.html") == b"<p>Hello</p>"
    assert archive.headers["cache-control"] == embedded.headers["cache-control"] == "private, no-cache"
    assert archive.headers["content-disposition"].startswith("attachment;")
    assert client.get(f"{base}/warnings.txt?embed=1").status_code == 404
    assert client.get(f"/api/projects/{project['id']}/web-source-map/{build_id}",
                      params={"document": "main.tex"}).status_code == 404
    assert client.get("/api/auth?embed=1").headers["x-frame-options"] == "DENY"
    with TestClient(main.app) as anonymous:
        assert anonymous.get(f"{base}/site/index.html?embed=1").status_code == 401
        assert anonymous.get(f"{base}/website.zip?theme=dark").status_code == 401
        events = f"/api/projects/{project['id']}/web-preview/events?document=main.tex"
        assert anonymous.get(events).status_code == 401


def test_archived_paper_and_offline_pages_use_the_selected_theme(client, project, tmp_path, monkeypatch):
    build_id = "c" * 64
    site = tmp_path / build_id / "site"
    site.mkdir(parents=True)
    credit = ('<div class="ltx_page_logo">Generated  by '
              '<a href="http://dlmf.nist.gov/LaTeXML/" class="ltx_LaTeXML_logo">'
              '<span>LaTeXML</span><img src="data:image/png;base64,eA==" alt="Mascot Sammy">'
              '</a> oxide</div>')
    content = ('<article><math><mi>x</mi></math><img src="figure.png">'
               '<a href="#bib">[1]</a><p id="bib">论文 '
               '<a href="http://dlmf.nist.gov/LaTeXML/">LaTeXML</a></p></article>')
    navigation = '<nav><a href="#bib">Bibliography</a></nav><p>Author’s colophon</p>'
    original = ('<!DOCTYPE html><html lang="zh"><head><title>Paper</title>\n'
                '<!--Generated by LaTeXML oxide (version 0.8.0) http://dlmf.nist.gov/LaTeXML/.-->'
                f'</head><body>{content}<footer class="ltx_page_footer">{credit}</footer>'
                f'<footer class="ltx_page_footer">{navigation}{credit}</footer></body></html>')
    index = site / "index.html"
    index.write_text(original, encoding="utf-8")
    archive = site.parent / "website.zip"
    offline_css = b"@font-face{src:url('data:font/woff2;base64,eA==')}"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("index.html", original)
        bundle.writestr("chapters/one.html", original)
        bundle.writestr("figure.png", b"untouched figure")
        bundle.writestr("fonts.css", offline_css)
    original_zip = archive.read_bytes()
    monkeypatch.setattr(webbuild, "store", lambda _: tmp_path)
    base = f"/api/projects/{project['id']}/web-builds/{build_id}"

    for theme in ("dark", "light", "auto"):
        suffix = f"?theme={theme}"
        online = client.get(f"{base}/site/index.html{suffix}")
        embedded = client.get(f"{base}/site/index.html{suffix}&embed=1")
        assert online.status_code == embedded.status_code == 200
        assert online.content == embedded.content
        assert online.headers["x-frame-options"] == "DENY"
        assert embedded.headers["x-frame-options"] == "SAMEORIGIN"
        html = online.text
        root = '<html lang="zh"' + ("" if theme == "auto" else f' data-theme="{theme}"') + ">"
        assert root in html and html.count('<style id="omnitex-paper-') == 1
        assert 'ltx_page_logo' not in html and 'Mascot Sammy' not in html
        assert '<!--Generated by LaTeXML' not in html
        assert content in html
        assert html.count("<footer") == 1 and f">{navigation}</footer>" in html
        result = client.get(f"{base}/website.zip{suffix}")
        assert result.status_code == 200
        with ZipFile(BytesIO(result.content)) as bundle:
            assert bundle.read("index.html") == bundle.read("chapters/one.html") == online.content
            assert bundle.read("figure.png") == b"untouched figure"
            assert bundle.read("fonts.css") == offline_css
        assert client.get(f"{base}/website.zip{suffix}").content == result.content
    assert client.get(f"{base}/site/index.html?theme=invalid").status_code == 422
    assert index.read_text(encoding="utf-8") == original
    assert archive.read_bytes() == original_zip


def test_archived_pdf_figure_becomes_a_vector_image_online_and_offline(client, project, tmp_path, monkeypatch):
    build_id = "d" * 64
    site = tmp_path / build_id / "site"
    (site / "chapters").mkdir(parents=True)
    vector = b'<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0 H99"/></svg>'
    (site / "plot.svg").write_bytes(vector)
    html = ('<html><head><style id="omnitex-paper-v1-0123456789ab">/* old */</style></head><body>'
            '<figure id="fig1"><a href="#fig1"><object class="ltx_graphics ltx_img_landscape" '
            'id="plot" type="image/svg+xml" data="../plot.svg" width="90" height="60" '
            'style="aspect-ratio:3/2" aria-label="能量 &amp; mass"><p>能量 &amp; mass</p></object></a>'
            '<figcaption>Figure 1</figcaption></figure></body></html>')
    page = site / "chapters/one.html"
    page.write_text(html, encoding="utf-8")
    archive = site.parent / "website.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("chapters/one.html", html)
        bundle.writestr("plot.svg", vector)
    original_zip = archive.read_bytes()
    monkeypatch.setattr(webbuild, "store", lambda _: tmp_path)
    base = f"/api/projects/{project['id']}/web-builds/{build_id}"
    assert client.get(base + "/site/plot.svg").content == vector
    for theme in ("auto", "light", "dark"):
        online = client.get(base + "/site/chapters/one.html", params={"theme": theme})
        embedded = client.get(base + "/site/chapters/one.html", params={"theme": theme, "embed": 1})
        assert online.status_code == embedded.status_code == 200
        assert online.content == embedded.content and '<object' not in online.text
        assert "object-src 'none'" in embedded.headers["content-security-policy"]
        assert '<figure id="fig1"><a href="#fig1"><img src="../plot.svg" alt="能量 &amp; mass"' in online.text
        assert 'class="ltx_graphics ltx_img_landscape" id="plot" width="90" height="60"' in online.text
        assert 'style="aspect-ratio:3/2"' in online.text
        assert '</a><figcaption>Figure 1</figcaption></figure>' in online.text
        download = client.get(base + "/website.zip", params={"theme": theme})
        with ZipFile(BytesIO(download.content)) as bundle:
            assert bundle.read("chapters/one.html") == online.content
            assert bundle.read("plot.svg") == vector
    assert page.read_text(encoding="utf-8") == html and archive.read_bytes() == original_zip


def test_svg_rewrite_preserves_other_markup_and_only_activates_export_relative_images():
    def obj(src, content="", mime="image/svg+xml", cls="ltx_graphics"):
        return f'<object class="{cls}" type="{mime}" data="{src}">{content}</object>'

    other = [obj("https://example.org/plot.svg"), obj("//example.org/plot.svg"), obj("/plot.svg"),
             obj("%2e%2e/plot.svg"), obj(r"\\example.org\plot.svg"), obj("data:image/svg+xml,logo.svg"),
             obj("plot.svg", '<a href="legend.html">Figure data</a>'), obj("plot.svg", cls="author"),
             obj("plot.pdf", mime="application/pdf"), f'<!--{obj("comment.svg")}-->',
             f'<math><annotation-xml>{obj("math.svg")}</annotation-xml></math>',
             '<img src="original.png" alt="Canvas">']
    html = ('<html><head></head><body>' + ''.join(other) + obj('sub/曲线.svg', '<p>Growth &amp; decay</p>')
            + obj('mass-energy.svg') + '</body></html>')
    result = paperhtml.render(html)
    assert all(original in result for original in other)
    assert '<img src="sub/曲线.svg" alt="Growth &amp; decay"' in result
    assert '<img src="mass-energy.svg" alt="mass energy"' in result
    assert paperhtml.render(result) == result
    mapped = obj("plot.svg").replace("<object ", '<object data-sourcepos="1:9:2-1:9:14" ')
    assert 'data-sourcepos="1:9:2-1:9:14"' in paperhtml.render(html.replace(obj("mass-energy.svg"), mapped))
    malformed = mapped.replace("1:9:2-1:9:14", "invalid-locator")
    assert "invalid-locator" not in paperhtml.render(html.replace(obj("mass-energy.svg"), malformed))


def test_pinned_pdf_and_html_never_fall_back_to_another_document(client, opened):
    api = f"/api/projects/{opened['id']}"
    assert client.post(api + "/compile", json={"document": "gone.tex"}).status_code == 404
    assert client.get(api + "/pdf?document=gone.tex").status_code == 404
    assert client.get(api + "/web-preview/events?document=gone.tex").status_code == 404
    assert client.post(api + "/web-build", json={"document": "gone.tex"}).status_code == 404
    assert client.get(api + "/synctex/forward", params={"document": "gone.tex", "path": "main.tex",
                                                         "line": 1}).status_code == 404
    assert client.get(api + "/synctex/inverse", params={"document": "gone.tex", "page": 1,
                                                         "x": 0, "y": 0}).status_code == 404


def test_web_locations_are_private_and_pinned_to_their_project_main_and_build(client, project,
                                                                              project_dir, tmp_path, monkeypatch):
    build = "d" * 64
    base = f"/api/projects/{project['id']}"
    monkeypatch.setattr(webbuild, "store", lambda pid: tmp_path / "html" / pid)
    output = webbuild.store(project["id"]) / build
    output.mkdir(parents=True)
    map_file = webmap.private_map(output, "main.tex")
    contents = {"version": 1, "document": "main.tex", "build": build, "sources": {}}
    map_file.write_text(json.dumps(contents))
    url = f"{base}/web-source-map/{build}"
    params = {"document": "main.tex"}
    response = client.get(url, params=params)
    assert response.status_code == 200 and response.json() == contents
    assert response.headers["cache-control"] == "private, no-store"
    assert project["id"] not in main.SESSIONS
    (project_dir / "other.tex").touch()
    assert client.get(url, params={"document": "other.tex"}).status_code == 404
    assert client.get(url, params={"document": "../main.tex"}).status_code == 404
    assert client.get(url.replace(build, "b" * 64), params=params).status_code == 404
    assert client.get(url.replace(project["id"], "unknown"), params=params).status_code == 404
    assert client.get(f"{base}/web-builds/{build}/{map_file.name}").status_code == 404
    assert client.get(url, params=params, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    with TestClient(main.app) as anonymous:
        assert anonymous.get(url, params=params).status_code == 401
    (project_dir / "main.tex").unlink()
    assert client.get(url, params=params).status_code == 404


def test_a_manual_rebuild_starts_html_even_before_the_pdf_can_finish(client, opened, tmp_path, monkeypatch):
    session = main.SESSIONS[opened["id"]]
    session.project.config.autocompile = False
    converted = threading.Event()
    store = tmp_path / "html"
    monkeypatch.setattr(webbuild, "store", lambda _: store)

    def html(project, source, stop):
        output = store / ("b" * 64)
        (output / "site").mkdir(parents=True)
        (output / "site/index.html").write_text("A page")
        (output / "warnings.txt").write_text("")
        (output / "website.zip").touch()
        converted.set()
        return output.name

    async def pdf(**_):
        # The HTML button and a manual rebuild reach distinct workers.
        assert await asyncio.to_thread(converted.wait, 2)
        raise HTTPException(422, "The PDF engine failed.")

    monkeypatch.setattr(webbuild, "build", html)
    monkeypatch.setattr(session, "compile", pdf)
    watcher = session.web_previews.watch("main.tex")
    queue = client.portal.call(watcher.__enter__)
    try:
        result = client.post(f"/api/projects/{opened['id']}/compile", json={"document": "main.tex"})
        assert result.status_code == 422
        async def finished():
            while True:
                update = await queue.get()
                if not update["building"] and update["result"]:
                    return update
        assert client.portal.call(lambda: asyncio.wait_for(finished(), 2))["error"] == ""
        # Only an HTML window remains. An outside write is allowed to
        # schedule its own HTML conversion without scheduling a PDF.
        session.project.config.autocompile = True
        client.portal.call(session.schedule_compile)
        assert session.documents["main.tex"].debounce is None
    finally:
        client.portal.call(watcher.__exit__, None, None, None)
