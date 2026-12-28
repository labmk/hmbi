"""Contract 1.8 routing routes (hmkit contract/spec.md §11, HMC#10 Part E).

HMC is the only caller. `ingest`, `resolve` and `search` are called as the
person, with the `hm-access` token HMC mints for them, so the person's own
rules apply exactly as in HMbi's UI. `events` is the governor's (`sub: "hmc"`)
and refuses a person.

- ingest: a PDF, a picture, a calendar file or text, with the hint
  `schedule`. The document is recorded and answered at once; the model reads
  it after the answer (a local model takes longer than HMC waits), and what it
  finds goes to the review queue like any upload. Nothing is accepted
  without a person: blocks/llm.md.
- resolve: documents, events and tasks; DELETE removes a document or a
  filed news topic (HMC's undo). Other calendar entries are not routed, so they are never removed here.
- search: the person's documents, events and tasks by text.
- events: the feed in hmbi/documents.py, by cursor.
- badge (contract 1.51, hmkit#398): the review queue as the person, so HMC puts
  it on HMbi's Home tile and the phone's app icon. An item is a pending
  proposal (`p:<id>`) or a source message waiting for review (`m:` and a hash
  of its source and message id, which are free text). Accepting or rejecting a
  proposal, and reviewing a message, are what clear it; reading the badge marks
  nothing, so the count is the same as the Review tab's.
- scan (contract 1.64, hmobile#278): the phone's Home Screen scan sends the
  pages as one PDF to ingest, read like an upload, events proposed.
- news (contract 2.6): an hm-news/1 file is not read at all; hmbi/news.py files it as an event
  in the calendar, no model and no review.
"""

import hashlib
import logging
import re
import time
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from hmbi import auth as core_auth
from hmbi import documents, news, sso
from hmbi.auth import get_current_user
from hmbi.database import db_dependency, get_session
from hmbi.models import (Document, Event, FeedEvent, Proposal, SourceConfig, SourceMessage, SourceType,
                         Task, User)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/hm", tags=["routing"])

PATHS = ("/api/hm/ingest", "/api/hm/resolve", "/api/hm/search", "/api/hm/events", "/api/hm/badge")
# `occurrence` since 1.17.0: one date of an event, the calendar's kind
# (api/views.py); its id is `<event id>.<unix start>`.
ENTITIES = ["document", "event", "occurrence", "task"]
HINTS = ["schedule"]
# The news carrier (contract 2.6) is named exactly: it is a file format, not a family.
ACCEPTS = ["application/pdf", "image/*", "text/calendar", "text/plain", news.TYPE]
MAX_BYTES = 20 * 1024 * 1024  # the upload and Telegram cap (hmbi/upload.py)
def _uri_re() -> re.Pattern:
    return re.compile(rf"^hm://{re.escape(documents.app())}/(document|event|occurrence|task)/([A-Za-z0-9._-]{{1,64}})$")


def declaration() -> dict:
    """The routing keys of hm-app.json, relative to the base path."""
    return {
        "ingest": {"url": "api/hm/ingest", "accepts": ACCEPTS, "hints": HINTS,
                   "max_bytes": MAX_BYTES, "resumable": False,
                   # 1.64: the phone's Home Screen scan offers only apps that declare
                   # one. No hint: a letter with dates is not a schedule, and the
                   # model proposes events from either.
                   "scan": {"label": "Scan to HMBI"}},
        "resolve": "api/hm/resolve",
        "search": "api/hm/search",
        "events": "api/hm/events",
        "badge": "api/hm/badge",
        "entities": ENTITIES,
    }


def _from(kind: str, id_: int, label: str) -> dict:
    return {"app": documents.app(), "uri": documents.hm_uri(kind, id_), "label": (label or kind)[:200]}


# ---------------------------------------------------------------- ingest

_MAGIC = ((b"%PDF-", "application/pdf"), (b"\x89PNG\r\n\x1a\n", "image/png"),
          (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"), (b"BEGIN:VCALENDAR", "text/calendar"))


def sniff(content: bytes, filename: str) -> str:
    """The type of bytes sent as application/octet-stream (§11: the app
    decides by the bytes)."""
    head = content[:32]
    for magic, ctype in _MAGIC:
        if head.startswith(magic):
            return ctype
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"msf1"):
        return "image/heic"
    try:
        content[:4096].decode("utf-8")
        return "text/plain"
    except UnicodeDecodeError:
        return "application/octet-stream"


def accepted(ctype: str) -> bool:
    ctype = ctype.split(";", 1)[0].strip().lower()
    return any(a == ctype or (a.endswith("/*") and ctype.startswith(a[:-1])) for a in ACCEPTS)


async def _extract(user_id: int, doc_id: int, filename: str, content: bytes, ctype: str) -> None:
    """After the answer: read the file into the review queue. A model that is
    down is logged; the document stays, and the person can upload again."""
    from hmbi.ingest import ingest_document
    try:
        async with get_session() as session:
            user = await session.get(User, user_id)
            doc = await session.get(Document, doc_id)
            if user is None or doc is None:
                return
            await ingest_document(session, user, filename, content, ctype, SourceType.UI,
                                  doc.source_ref, via="ingest")
    except Exception as e:
        logger.warning("ingest: document %d not read: %s", doc_id, type(e).__name__)


@router.post("/ingest")
async def ingest(request: Request, background: BackgroundTasks,
                 user: User = Depends(get_current_user),
                 session: AsyncSession = Depends(db_dependency)):
    from hmbi.upload import read_capped
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise HTTPException(415, "multipart/form-data expected")
    form = await request.form()
    file = form.get("file")
    if not isinstance(file, UploadFile):
        raise HTTPException(400, "file is required")
    hint = form.get("hint") or None
    if hint is not None and hint not in HINTS:
        raise HTTPException(400, f"hint must be one of {', '.join(HINTS)}")
    content = await read_capped(file, MAX_BYTES)
    want = (form.get("sha256") or "").strip()
    if want and want != documents.sha256(content):
        raise HTTPException(400, "sha256 does not match the bytes")
    filename = (form.get("filename") or file.filename or "document").strip() or "document"
    ctype = (file.content_type or "").split(";", 1)[0].strip().lower()
    if ctype in ("", "application/octet-stream"):
        ctype = sniff(content, filename)
    if not accepted(ctype):
        raise HTTPException(415, f"not accepted here: {ctype}")
    if ctype == news.TYPE:
        # Filed as the person's event; the bytes are not kept (only the carrier's fields are).
        event, written = await news.file_topic(session, user, news.parse(content))
        await session.commit()
        return JSONResponse({"from": _from("event", event.id, event.title), "duplicate": not written},
                            status_code=201 if written else 200)
    ref = filename[:255]
    doc, new = await documents.record(session, user, filename, content, ctype, "ingest",
                                      ref, hint)
    await session.commit()
    body = {"from": _from("document", doc.id, doc.filename), "duplicate": not new}
    if not new:
        return JSONResponse(body, status_code=200)
    background.add_task(_extract, user.id, doc.id, filename, content, ctype)
    return JSONResponse(body, status_code=201)


# ---------------------------------------------------------------- resolve

def _parse(uri: Optional[str]) -> tuple[str, int | str | None]:
    m = _uri_re().match(uri or "")
    if not m:
        raise HTTPException(400, f"not an hm://{documents.app()}/ uri")
    if m.group(1) == "occurrence":
        return "occurrence", m.group(2)
    return m.group(1), int(m.group(2)) if m.group(2).isdigit() else None


async def _item(session: AsyncSession, user: User, kind: str, id_: int | str | None):
    if id_ is None:
        return None
    if kind == "occurrence":
        from hmbi.api import calendar  # the occurrence's home
        found = await calendar.occurrence_find(session, user, id_)
        return found[1] if found else None  # labelled and opened as its event
    model = {"document": Document, "event": Event, "task": Task}[kind]
    row = await session.get(model, id_)
    # Unknown, gone and someone else's are one answer (§11).
    return row if row is not None and row.owner_id == user.id else None


def _label(kind: str, row) -> str:
    if kind == "document":
        return row.filename
    if kind in ("event", "occurrence"):
        return f"{row.title} · {row.dtstart:%Y-%m-%d}" if row.dtstart else row.title
    return row.title


def _url(kind: str, row) -> str:
    # The review queue is where a document's proposals are; it has no page of its own.
    return {"document": "review", "event": f"events/{row.id}/edit", "occurrence": f"events/{row.id}/edit",
            "task": f"tasks/{row.id}/edit"}[kind]


@router.get("/resolve")
async def resolve(uri: Optional[str] = None, user: User = Depends(get_current_user),
                  session: AsyncSession = Depends(db_dependency)):
    kind, id_ = _parse(uri)
    row = await _item(session, user, kind, id_)
    if row is None:
        raise HTTPException(404, "not found")
    return {"uri": uri, "label": _label(kind, row)[:200], "url": _url(kind, row), "kind": kind}


@router.delete("/resolve")
async def unresolve(uri: Optional[str] = None, user: User = Depends(get_current_user),
                    session: AsyncSession = Depends(db_dependency)):
    kind, id_ = _parse(uri)
    row = await _item(session, user, kind, id_)
    if row is None:
        raise HTTPException(404, "not found")
    if kind == "event" and row.source_type == SourceType.UI and row.source_ref == news.SOURCE_REF:
        await session.delete(row)  # the undo of a filed news topic, the one event ingest makes
    elif kind != "document":
        raise HTTPException(403, "only a document or a filed news topic is removed through routing")
    else:
        await documents.remove(session, user, row, "ingest")
    await session.commit()
    return Response(status_code=204)


# ---------------------------------------------------------------- search

@router.get("/badge")
async def badge(user: User = Depends(get_current_user), session: AsyncSession = Depends(db_dependency)):
    """The person's review queue as ids (spec §11 badge): what /api/proposals/count totals."""
    proposals = (await session.execute(
        select(Proposal.id).where(Proposal.owner_id == user.id, Proposal.status == "pending")
        .order_by(Proposal.id))).scalars().all()
    messages = (await session.execute(
        select(SourceMessage.config_id, SourceMessage.message_id).join(
            SourceConfig, SourceConfig.id == SourceMessage.config_id)
        .where(SourceConfig.owner_id == user.id, SourceMessage.status == "review")
        .order_by(SourceMessage.config_id, SourceMessage.message_id))).all()
    items = [f"p:{i}" for i in proposals]
    items += ["m:" + hashlib.sha256(f"{c}/{m}".encode()).hexdigest()[:32] for c, m in messages]
    return {"items": items}   # over 5000 HMC reads as failed, which is truer than a cut list


@router.get("/search")
async def search(q: str = "", limit: int = 20, user: User = Depends(get_current_user),
                 session: AsyncSession = Depends(db_dependency)):
    q = q.strip()
    if not q:
        raise HTTPException(400, "q is required")
    limit = max(1, min(limit, 50))
    like = f"%{q.lower()}%"
    rows = []
    for kind, model, cols, order in (
            ("event", Event, (Event.title, Event.location, Event.description), Event.dtstart.desc()),
            ("task", Task, (Task.title, Task.description), Task.created_at.desc()),
            ("document", Document, (Document.filename,), Document.created_at.desc())):
        found = (await session.execute(
            select(model).where(model.owner_id == user.id,
                                or_(*[func.lower(c).like(like) for c in cols]))
            .order_by(order).limit(limit))).scalars().all()
        for r in found:
            row = {"from": _from(kind, r.id, _label(kind, r))}
            if kind == "event" and r.location:
                row["snippet"] = r.location[:200]
            # A title match ranks before a match in the notes.
            row["_title"] = q.lower() in (r.filename if kind == "document" else r.title).lower()
            rows.append(row)
    rows.sort(key=lambda r: not r["_title"])
    for r in rows:
        del r["_title"]
    return {"rows": rows[:limit], "partial": False}


# ---------------------------------------------------------------- events

@router.get("/events")
async def events(request: Request, after: Optional[str] = None, limit: int = 200,
                 session: AsyncSession = Depends(db_dependency)):
    core_auth.governor(request)
    limit = max(1, min(limit, 1000))
    seq = (await session.execute(text(
        "SELECT seq FROM sqlite_sequence WHERE name = 'feed_events'"))).scalar() or 0
    start = 0
    if after is not None:
        if not after.isdigit() or int(after) > seq:
            raise HTTPException(400, "not a cursor this app issued")
        start = int(after)
        oldest = (await session.execute(select(func.min(FeedEvent.id)))).scalar()
        if oldest is not None and start < oldest - 1:
            raise HTTPException(410, "older than the events kept; read again without after")
    found = (await session.execute(select(FeedEvent).where(FeedEvent.id > start)
                                   .order_by(FeedEvent.id).limit(limit))).scalars().all()
    out = [{"id": str(e.id), "at": e.at, "type": e.type, "sha256": e.sha256,
            "from": {"app": documents.app(), "uri": e.uri, "label": e.label},
            "person": e.person, "via": e.via} for e in found]
    # Nothing new: the cursor is unchanged, or with no `after` the last id ever
    # issued, so an empty feed whose rows were pruned never hands out a cursor
    # that is already older than what is kept.
    cursor = str(found[-1].id) if found else (after if after is not None else str(seq))
    return {"events": out, "cursor": cursor}
