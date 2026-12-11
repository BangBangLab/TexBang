"""The templates a blank project can be filled with.

R-096. `GET /api/templates` lists the directories under
`nexttex/templates`, there was one of them, and both callers of
`loadTemplate` passed no name, so the list was never fetched and the
parameter never carried anything. Every new project was an article.
"""

import pytest

from server import main as server_main


def test_every_template_is_offered(client):
    answer = client.get("/api/templates")
    assert answer.status_code == 200
    templates_by_name = {t["name"]: t for t in answer.json()["templates"]}
    names = [t["name"] for t in answer.json()["templates"]]
    # XJTU templates, conferences and academic publishers first, followed by
    # everyday articles, talks and letters.
    assert names == [
        "xjtu-course-report", "xjtu-latex-report",
        "neurips", "icml", "iclr", "cvpr", "acl", "aaai", "ijcai",
        "acm", "ieee-conference", "usenix", "lncs",
        "elsevier", "elsevier-cas", "ieee-journal",
        "springer-nature", "wiley", "taylor-francis", "mdpi", "plos",
        "oup", "ams", "revtex",
        "basic", "report", "thesis", "beamer", "metropolis",
        "letter", "application", "reply", "cv",
    ]
    acm = templates_by_name["acm"]
    assert acm["title"] == "ACM paper" and acm["kind"] == "conference"
    assert acm["class"] == "acmart" and acm["source"].startswith("https://")
    neurips = templates_by_name["neurips"]
    assert neurips["title"] == "NeurIPS" and neurips["kind"] == "conference"
    sn = templates_by_name["springer-nature"]
    assert sn["title"] == "Springer Nature journal" and sn["kind"] == "journal"
    assert isinstance(answer.json()["guides"], list)


def test_a_named_template_is_the_one_that_is_written(client, opened):
    project = opened
    # The route refuses a document with anything in it, which is the whole
    # point of it: this is for the first minute of a project.
    server_main.SESSIONS[project["id"]].paths.main.write_text(
        "\\documentclass{article}\n\\begin{document}\n\\end{document}\n",
        encoding="utf-8",
    )
    answer = client.post(
        f"/api/projects/{project['id']}/template", json={"name": "report"}
    )
    assert answer.status_code == 200
    main = (server_main.SESSIONS[project["id"]].paths.main).read_text(encoding="utf-8")
    assert "\\documentclass[11pt]{report}" in main
    # A report is chapters in their own files, which is the whole reason to
    # have it as a separate template rather than a class option.
    root = server_main.SESSIONS[project["id"]].project.root
    assert (root / "chapters" / "01-introduction.tex").is_file()


def test_the_application_template_is_two_documents_and_the_resume_leads(client, tmp_path):
    """A job application is a resume and a cover letter, each a document of
    its own, with the listing's notes beside them.  There is no `main.tex`:
    the resume is the lead, so it is the document on the strip when the
    project opens, and the letter is a document the writer pulls forward
    by opening it."""
    # A brand new project, as the New button makes one, shaped for the
    # template it names: no blank main.tex, bibliography or figures.
    root = tmp_path / "application-acme"
    project = client.post(
        "/api/projects/create",
        json={"path": str(root), "name": "Acme", "template": "application"},
    ).json()
    assert not (root / "main.tex").exists()
    assert not (root / "references.bib").exists()
    assert not (root / "figures").exists()
    client.post(f"/api/projects/{project['id']}/open")
    answer = client.post(
        f"/api/projects/{project['id']}/template", json={"name": "application"}
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["document"] == "resume.tex"
    assert sorted(answer.json()["written"]) == ["cover-letter.tex", "posting.md", "resume.tex"]
    assert not (root / "main.tex").exists()
    assert not (root / "figures").exists()
    assert "\\documentclass[11pt]{article}" in (root / "resume.tex").read_text(encoding="utf-8")
    assert "\\documentclass[11pt]{letter}" in (root / "cover-letter.tex").read_text(encoding="utf-8")
    assert "# The listing" in (root / "posting.md").read_text(encoding="utf-8")

    documents = client.get(f"/api/projects/{project['id']}/documents").json()
    assert documents["previews"] == ["resume.tex"]
    # The letter is its own document, previewed on request like any other.
    pulled = client.post(
        f"/api/projects/{project['id']}/previews", json={"path": "cover-letter.tex"}
    )
    assert pulled.status_code == 200, pulled.text
    documents = client.get(f"/api/projects/{project['id']}/documents").json()
    assert documents["previews"] == ["resume.tex", "cover-letter.tex"]



@pytest.mark.parametrize("missing, builds", [(["acmart"], 0), ([], 1)])
def test_a_template_that_needs_packages_leaves_the_build_to_the_install(
    client, opened, monkeypatch, missing, builds,
):
    """On the laptop on 29 October 2026 an acm project's first build ran
    before its packages went in and showed "acmart.cls not found". A
    template that names packages to install is built by the install."""
    from nexttex import venues

    session = server_main.SESSIONS[opened["id"]]
    session.paths.main.write_text("", encoding="utf-8")
    scheduled = []
    monkeypatch.setattr(session, "schedule_compile", lambda *a, **k: scheduled.append(1))
    monkeypatch.setattr(venues, "missing", lambda template: list(missing))
    answer = client.post(f"/api/projects/{opened['id']}/template", json={"name": "acm"})
    assert answer.status_code == 200, answer.text
    assert answer.json()["missing"] == missing
    assert len(scheduled) == builds


def test_a_template_nobody_has_is_a_404(client, opened):
    answer = client.post(
        f"/api/projects/{opened['id']}/template", json={"name": "dissertation"}
    )
    assert answer.status_code == 404


def test_every_template_names_the_bibliography_it_ships(client):
    """A template that calls `\\addbibresource` and brings no `.bib` builds
    to an error on the first run, which is the worst possible first minute.
    """
    from pathlib import Path

    root = Path(server_main.__file__).resolve().parent.parent / "nexttex" / "templates"
    for directory in sorted(p for p in root.iterdir() if p.is_dir()):
        # Every document in the template, not only main.tex: the
        # application has two and no main.tex.
        for document in sorted(directory.glob("*.tex")):
            if "\\addbibresource" in document.read_text(encoding="utf-8"):
                assert (directory / "references.bib").is_file(), (
                    f"{directory.name} cites a bibliography it does not ship"
                )


def test_the_manifest_is_never_copied_into_a_project(client, tmp_path):
    """`template.toml` describes a template to NextTex.  It is not a file
    of the writer's, and a new project that arrived with one would carry
    it into every share and every journal upload."""
    root = tmp_path / "talk"
    project = client.post(
        "/api/projects/create", json={"path": str(root), "template": "beamer"}
    ).json()
    client.post(f"/api/projects/{project['id']}/open")
    answer = client.post(f"/api/projects/{project['id']}/template", json={"name": "beamer"})
    assert answer.status_code == 200, answer.text
    assert "template.toml" not in answer.json()["written"]
    assert not (root / "template.toml").exists()


def test_a_seeded_project_holds_no_manifest(project_dir):
    assert (project_dir / "main.tex").is_file()
    assert not (project_dir / "template.toml").exists()


def test_a_template_says_which_packages_this_tex_lacks(client, monkeypatch):
    """Asked of kpsewhich once for every file, and asked again after an
    install, so the row stops offering to install what is now here."""
    from nexttex import venues

    asked = []

    def present(names):
        asked.append(names)
        return {name for name in names if name != "acmart.cls" and name != "totpages.sty"}

    monkeypatch.setattr(venues, "_present", present)
    venues.forget()
    rows = {t["name"]: t for t in client.get("/api/templates").json()["templates"]}
    assert rows["acm"]["missing"] == ["acmart", "totpages"]
    assert rows["ieee-conference"]["missing"] == []
    assert rows["basic"]["missing"] == []
    client.get("/api/templates")
    assert len(asked) == 1
    venues.forget()
    monkeypatch.setattr(venues, "_present", lambda names: None)
    monkeypatch.setattr(venues.texpkg, "manager_here", lambda: ("", ""))
    rows = {t["name"]: t for t in client.get("/api/templates").json()["templates"]}
    # No kpsewhich, as on a machine with no TeX: nobody can say, for the
    # article as for a venue, since it too needs what TinyTeX lacks.
    assert rows["acm"]["missing"] is None
    assert rows["basic"]["missing"] is None
    assert rows["ams"]["missing"] is None
    # A kpsewhich that did not answer beside a manager that can install:
    # every package is named, so the sheet installs them.
    venues.forget()
    monkeypatch.setattr(venues.texpkg, "manager_here", lambda: ("tlmgr", "/t/tlmgr"))
    rows = {t["name"]: t for t in client.get("/api/templates").json()["templates"]}
    assert rows["acm"]["missing"] == list(venues.get("acm").needs)
    venues.forget()


def test_every_venue_template_uses_the_class_it_names():
    from nexttex import venues

    for template in venues.templates():
        if not template.cls:
            continue
        lead = (template.directory / template.lead).read_text(encoding="utf-8")
        assert f"{{{template.cls}}}" in lead.split("\\begin{document}")[0], template.name
        assert template.needs, f"{template.name} names a class and no package for it"
        assert set(template.checked) <= set(template.needs)


def test_local_template_copies_binary_assets_and_applies_engine(client, tmp_path, monkeypatch):
    from nexttex import venues

    extra = tmp_path / "local-templates"
    grad = extra / "graduate-thesis"
    (grad / "Materials").mkdir(parents=True)
    (grad / "template.toml").write_text(
        'title = "Graduate Thesis"\nkind = "xjtu"\norder = 1\n'
        'engine = "xelatex"\nbundled = true\nscaffold = false\n',
        encoding="utf-8",
    )
    (grad / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nThesis starter.\n\\end{document}\n",
        encoding="utf-8",
    )
    pdf_bytes = b"%PDF-1.4\n\x00\xfe\xffbinary-logo\n%%EOF\n"
    (grad / "Materials" / "badge.pdf").write_bytes(pdf_bytes)

    monkeypatch.setenv("TEXBANG_LOCAL_TEMPLATES_DIR", str(extra))
    venues.forget()
    try:
        listed = client.get("/api/templates").json()["templates"]
        assert listed[0]["name"] == "graduate-thesis"
        proj_root = tmp_path / "my-thesis"
        project = client.post(
            "/api/projects/create",
            json={"path": str(proj_root), "name": "My Thesis", "template": "graduate-thesis"},
        ).json()
        client.post(f"/api/projects/{project['id']}/open")
        loaded = client.post(
            f"/api/projects/{project['id']}/template",
            json={"name": "graduate-thesis"},
        )
        assert loaded.status_code == 200, loaded.text
        assert (proj_root / "Materials" / "badge.pdf").read_bytes() == pdf_bytes
        assert 'engine = "xelatex"' in (proj_root / "nexttex.toml").read_text(encoding="utf-8")
    finally:
        venues.forget()
