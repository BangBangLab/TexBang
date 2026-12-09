"""Shared fixtures for TexBang lab platform tests.

Redirects XDG state directories before importing `server.main` so standalone
runs of `pytest tests/texbang/` never touch a developer's real state.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

_STATE = Path(tempfile.mkdtemp(prefix="texbang-tests-"))
atexit.register(shutil.rmtree, _STATE, ignore_errors=True)
os.environ.setdefault("XDG_DATA_HOME", str(_STATE / "data"))
os.environ.setdefault("XDG_CONFIG_HOME", str(_STATE / "config"))
os.environ.setdefault("NEXTTEX_SCRIPTED_AGENT", "reply")
os.environ.setdefault("NEXTTEX_COLLAB_TRANSPORT", "loopback")
