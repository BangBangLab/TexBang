"""Pin source text at preview time. Build the expensive geometry only on demand."""
from __future__ import annotations

import asyncio
import gzip
import json
import re
from pathlib import Path

from fastapi import HTTPException

from nexttex import webbuild, webmap
from nexttex.highlights.layout import html_layout
from nexttex.highlights.pdf import pdf_layout
from nexttex.highlights.source import digest, source_index
from server import runtime as rt
from server.pdf_version import _pdf_map_version
from texbang.highlights import Conflict

# Inserting new hits changes all subsequent indices. Keep the preview
# digest for restoring rectangles but never accept an older index list.
HIT_VERSION = "3:"


def manuscript(session, name):
    target, path = rt.safe_rel_user_path(session, name)
    if not webmap.source_candidate(Path(path)) or not target.is_file():
        raise ValueError("Expected an editable manuscript source")
    if target.stat().st_size > rt.MAX_TEXT_BYTES:
        raise ValueError("Manuscript input is too large")
    return target, path


def _html_map(session, name, build):
    if not re.fullmatch("[a-f0-9]{64}", build):
        raise ValueError("Invalid build")
    file = webmap.private_map(webbuild.store(session.project.id) / build, name)
    data = json.loads(file.read_text(encoding="utf-8"))
    if data["document"] != name or data["build"] != build:
        raise Conflict("Wrong document version")
    entries = data["sources"]
    checksums = {entry["path"]: entry["sha256"] for entry in (*entries.values(), *data.get("indirect", []))}
    return entries, checksums


def _read_snapshot(session, names, cutoff, checksums):
    texts = {}
    for name in names:
        if not webmap.source_candidate(Path(name)):
            continue
        try:
            file, path = manuscript(session, name)
            stamp = file.stat()
            if cutoff and stamp.st_mtime_ns > cutoff:
                continue
            text = file.read_text(encoding="utf-8")
            if file.stat().st_mtime_ns != stamp.st_mtime_ns:
                continue
            if checksums and digest(text) != checksums[path]:
                continue
            texts[path] = text
        except (HTTPException, OSError, ValueError, KeyError):
            continue
    return texts


async def remember(session, name, version):
    """The next edit may land before this reader first presses H."""
    cache = session.highlight_snapshots
    if not version or (name, version) in cache:
        return
    try:
        if version.startswith('W/"'):
            paths = rt.document(session, name, pinned=True).paths
            stamp = _pdf_map_version(paths, paths.mapped_pdf(), version)
            if not stamp:
                return
            cutoff = stamp[0][3]
            names = session.deps.reachable([name])
            checksums = {}
        else:
            _, checksums = await asyncio.to_thread(_html_map, session, name, version)
            names, cutoff = checksums.keys(), None
        texts = await asyncio.to_thread(_read_snapshot, session, names, cutoff, checksums)
    except (HTTPException, OSError, ValueError):
        # A reader may see a kept PDF without its map. It must still be
        # possible to list marks, or to accept them from the toolbar.
        return
    cache[name, version] = texts
    while len(cache) > 6:
        cache.pop(next(iter(cache)))


def _pdf(session, name, version, snapshot):
    state = rt.document(session, name, pinned=True)
    paths = state.paths
    pdf = paths.mapped_pdf()
    before = _pdf_map_version(paths, pdf, version)
    if not before:
        raise ValueError("No SyncTeX map for this PDF")
    mapping = paths.kept_synctex if pdf == paths.kept_pdf else paths.synctex
    names = set()
    with gzip.open(mapping, "rt", encoding="utf-8", errors="replace") as stream:
        for row in stream:
            if not row.startswith("Input:") or row.count(":") < 2:
                continue
            file = (paths.workdir / row.rstrip().split(":", 2)[2]).resolve()
            if file == paths.shadow:
                file = paths.main
            if file.is_relative_to(paths.root) and not file.name.endswith(".xjtudemo.tex"):
                names.add(file.relative_to(paths.root).as_posix())
    texts = {path: text for path, text in snapshot.items() if path in names}
    texts.update(_read_snapshot(session, names - texts.keys(), before[0][3], {}))
    layout = pdf_layout(paths, pdf, mapping, texts)
    if paths.mapped_pdf() != pdf or _pdf_map_version(paths, pdf, version) != before:
        raise Conflict("PDF changed during selection")
    return layout


def _html(session, name, build, blocks, snapshot):
    entries, checksums = _html_map(session, name, build)
    texts = _read_snapshot(session, checksums.keys() - snapshot.keys(), None, checksums)
    sources = {path: source_index(text) for path, text in {**snapshot, **texts}.items()}
    tags = {tag: entry["path"] for tag, entry in entries.items() if entry["path"] in sources}
    return html_layout(sources, tags, blocks)


async def load_layout(session, doc, name, etag, build, blocks):
    if bool(etag) == bool(build) or (etag and blocks):
        raise ValueError("Expected one preview version")
    snapshot = session.highlight_snapshots.get((name, etag or build), {})
    key = HIT_VERSION + digest(json.dumps([doc, etag, build, blocks], ensure_ascii=False))
    cache = session.highlight_layouts
    builds = session.highlight_builds

    async def build_once():
        try:
            layout = await (asyncio.to_thread(_pdf, session, name, etag, snapshot) if etag else
                            asyncio.to_thread(_html, session, name, build, blocks, snapshot))
            if not layout.hits:
                raise Conflict("Cannot locate this preview. Rebuild the document and try again.")
            cache[key] = (doc, layout)
            while len(cache) > 6:
                cache.pop(next(iter(cache)))
            return layout
        finally:
            builds.pop(key, None)

    if key in cache:
        layout = cache[key][1]
    else:
        # Different readers of the same immutable preview share the work.
        # Closing one tab must not cancel the other reader's map.
        if key not in builds:
            builds[key] = asyncio.create_task(build_once())
        layout = await asyncio.shield(builds[key])
    return {"key": key, "boxes": [hit.box for hit in layout.hits]}


def view(session, doc, key):
    if key:
        cached = session.highlight_layouts.get(key)
        if not cached or cached[0] != doc:
            raise Conflict("Preview mapping expired")
        return cached[1]
    return None
