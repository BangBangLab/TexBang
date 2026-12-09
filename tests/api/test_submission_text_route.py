from nexttex import submission_text
from server import main as server_main


def test_copy_names_the_unbuilt_document_and_passes_the_latest_collaboration_snapshot(
    client, project, project_dir, monkeypatch,
):
    (project_dir / "supplement.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n\\input{front}\n\\end{document}\n", encoding="utf-8",
    )
    front = project_dir / "front.tex"
    front.write_text("On disk", encoding="utf-8")
    base = f"/api/projects/{project['id']}"
    assert client.post(f"{base}/open").status_code == 200

    async def unsaved_edit():
        collab = server_main.SESSIONS[project["id"]].collab
        # Retain the real CRDT update while holding disk projection.
        monkeypatch.setattr(collab, "_schedule", lambda: None)
        text = collab.body(collab.file_id_for("front.tex"))
        del text[:]
        text += "Newest shared text"

    client.portal.call(unsaved_edit)
    assert front.read_text(encoding="utf-8") == "On disk"

    def extract(project, document, field, live):
        assert project.root == project_dir
        assert document == "supplement.tex"
        assert field == "abstract"
        assert live["front.tex"] == "Newest shared text"
        return {"text": live["front.tex"], "formulas": []}

    monkeypatch.setattr(submission_text, "extract", extract)
    response = client.get(f"{base}/submission-text", params={"document": "supplement.tex", "field": "abstract"})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"text": "Newest shared text", "formulas": []}
    assert front.read_text(encoding="utf-8") == "On disk"


def test_copy_rejects_paths_outside_the_project(client, opened, tmp_path):
    (tmp_path / "outside.tex").write_text("An unrelated file.")
    url = f"/api/projects/{opened['id']}/submission-text"
    response = client.get(url, params={"document": "../outside.tex", "field": "title"})
    assert response.status_code == 403
