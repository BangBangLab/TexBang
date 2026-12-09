import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from server import quick_input


URL = "/api/quick-input"


@pytest.fixture
def rules_file(tmp_path, monkeypatch):
    state = tmp_path / "install"
    monkeypatch.setattr(quick_input, "state_home", lambda: state)
    return state / "quick-input.json"


def rule(id="first", **changes):
    return {
        "id": id, "name": "修改标记", "shortcut": "Mod-Alt-Shift-Y", "command": "\\cf",
        "showInMenu": True, "prefix": {"enabled": True, "text": "% @FIX: \n% ", "ownLine": True},
        "suffix": {"enabled": False, "text": " \\\\ ", "ownLine": False},
    } | changes


def test_rules_are_install_state(client, project, project_dir, rules_file):
    before = sorted(project_dir.rglob("*"))
    empty = client.get(URL)
    assert empty.json() == []
    assert empty.headers["cache-control"] == "no-store"
    assert not rules_file.exists()

    first = rule()
    response = client.put(URL, json=first | {"name": "  修改标记  ", "command": " \\cf "})
    assert response.status_code == 200, response.text
    assert response.json() == [first]
    assert json.loads(rules_file.read_text(encoding="utf-8"))["rules"] == [first]
    assert client.get(URL).json() == [first]

    second = rule("second", command="%fix", shortcut="F8")
    assert client.put(URL, json=second).json() == [first, second]
    edited = first | {"name": "Note", "prefix": {"enabled": True, "text": " ", "ownLine": False}}
    assert client.put(URL, json=edited).json() == [edited, second]
    assert client.delete(f"{URL}/first").json() == [second]
    assert sorted(project_dir.rglob("*")) == before


def test_conflicts_and_concurrent_writes_keep_both_rules(client, rules_file):
    first = rule()
    second = rule("second", command="%polish", shortcut="Alt-Shift-;")
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda item: client.put(URL, json=item), [first, second]))
    assert [response.status_code for response in responses] == [200, 200]

    assert client.put(URL, json=rule("other", shortcut="")).status_code == 409
    assert client.put(URL, json=rule("other", command="")).status_code == 409
    assert client.put(URL, json=rule("other", command="cf")).status_code == 422
    assert client.put(URL, json=rule("other", shortcut="Y")).status_code == 422
    assert client.put(URL, json=rule("other", prefix=first["prefix"] | {"enabled": False})).status_code == 422
    assert sorted(client.get(URL).json(), key=lambda item: item["id"]) == [first, second]


def test_import_keeps_existing_rules_and_does_not_restore_deleted_ones(client, rules_file):
    current = rule()
    older = current | {"name": "Old name"}
    other = rule("other", name="Same bindings, different template")
    assert client.put(URL, json=current).status_code == 200

    imported = other | {"command": "", "shortcut": ""}
    expected = [current, imported]
    batch = [older, other, other]
    assert client.post(f"{URL}/import", json=batch).json() == expected
    assert client.post(f"{URL}/import", json=batch).json() == expected
    assert client.delete(f"{URL}/first").json() == [imported]
    assert client.delete(f"{URL}/other").json() == []
    assert client.post(f"{URL}/import", json=batch).json() == []


def test_rules_require_install_authentication(client, rules_file):
    client.cookies.clear()
    assert client.get(URL).status_code == 401
    assert client.put(URL, json=rule()).status_code == 401
    assert client.post(f"{URL}/import", json=[rule()]).status_code == 401
    assert client.delete(f"{URL}/first").status_code == 401
    assert not rules_file.exists()
