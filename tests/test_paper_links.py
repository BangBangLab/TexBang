"""Readers share a single index and stop refreshing when their project closes."""

import asyncio

import pytest

from nexttex.project import Project
from server.events import Broadcaster
from server.paper_links import PaperLinks


@pytest.mark.asyncio
async def test_first_requests_share_the_walk_and_close_cancels_the_refresh(tmp_path):
    scans = []

    def inputs():
        scans.append(1)
        return [], [], [], set()

    links = PaperLinks(Project.open(tmp_path), inputs, Broadcaster())
    change = {"type": "files_changed", "paths": ["ref.pdf"], "structural": True}
    links.follow(change)
    assert links._timer is None
    assert await asyncio.gather(links.links(), links.links()) == [{}, {}]
    assert len(scans) == 1
    links.follow(change)
    timer = links._timer
    assert timer is not None
    links.close()
    links.follow(change)
    assert timer.cancelled() and links._timer is None
