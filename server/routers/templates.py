"""Starter template catalogue and template loading routes."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Body, HTTPException

from nexttex import venues
from nexttex.atomic import read_text, write_atomically
from nexttex.project import kind_of_file
from server import runtime as rt
from server.project_writes import project_write_lock


def template_lead(name: str) -> str:
    template = venues.get(name)
    return template.lead if template else "main.tex"


def build_templates_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/templates")
    async def list_templates():
        """Every template in the chooser's order, each with missing TeX Live packages."""

        def listing() -> dict:
            return {
                "templates": [t.as_dict(venues.missing(t)) for t in venues.templates()],
                "guides": [g.as_dict() for g in venues.guides()],
            }

        return await asyncio.to_thread(listing)

    @router.post("/api/projects/{project_id}/template")
    async def load_template(
        project_id: str,
        name: str = Body(venues.DEFAULT_TEMPLATE, embed=True),
    ):
        """Fill a blank project with something to start writing in."""
        session = rt.session_for(project_id)
        template = None if (".." in name or "/" in name or "\\" in name) else venues.get(name)
        if template is None:
            raise HTTPException(404, "no such template")
        source = template.directory
        lead = template.lead

        document = session.visible_document
        main = document.paths.main if document else session.project.root / lead
        if main.exists():
            body = main.read_text(encoding="utf-8", errors="replace")
            body = body.split("\\begin{document}", 1)[-1]
            body = body.rsplit("\\end{document}", 1)[0]
            if body.strip():
                raise HTTPException(
                    400,
                    "this document already has something in it; "
                    "the template would overwrite it",
                )

        written: list[str] = []
        async with project_write_lock(project_id):
            session.collab.flush()
            for path in venues.files(name):
                relative = path.relative_to(source)
                target = main if relative.as_posix() == lead else session.project.root / relative
                if target.exists() and target.stat().st_size > 0 and target != main:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                raw_bytes = path.read_bytes()
                is_text = kind_of_file(path) == "text"
                text: str | None = None
                if is_text:
                    try:
                        text = raw_bytes.decode("utf-8")
                    except UnicodeDecodeError:
                        is_text = False
                if is_text and text is not None:
                    if target.exists():
                        session.record_version(
                            target,
                            target.read_text(encoding="utf-8", errors="replace"),
                            by="you",
                            why="before the template was loaded",
                        )
                    await asyncio.to_thread(write_atomically, target, text)
                    session.mark_written(target)
                    session.record_version(target, text, by="you", why=f"loaded the {name} template")
                    session.collab.ingest(session.project.relative(target), text)
                else:
                    await asyncio.to_thread(write_atomically, target, raw_bytes)
                    session.mark_written(target)
                written.append(session.project.relative(target))

            if template.engine and not session.project.config.engine:
                session.project.config.engine = template.engine
                session.project.config.save(session.project.root)

            if rt.template_scaffolds(name):
                (session.project.root / "figures").mkdir(exist_ok=True)
            if document is None:
                await session.register_preview(session.project.relative(main))
            session.note_edit(main, read_text(main), None)
        missing = await asyncio.to_thread(venues.missing, template)
        if not missing:
            session.schedule_compile()
        await session.events.publish({"type": "files_changed", "paths": written})
        return {
            "ok": True,
            "written": written,
            "document": session.project.relative(main),
            "missing": missing or [],
        }

    return router
