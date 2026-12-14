"""Browser review commands. Agents have a separate, write-scoped completion tool."""
import gzip
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from pydantic_core import to_json

from server import highlight_layouts, highlights, runtime as rt
from server.collab.comments import MAX_BODY
from server.deps import can_write_project, require_principal
from texbang.highlights import Conflict

router = APIRouter(prefix="/api/projects/{project_id}/highlights")


class Block(BaseModel):
    tag: str
    line: int
    endLine: int
    sourceColumn: int = 1
    row: int = 0
    column: int = 0
    kind: str
    language: Literal["", "contents", "contents_en"] = ""
    targetTag: str = ""
    targetLine: int = 0
    text: str


class Preview(BaseModel):
    document: str = Field(min_length=1)
    pdfEtag: str = ""
    htmlBuild: str = ""
    blocks: list[Block] = Field(default_factory=list)


class Placement(BaseModel):
    """Fractions of one PDF page or of a specific HTML reflow."""
    page: int = Field(ge=1)
    size: str = Field("", max_length=40)
    left: float = Field(ge=-2, le=3)
    top: float = Field(ge=-2, le=3)
    width: float = Field(gt=0, le=4)
    height: float = Field(gt=0, le=4)


class Selection(BaseModel):
    """One exact CodeMirror selection, in the same Unicode columns as MCP."""
    line: int = Field(ge=1, strict=True)
    column: int = Field(ge=1, strict=True)
    text: str = Field(min_length=1)


class Gesture(BaseModel):
    document: str = Field(min_length=1)
    op: Literal["create", "source", "resize", "comment", "clear", "delete", "return", "accept", "acceptAll", "undo",
                "reply", "resolve", "reopen", "purpose", "suggest", "relocate"]
    confirmed: bool = False
    purpose: Literal["revision", "discussion"] = "revision"
    suggestion: str = Field("", max_length=MAX_BODY)
    file: str = ""
    selections: list[Selection] = Field(default_factory=list, max_length=256)
    id: str = ""
    revision: int = 0
    layout: str = ""
    hits: list[int] = Field(default_factory=list)
    side: Literal["", "before", "after"] = ""
    fragment: int = 0
    fragments: list[int] = Field(default_factory=list)
    placement: Placement | None = None
    comment: str = Field("", max_length=MAX_BODY)
    visible: dict[str, int] = Field(default_factory=dict)
    undo: str = ""


@router.post("/layout")
async def layout(request: Request, project_id: str, body: Preview):
    session = rt.session_for(project_id)
    try:
        doc = highlights.document_id(session, body.document)
        data = await highlight_layouts.load_layout(
            session, doc, body.document, body.pdfEtag, body.htmlBuild,
            [block.model_dump() for block in body.blocks],
        )
        # Tens of thousands of plain numeric coordinates. Skip a recursive
        # Python encoding pass and compress repeated page/line positions.
        payload = to_json(data)
        headers = {"Vary": "Accept-Encoding"}
        encodings = request.headers.get("accept-encoding", "").lower().split(",")
        if len(payload) > 8192 and any(value.strip() == "gzip" for value in encodings):
            payload = gzip.compress(payload, compresslevel=1)
            headers["Content-Encoding"] = "gzip"
        return Response(payload, media_type="application/json", headers=headers)
    except Conflict as error:
        raise HTTPException(409, str(error))
    except (ValueError, OSError, EOFError) as error:
        raise HTTPException(400, "Preview locations unavailable. Rebuild the document.") from error


@router.get("")
async def listing(request: Request, project_id: str, document: str, layout: str = "", version: str = ""):
    try:
        if not document:
            raise ValueError("Missing document")
        session = rt.session_for(project_id)
        if version and not layout:
            highlights.document_id(session, document)
            await highlight_layouts.remember(session, document, version)
        return {"highlights": highlights.listing(session, document, layout, principal=require_principal(request)),
                "canEdit": can_write_project(require_principal(request), project_id)}
    except Conflict as error:
        raise HTTPException(409, str(error))
    except ValueError as error:
        raise HTTPException(400, str(error))


@router.post("")
async def mutate(request: Request, project_id: str, body: Gesture):
    session = rt.session_for(project_id)
    principal = require_principal(request)
    try:
        result = highlights.apply_user(session, principal, body)
    except PermissionError as error:
        raise HTTPException(403, str(error))
    except Conflict as error:
        raise HTTPException(409, str(error))
    except ValueError as error:
        raise HTTPException(400, str(error))
    await highlights.changed(session)
    return result
