"""Reminders, reminder rules and the due list (engine: hmbi/reminder.py).

Offsets and channels are validated here, at the door: 0.5.x stored any string
and the engine discovered it could not parse one on every tick.
"""

from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi.auth import get_current_user
from hmbi.database import db_dependency
from hmbi.models import Event, Reminder, ReminderRule, ReminderSend, Task, User
from hmbi.reminder import BadOffset, check_channel, compute_due, describe_offset, parse_offset
from hmbi.timeutil import utcnow

router = APIRouter(prefix="/api", tags=["reminders"])

RULE_TYPES = ("event", "task", "both")


def _offset(v: str) -> str:
    try:
        parse_offset(v)
    except BadOffset as e:
        raise ValueError(str(e))
    return v.strip().upper()


def _criteria(v: dict) -> dict:
    out = {"type": v.get("type") or "both"}
    if out["type"] not in RULE_TYPES:
        raise ValueError("type must be event, task or both")
    needle = (v.get("title_contains") or "").strip()
    if len(needle) > 100:
        raise ValueError("title_contains is too long")
    if needle:
        out["title_contains"] = needle
    if v.get("source_type"):
        out["source_type"] = str(v["source_type"])[:20]
    return out


class ReminderCreateRequest(BaseModel):
    event_id: Optional[int] = None
    task_id: Optional[int] = None
    offset: str
    channel: str
    message_template: Optional[str] = None

    @field_validator("offset")
    @classmethod
    def _o(cls, v):
        return _offset(v)

    @field_validator("channel")
    @classmethod
    def _c(cls, v):
        return check_channel(v)

    @model_validator(mode="after")
    def check_event_or_task(self):
        if (self.event_id is None) == (self.task_id is None):
            raise ValueError("exactly one of event_id and task_id")
        if self.message_template and len(self.message_template) > 500:
            raise ValueError("message is too long")
        return self


class ReminderRuleCreateRequest(BaseModel):
    # An old client may still send evaluation_rrule; it is ignored (1.0.0).
    model_config = ConfigDict(extra="ignore")

    name: str
    match_criteria: dict = {}
    offset: str
    channel: str
    message_template: Optional[str] = None

    @field_validator("offset")
    @classmethod
    def _o(cls, v):
        return _offset(v)

    @field_validator("channel")
    @classmethod
    def _c(cls, v):
        return check_channel(v)

    @field_validator("match_criteria")
    @classmethod
    def _m(cls, v):
        return _criteria(v)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v or len(v) > 100:
            raise ValueError("name is required, at most 100 characters")
        return v


class ReminderRuleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: Optional[str] = None
    match_criteria: Optional[dict] = None
    offset: Optional[str] = None
    channel: Optional[str] = None
    message_template: Optional[str] = None
    enabled: Optional[bool] = None

    @field_validator("offset")
    @classmethod
    def _o(cls, v):
        return None if v is None else _offset(v)

    @field_validator("channel")
    @classmethod
    def _c(cls, v):
        return None if v is None else check_channel(v)

    @field_validator("match_criteria")
    @classmethod
    def _m(cls, v):
        return None if v is None else _criteria(v)


def _offset_text(v: str | None) -> str | None:
    try:
        return describe_offset(parse_offset(v)) if v else None
    except BadOffset:
        return None  # a row stored before 1.0.0 validated offsets


def _send_view(s: ReminderSend, fired: bool) -> dict:
    return {
        "id": s.id if fired else None,
        "title": s.title,
        "message": s.message,
        "channel": s.channel,
        "occurrence_at": s.occurrence_at.isoformat(),
        "fire_at": s.fire_at.isoformat(),
        "status": s.status if fired else "upcoming",
        "last_error": s.last_error if fired else None,
        "event_id": s.event_id,
        "task_id": s.task_id,
        "rule_id": s.rule_id,
        "reminder_id": s.reminder_id,
    }


@router.get("/reminders/due")
async def get_due_reminders(
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    """What the app shows in red: reminders that fired in the last 24 hours and
    were not dismissed, then those coming in the next 24 hours."""
    now = utcnow()
    fired = (await session.execute(
        select(ReminderSend).where(
            ReminderSend.owner_id == user.id,
            ReminderSend.fire_at > now - timedelta(hours=24),
            ReminderSend.dismissed_at.is_(None),
        ).order_by(ReminderSend.fire_at.desc())
    )).scalars().all()
    seen = {s.dedupe_key for s in fired}
    upcoming = [d for d in await compute_due(session, now, now + timedelta(hours=24), user.id)
                if d.key not in seen]
    upcoming.sort(key=lambda d: d.fire_at)
    return {
        "fired": [_send_view(s, True) for s in fired],
        "upcoming": [_send_view(ReminderSend(
            dedupe_key=d.key, title=d.title, message=d.message, channel=d.channel,
            occurrence_at=d.occurrence_at, fire_at=d.fire_at, event_id=d.event_id,
            task_id=d.task_id, rule_id=d.rule_id, reminder_id=d.reminder_id), False)
            for d in upcoming[:50]],
    }


@router.post("/reminders/sends/{send_id}/dismiss")
async def dismiss_send(
    send_id: int,
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    s = await session.get(ReminderSend, send_id)
    if s is None or s.owner_id != user.id:
        raise HTTPException(404, "Not found")
    s.dismissed_at = utcnow()
    await session.commit()
    return {"ok": True}


async def _own_item(session: AsyncSession, user: User, event_id, task_id) -> None:
    if event_id is not None:
        ev = await session.get(Event, event_id)
        if not ev or ev.owner_id != user.id:
            raise HTTPException(404, "Event not found")
    if task_id is not None:
        t = await session.get(Task, task_id)
        if not t or t.owner_id != user.id:
            raise HTTPException(404, "Task not found")


def _reminder_view(r: Reminder) -> dict:
    return {
        "id": r.id,
        "event_id": r.event_id,
        "task_id": r.task_id,
        "offset": r.offset,
        "offset_text": _offset_text(r.offset),
        "channel": r.channel,
        "message_template": r.message_template,
        "enabled": r.enabled,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


@router.post("/reminders", status_code=201)
async def create_reminder(
    request: ReminderCreateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(db_dependency),
):
    await _own_item(session, user, request.event_id, request.task_id)
    rem = Reminder(
        owner_id=user.id, event_id=request.event_id, task_id=request.task_id,
        offset=request.offset, channel=request.channel,
        message_template=request.message_template or None,
    )
    session.add(rem)
    await session.commit()
    await session.refresh(rem)
    return _reminder_view(rem)


@router.get("/reminders")
async def list_reminders(
    event_id: Optional[int] = None,
    task_id: Optional[int] = None,
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    q = select(Reminder).where(Reminder.owner_id == user.id)
    if event_id is not None:
        q = q.where(Reminder.event_id == event_id)
    if task_id is not None:
        q = q.where(Reminder.task_id == task_id)
    return [_reminder_view(r) for r in (await session.execute(q.order_by(Reminder.id))).scalars()]


@router.delete("/reminders/{reminder_id}")
async def delete_reminder(
    reminder_id: int,
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    rem = await session.get(Reminder, reminder_id)
    if not rem or rem.owner_id != user.id:
        raise HTTPException(404, "Reminder not found")
    await session.delete(rem)
    await session.commit()
    return {"ok": True}


def _rule_view(r: ReminderRule) -> dict:
    return {
        "id": r.id,
        "name": r.name,
        "match_criteria": r.match_criteria,
        "offset": r.offset,
        "offset_text": _offset_text(r.offset),
        "channel": r.channel,
        "message_template": r.message_template,
        "enabled": r.enabled,
        "trigger_count": r.trigger_count,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


@router.post("/reminder-rules", status_code=201)
async def create_reminder_rule(
    request: ReminderRuleCreateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(db_dependency),
):
    rule = ReminderRule(
        owner_id=user.id, name=request.name, match_criteria=request.match_criteria,
        offset=request.offset, channel=request.channel,
        message_template=request.message_template or None,
    )
    session.add(rule)
    await session.commit()
    await session.refresh(rule)
    return _rule_view(rule)


@router.get("/reminder-rules")
async def list_reminder_rules(
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    rows = await session.execute(
        select(ReminderRule).where(ReminderRule.owner_id == user.id).order_by(ReminderRule.id))
    return [_rule_view(r) for r in rows.scalars()]


@router.patch("/reminder-rules/{rule_id}")
async def update_reminder_rule(
    rule_id: int,
    request: ReminderRuleUpdateRequest,
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    rule = await session.get(ReminderRule, rule_id)
    if not rule or rule.owner_id != user.id:
        raise HTTPException(404, "Rule not found")
    for field, value in request.model_dump(exclude_unset=True).items():
        if value is None and field != "message_template":
            continue
        setattr(rule, field, value)
    await session.commit()
    await session.refresh(rule)
    return _rule_view(rule)


@router.delete("/reminder-rules/{rule_id}")
async def delete_reminder_rule(
    rule_id: int,
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    rule = await session.get(ReminderRule, rule_id)
    if not rule or rule.owner_id != user.id:
        raise HTTPException(404, "Rule not found")
    await session.delete(rule)
    await session.commit()
    return {"ok": True}
