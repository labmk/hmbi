"""The carried copy's routes (contract §16, hmbi/carried.py, hmbi/stage.py): the walk, the
staged files, and New document, which takes a staged file (refs labmk/hmkit#645).

New document answers once the document is recorded: reading it into proposals may take a model
minutes, or wait for one that is down, and a phone's outbox must not hold its reply that long. So
the reading is an `ingest_jobs` row (kind `stage`, `run_document_job`), as the watched folder's
files are, and its proposals reach the review queue like an upload's.
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi import carried, documents, stage
from hmbi.auth import get_current_user
from hmbi.database import db_dependency
from hmbi.models import Document, SourceType, User

router = APIRouter(prefix="/api/hm", tags=["sync"])
logger = logging.getLogger(__name__)
JOB = "stage"
STAGE = "/api/hm/stage/"


@router.get("/sync")
async def sync(since: Optional[str] = None, after: Optional[str] = None, limit: str = "200",
               user: User = Depends(get_current_user), session: AsyncSession = Depends(db_dependency)):
    status, body = await carried.walk(session, user, since, after, limit)
    return JSONResponse(body, status_code=status)


@router.put("/stage/{uid}")
async def stage_put(uid: str, request: Request, user: User = Depends(get_current_user),
                    session: AsyncSession = Depends(db_dependency)):
    from hmbi.upload import MAX_FILE_SIZE, read_capped
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        return JSONResponse({"error": "multipart/form-data expected"}, status_code=415)
    form = await request.form()
    part = form.get("file")
    if part is None or isinstance(part, str):
        return JSONResponse({"error": "file: required"}, status_code=400)
    data = await read_capped(part, MAX_FILE_SIZE)
    name = form.get("filename") if isinstance(form.get("filename"), str) else part.filename
    sha = form.get("sha256") if isinstance(form.get("sha256"), str) else None
    status, body = await stage.put(session, user.id, uid, data, sha,
                                   part.content_type or "application/octet-stream", name or "document")
    return JSONResponse(body, status_code=status)


@router.get("/stage/{uid}")
async def stage_get(uid: str, user: User = Depends(get_current_user),
                    session: AsyncSession = Depends(db_dependency)):
    status, body = await stage.get(session, user.id, uid)
    return JSONResponse(body, status_code=status)


@router.delete("/stage/{uid}")
async def stage_delete(uid: str, user: User = Depends(get_current_user),
                       session: AsyncSession = Depends(db_dependency)):
    status, body = await stage.delete(session, user.id, uid)
    return Response(status_code=204) if body is None else JSONResponse(body, status_code=status)


@router.post("/items/document", status_code=201)
async def new_document(request: Request, user: User = Depends(get_current_user),
                       session: AsyncSession = Depends(db_dependency)):
    """New document (§13 `file` input, §16): the staged file becomes a document in the same
    write that marks the stage attached; 201, the document, `Location` and `ETag`. The same bytes
    again are the existing document (documents.record), so a second stage of one file adds none."""
    from hmbi.api.routing import ACCEPTS, MAX_BYTES
    from hmbi.api.views import item
    from hmbi.jobs import enqueue
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or set(body) != {"file"}:
        return JSONResponse({"error": "only file"}, status_code=400)
    status, refusal, row, data = await stage.take(session, user.id, body["file"], ACCEPTS, MAX_BYTES)
    if refusal is not None:
        return JSONResponse(refusal, status_code=status)
    doc, _new = await documents.record(session, user, row.name, data, row.mime, "ui", row.name)
    row.attached = documents.uri(doc)
    await enqueue(session, JOB, f"stage:{user.id}:{row.id}", {"owner_id": user.id, "document_id": doc.id})
    await session.commit()
    stage.release(row)
    rev = await carried.rev(session, "document", doc.id)
    return JSONResponse(item("document", doc), status_code=201,
                        headers={"Location": documents.uri(doc), "ETag": f'"{rev}"'})


async def run_document_job(payload: dict) -> None:
    """Read a staged document into its owner's review queue. Raises to fail the attempt
    (hmbi.jobs retries it); a document or person gone since is nothing to do."""
    from hmbi.database import get_session
    from hmbi.ingest import ProviderRefused, Unreadable, ingest_document
    async with get_session() as session:
        user = await session.get(User, payload["owner_id"])
        doc = await session.get(Document, payload["document_id"])
        if user is None or doc is None or doc.owner_id != user.id:
            return
        path = documents.original(doc)
        if not path.is_file():
            return
        try:
            await ingest_document(session, user, doc.filename, path.read_bytes(), doc.content_type or "",
                                  SourceType.UI, doc.source_ref)
        except (Unreadable, ProviderRefused) as e:
            logger.warning("staged document %s not read: %s", doc.id, e)
