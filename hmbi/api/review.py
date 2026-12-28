"""Review queue: what a model extracted, waiting for a person (hmbi#8, phase 3).

blocks/llm.md: the model proposes, nothing is written until a person accepts.
Every ingest channel (upload, Telegram, watched folder) queues proposals; only
POST /api/proposals/{id}/accept writes an event or a task. The accepted row
keeps the provider and model in `extracted_by` and the model's raw output in
`raw_payload`, so a wrong one stays diagnosable after it was accepted.
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi import policy
from hmbi.auth import get_current_user
from hmbi.database import db_dependency
from hmbi.config import settings
from hmbi.llm import HOSTED, LOCAL, LLMUnavailable
from hmbi.models import Event, Task, Proposal, SourceType, User
from hmbi.recurrence import BadRule, check_rrule, until_utc
from hmbi.timeutil import to_utc, utcnow, valid_zone

router = APIRouter(prefix="/api", tags=["review"])


class MessageRevision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: str = Field(min_length=1, max_length=255)


class MessageText(MessageRevision):
    text: str = Field(max_length=15000)


@router.get("/source-messages")
async def source_messages(session: AsyncSession = Depends(db_dependency),
                          user: User = Depends(get_current_user)):
    from hmbi import source_ai, source_review
    provider = await source_ai.provider_view(session, user)
    return [{**item, "ai_provider": provider} for item in await source_review.list_messages(session, user.id)]


@router.put("/source-messages/{config_id}/{message_id}/text")
async def source_message_text(config_id: int, message_id: str, body: MessageText,
                              session: AsyncSession = Depends(db_dependency),
                              user: User = Depends(get_current_user)):
    from hmbi import source_review
    return await source_review.save_text(session, user.id, config_id, message_id, body.revision, body.text)


@router.post("/source-messages/{config_id}/{message_id}/dismiss")
async def dismiss_source_message(config_id: int, message_id: str, body: MessageRevision,
                                  session: AsyncSession = Depends(db_dependency),
                                  user: User = Depends(get_current_user)):
    from hmbi import source_review
    return await source_review.dismiss(session, user.id, config_id, message_id, body.revision)


@router.post("/source-messages/{config_id}/{message_id}/retry")
async def retry_source_message(config_id: int, message_id: str, body: MessageRevision,
                               session: AsyncSession = Depends(db_dependency),
                               user: User = Depends(get_current_user)):
    from hmbi import source_review
    return await source_review.retry(session, user.id, config_id, message_id, body.revision)


@router.post("/source-messages/{config_id}/{message_id}/generate")
async def generate_source_proposals(config_id: int, message_id: str, body: MessageRevision,
                                     session: AsyncSession = Depends(db_dependency),
                                     user: User = Depends(get_current_user)):
    from hmbi import source_review
    return await source_review.generate(session, user, config_id, message_id, body.revision)


class AcceptRequest(BaseModel):
    """The fields as the person left them in the review form. Any field sent
    replaces the proposal's; a changed field marks the result human-edited.
    Times are local wall clocks ("2026-10-01T18:00") in `timezone`, the way
    every other form in the app sends them (hmbi/api/items.py)."""
    title: Optional[str] = None
    description: Optional[str] = None
    location: Optional[str] = None
    dtstart: Optional[str] = None
    dtend: Optional[str] = None
    due_date: Optional[str] = None
    timezone: Optional[str] = None
    all_day: Optional[bool] = None
    # The schedule card's "from"/"until": the rule as the person left it,
    # an UNTIL in the event's wall clock (stored as UTC, hmbi/recurrence.py).
    rrule: Optional[str] = None


def _dt(value, tz: str) -> Optional[datetime]:
    """A wall clock in `tz` as a UTC instant; a value with an offset keeps it.
    Up to 1.0.0 a naive value was taken as UTC, so an 18:00 from the form
    was stored as 18:00 UTC and shown at 20:00 in Berlin."""
    if value in (None, ""):
        return None
    try:
        return to_utc(datetime.fromisoformat(str(value).replace("Z", "+00:00")), tz)
    except ValueError:
        raise HTTPException(422, f"not a date: {value}")


def _instant(value) -> Optional[datetime]:
    return datetime.fromisoformat(value) if value else None


def _view(p: Proposal) -> dict:
    return {
        "source_operation_id": p.source_operation_id,
        "source_change": p.raw_payload if p.source_operation_id else None,
        "evidence": (p.raw_payload or {}).get("evidence", []) if p.source_operation_id else [],
        "id": p.id,
        "kind": p.kind,
        "status": p.status,
        "item": p.item,
        "provider": p.provider,
        "hosted": p.provider in HOSTED,
        "model": p.model,
        "source_type": p.source_type.value if p.source_type else None,
        "source_ref": p.source_ref,
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "event_id": p.event_id,
        "task_id": p.task_id,
    }


async def _own(session: AsyncSession, user: User, proposal_id: int) -> Proposal:
    p = await session.get(Proposal, proposal_id)
    if p is None or p.owner_id != user.id:
        raise HTTPException(404, "Proposal not found")
    if p.status != "pending":
        raise HTTPException(409, f"Proposal already {p.status}")
    return p


@router.get("/proposals")
async def list_proposals(
    status: str = "pending",
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    if status not in ("pending", "accepted", "rejected"):
        raise HTTPException(422, "status must be pending, accepted or rejected")
    rows = await session.execute(
        select(Proposal)
        .where(Proposal.owner_id == user.id, Proposal.status == status)
        .order_by(Proposal.created_at.desc())
        .limit(200)
    )
    return [_view(p) for p in rows.scalars()]


@router.get("/proposals/count")
async def count_proposals(
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    n = await session.scalar(
        select(func.count()).select_from(Proposal)
        .where(Proposal.owner_id == user.id, Proposal.status == "pending")
    )
    from hmbi import source_review
    messages = await source_review.count_messages(session, user.id)
    return {"pending": n or 0, "messages": messages, "total": (n or 0) + messages}


@router.get("/source-operations")
async def source_history(session: AsyncSession = Depends(db_dependency),
                         user: User = Depends(get_current_user)):
    from hmbi.models import SourceConfig, SourceOperation
    rows = (await session.execute(select(SourceOperation).join(
        SourceConfig, SourceConfig.id == SourceOperation.config_id).where(
        SourceConfig.owner_id == user.id, SourceOperation.applied_at.is_not(None))
        .order_by(SourceOperation.id.desc()).limit(200))).scalars().all()
    return [{"id": op.id, "action": op.action, "event_id": op.event_id,
             "evidence": op.evidence, "before": op.before, "after": op.after,
             "applied_at": op.applied_at.isoformat(),
             "undone_at": op.undone_at.isoformat() if op.undone_at else None} for op in rows]


@router.post("/source-operations/{operation_id}/undo")
async def undo_source_operation(operation_id: int, session: AsyncSession = Depends(db_dependency),
                                user: User = Depends(get_current_user)):
    from hmbi import source_ai
    return await source_ai.undo(session, user.id, operation_id)


@router.post("/proposals/{proposal_id}/accept")
async def accept_proposal(
    proposal_id: int,
    body: AcceptRequest | None = None,
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    """Accept, in one transaction that starts with a conditional UPDATE.

    The claim (`status = 'pending'` → `'accepted'`) is the first write, so a
    second tap waits for the first transaction's lock, then matches no row
    and gets a 409. Up to 1.0.0 both requests read "pending", both created
    an event, and a double tap on a phone put the dentist in twice.
    """
    from hmbi.ical import find_existing
    p = await session.get(Proposal, proposal_id)
    if p is None or p.owner_id != user.id:
        raise HTTPException(404, "Proposal not found")
    if p.source_operation_id is not None:
        from hmbi import source_ai
        if body and body.model_dump(exclude_unset=True):
            raise HTTPException(422, "Edit source events in the calendar")
        return _view(await source_ai.accept(session, user.id, proposal_id))
    item = dict(p.item or {})
    edits = body.model_dump(exclude_unset=True) if body else {}
    edited = any(item.get(k) != v for k, v in edits.items())
    item.update(edits)
    title = (item.get("title") or "").strip()
    if not title:
        raise HTTPException(422, "title is required")
    tz = item.get("timezone") or settings.tz
    if not valid_zone(tz):
        raise HTTPException(422, "unknown time zone")
    if "rrule" in edits:
        try:
            item["rrule"] = until_utc(check_rrule(item.get("rrule")), tz)
        except BadRule as e:
            raise HTTPException(422, str(e))
    now = utcnow()

    claimed = await session.execute(
        update(Proposal)
        .where(Proposal.id == p.id, Proposal.owner_id == user.id, Proposal.status == "pending")
        .values(status="accepted", decided_at=now, item=item))
    if claimed.rowcount != 1:
        await session.rollback()
        raise HTTPException(409, "Proposal already decided")

    fields = dict(
        title=title[:500],
        description=item.get("description"),
        extracted_by=f"{p.provider}:{p.model}" if p.model else p.provider,
        extracted_at=p.created_at,
        confidence=item.get("confidence"),
        raw_payload=p.raw_payload,
        human_edited=edited,
        human_edited_at=now if edited else None,
        uid=item.get("uid"),
    )
    if p.kind == "event":
        dtstart = _dt(item.get("dtstart"), tz)
        if dtstart is None:
            await session.rollback()
            raise HTTPException(422, "an event needs a start")
        dtend = _dt(item.get("dtend"), tz)
        if dtend is not None and dtend < dtstart:
            await session.rollback()
            raise HTTPException(422, "an event cannot end before it starts")
        fields.update(location=item.get("location"), dtstart=dtstart, dtend=dtend, timezone=tz,
                      rrule=item.get("rrule"), exdates=item.get("exdates"),
                      rdates=item.get("rdates"), all_day=bool(item.get("all_day")),
                      lesson=bool(item.get("lesson")), closing=bool(item.get("closing")),
                      recurrence_id=_instant(item.get("recurrence_id")))
        model = Event
    else:
        fields.update(due_date=_dt(item.get("due_date"), tz), rrule=item.get("rrule"))
        model = Task
    # The same UID accepted again (a re-sent invitation) updates that row,
    # unless a person has edited it since.
    row = await find_existing(session, user.id, p.kind, item.get("uid"),
                              fields.get("recurrence_id"), p.source_type, p.source_ref)
    if row is None:
        row = model(owner_id=user.id, source_type=p.source_type, source_ref=p.source_ref,
                    concerns=p.concerns, **fields)
        session.add(row)
    elif not row.human_edited:
        for k, v in fields.items():
            setattr(row, k, v)
    await session.flush()
    await session.execute(update(Proposal).where(Proposal.id == p.id).values(
        **({"event_id": row.id} if p.kind == "event" else {"task_id": row.id})))
    await session.commit()
    await session.refresh(p)
    return _view(p)


@router.post("/proposals/{proposal_id}/reject")
async def reject_proposal(
    proposal_id: int,
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    p = await _own(session, user, proposal_id)
    res = await session.execute(
        update(Proposal)
        .where(Proposal.id == p.id, Proposal.status == "pending")
        .values(status="rejected", decided_at=utcnow()))
    if res.rowcount != 1:
        raise HTTPException(409, "Proposal already decided")
    await session.commit()
    await session.refresh(p)
    return _view(p)


@router.get("/ingest/providers")
async def ingest_providers(
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    """What the upload form may offer, and which one it preselects.

    Built from configuration only (no model is asked), so opening the form
    costs nothing and sends nothing anywhere. Which hosted model has a key is
    HMC's to know; until HMC names the household's backend only local is offered.
    """
    from hmbi import purposes
    from hmbi.ingest import resolve_provider
    allowed = bool(policy.get("hosted_llm_allowed"))
    held = purposes.held()
    if held is not None:
        # HMC's Models chose for the household (hmbi/purposes.py): that backend
        # or nothing. `off` says why there is nothing to pick.
        b = held["backend"]
        runs = b != "none" and (b not in HOSTED or allowed)
        options = [{"name": b, "hosted": b in HOSTED}] if runs else []
        return {"hosted_allowed": allowed, "options": options, "default": b if runs else "",
                "held": {"backend": b, "model": held["model"]}, "off": b == "none"}
    options = [{"name": LOCAL, "hosted": False}]
    default = await resolve_provider(session, user, None)
    if default not in {o["name"] for o in options}:
        default = LOCAL
    return {"hosted_allowed": allowed, "options": options, "default": default}


async def _upload(file: UploadFile, provider: Optional[str], user: User):
    from hmbi.ingest import ProviderRefused, Unreadable
    from hmbi.upload import read_capped, validate_upload, process_upload

    content = await read_capped(file)
    valid, msg = validate_upload(file, content)
    if not valid:
        raise HTTPException(400, msg)
    try:
        results = await process_upload(
            file.filename or "upload", content, file.content_type or "", user.id,
            SourceType.UI, provider=provider or None,
        )
    except ProviderRefused as e:
        raise HTTPException(403, str(e))
    except Unreadable as e:
        raise HTTPException(415, str(e))
    except LLMUnavailable as e:
        # Said as what it is (hmkit blocks/llm.md, "No result is no result"):
        # a 200 with nothing queued and the model's state. Up to 1.0.0 a model
        # that was down answered "0 found", and the person was told the letter
        # held no dates.
        return {"results": [], "count": 0, "queued_for_review": False, "model": e.state}
    return {"results": results, "count": len(results), "queued_for_review": True}


@router.post("/upload/document")
async def upload_document(
    file: UploadFile = File(...),
    provider: Optional[str] = Form(None),
    user: User = Depends(get_current_user),
):
    """Upload a document (PDF, ICS, text). Extracted items go to the review queue."""
    return await _upload(file, provider, user)


@router.post("/upload/photo")
async def upload_photo(
    file: UploadFile = File(...),
    provider: Optional[str] = Form(None),
    user: User = Depends(get_current_user),
):
    """Upload and OCR a photo. Extracted items go to the review queue."""
    return await _upload(file, provider, user)
