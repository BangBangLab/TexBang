"""OmniTex keeps papers and state at the install root, with build inputs in source."""

import hashlib
import json
import runpy
from pathlib import Path

from nexttex import sshpaths, webbuild


ROOT = Path(__file__).resolve().parent.parent


def test_launcher_managed_projects_and_ssh_share_the_root(monkeypatch, tmp_path):
    monkeypatch.delenv("OMNITEX_ROOT", raising=False)
    env = runpy.run_path(str(ROOT / "omnitex"))["service_env"]()
    assert Path(env["NEXTTEX_INSTALL_ROOT"]) == Path(env["OMNITEX_ROOT"]) == ROOT
    assert Path(env["XDG_DATA_HOME"]) == ROOT / ".omnitex" / "state"
    for workspace in (ROOT, tmp_path):
        if workspace == tmp_path:
            monkeypatch.setenv("OMNITEX_ROOT", str(workspace))
        assert webbuild.managed_root() == workspace / "projects"
        assert webbuild.store("paper") == workspace / ".omnitex" / "web-builds" / "paper"
        assert sshpaths.projects_root() == workspace / ".omnitex" / "ssh-projects"


def test_offline_resources_and_their_cache_fingerprint_ship_together():
    assert (webbuild.BINDINGS / "ctexart.cls").is_file()
    assert "--pmml" in json.loads((webbuild.BUILD_CONFIG / "ar5iv-profile.json").read_bytes())
    digest = hashlib.sha256()
    for asset in sorted(webbuild.FONTS.iterdir()):
        digest.update(asset.name.encode() + b"\0" + hashlib.sha256(asset.read_bytes()).digest())
    assert (webbuild.BUILD_CONFIG / "fonts.sha256").read_bytes() == (digest.hexdigest() + "\n").encode()
