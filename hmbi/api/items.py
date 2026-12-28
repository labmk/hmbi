"""Events and tasks: create, edit, delete, toggle, list, and the occurrences
of a date range.

Times: the form sends a local wall clock ("2026-10-01T18:00") and the IANA
zone it means. The server makes the instant (`to_utc`) and stores both, so
the calendar can show the wall clock and the reminder engine can do
arithmetic on the instant (hmkit blocks/data.md, "a wall clock is not an
instant"). A value that already carries an offset keeps it. Up to 0.5.1 a
naive value was stored as if it were UTC and shown back an hour or two off.
"""

import re
from datetime import datetime, time, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi import lessons
from hmbi.auth import get_current_user
from hmbi.config import settings
from hmbi.database import db_dependency
from hmbi.models import Event, SourceType, Task, User, mark_edited
from hmbi.recurrence import BadRule, check_rrule, next_after
from hmbi.timeutil import as_utc, to_local, to_utc, utcnow, valid_zone

router = APIRouter(prefix="/api", tags=["items"])


def _parse(value: str | None, tz: str) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, f"not a date: {value}")
    return to_utc(dt, tz)


def _parse_list(values: list[str] | None, tz: str, start: datetime | None = None) -> list[str] | None:
    """Exception dates as ISO UTC strings: the column is JSON, and a datetime
    object in it made every create with exdates a 500 (review 2026-09-23). They are matched as
    exact starts, so a day alone is that day at the time of `start`: as midnight it skipped nothing."""
    if not values:
        return None
    at = to_local(start, tz).time() if start else time()
    return [_parse(f"{v}T{at.isoformat()}" if _DAY.fullmatch(v.strip()) else v, tz).isoformat()
            for v in (x.strip() for x in values)]


_DAY = re.compile(r"\d{4}-\d\d-\d\d")


def days(values: list[str] | None, tz: str, start: datetime | None) -> list[str]:
    """Exception dates as a person reads them: the day, with its time only where that is not the
    series' own. `_parse_list` reads them back as they were."""
    at = to_local(start, tz).time() if start else time()
    local = sorted(to_local(to_utc(datetime.fromisoformat(v.replace("Z", "+00:00")), tz), tz).replace(tzinfo=None)
                   for v in values or ())
    return [d.date().isoformat() if d.time() == at else d.isoformat() for d in local]


class _Common(BaseModel):
    title: str
    description: Optional[str] = None
    rrule: Optional[str] = None
    exdates: Optional[List[str]] = None

    @field_validator("title")
    @classmethod
    def _t(cls, v: str) -> str:
        v = v.strip()
        if not v or len(v) > 500:
            raise ValueError("title is required, at most 500 characters")
        return v

    @field_validator("description")
    @classmethod
    def _d(cls, v):
        if v is not None and len(v) > 10000:
            raise ValueError("description is too long")
        return v

    @field_validator("rrule")
    @classmethod
    def _r(cls, v):
        try:
            return check_rrule(v)
        except BadRule as e:
            raise ValueError(str(e))


class EventCreateRequest(_Common):
    dtstart: str
    dtend: Optional[str] = None
    timezone: str = Field(default_factory=lambda: settings.tz)
    rdates: Optional[List[str]] = None
    all_day: bool = False
    closing: Optional[bool] = None  # as `lesson`; an event is one or the other
    lesson: Optional[bool] = None   # absent leaves it as it is: the phone's form has no such field
    location: Optional[str] = None

    @field_validator("timezone")
    @classmethod
    def _z(cls, v: str) -> str:
        if not valid_zone(v):
            raise ValueError("unknown time zone")
        return v

    @field_validator("location")
    @classmethod
    def _l(cls, v):
        if v is not None and len(v) > 500:
            raise ValueError("location is too long")
        return v


class TaskCreateRequest(_Common):
    due_date: Optional[str] = None


def event_view(e: Event) -> dict:
    return {
        "id": e.id,
        "title": e.title,
        "description": e.description,
        "location": e.location,
        "dtstart": e.dtstart.isoformat() if e.dtstart else None,
        "dtend": e.dtend.isoformat() if e.dtend else None,
        # The wall clock in the event's own zone, which is what the calendar
        # shows and what the edit form starts from.
        "start_local": to_local(e.dtstart, e.timezone).replace(tzinfo=None).isoformat() if e.dtstart else None,
        "end_local": to_local(e.dtend, e.timezone).replace(tzinfo=None).isoformat() if e.dtend else None,
        "timezone": e.timezone,
        "rrule": e.rrule,
        "exdates": e.exdates,
        "rdates": e.rdates,
        "skipped": days(e.exdates, e.timezone, e.dtstart),
        "extra": days(e.rdates, e.timezone, e.dtstart),
        "all_day": e.all_day,
        "lesson": e.lesson,
        "closing": e.closing,
        "source_type": e.source_type.value,
        "extracted_by": e.extracted_by,
        "confidence": e.confidence,
        "human_edited": e.human_edited,
    }


def task_view(t: Task) -> dict:
    return {
        "id": t.id,
        "title": t.title,
        "description": t.description,
        "due_date": t.due_date.isoformat() if t.due_date else None,
        "due_local": to_local(t.due_date, settings.tz).replace(tzinfo=None).isoformat() if t.due_date else None,
        "rrule": t.rrule,
        "exdates": t.exdates,
        "skipped": days(t.exdates, settings.tz, t.due_date),
        "completed": t.completed,
        "source_type": t.source_type.value,
        "extracted_by": t.extracted_by,
        "confidence": t.confidence,
        "human_edited": t.human_edited,
    }


def _apply_event(event: Event, r: EventCreateRequest) -> None:
    event.title = r.title
    event.description = r.description
    event.location = r.location
    event.timezone = r.timezone
    event.dtstart = _parse(r.dtstart, r.timezone)
    event.dtend = _parse(r.dtend, r.timezone)
    if event.dtend is not None and event.dtend < event.dtstart:
        raise HTTPException(422, "an event cannot end before it starts")
    event.rrule = r.rrule
    event.exdates = _parse_list(r.exdates, r.timezone, event.dtstart)
    event.rdates = _parse_list(r.rdates, r.timezone, event.dtstart)
    event.all_day = r.all_day
    if r.lesson is not None:
        event.lesson = r.lesson
    if r.closing is not None:
        event.closing = r.closing
    if event.lesson and event.closing:
        raise HTTPException(422, "an event is a lesson or a closing, not both")
    if event.closing and event.rrule:
        raise HTTPException(422, "a school closing does not repeat")


def _apply_task(task: Task, r: TaskCreateRequest) -> None:
    task.title = r.title
    task.description = r.description
    task.due_date = _parse(r.due_date, settings.tz)
    task.rrule = r.rrule
    task.exdates = _parse_list(r.exdates, settings.tz, task.due_date)


async def _own_event(session: AsyncSession, user: User, event_id: int) -> Event:
    e = await session.get(Event, event_id)
    if e is None or e.owner_id != user.id:
        raise HTTPException(404, "Event not found")
    return e


async def _own_task(session: AsyncSession, user: User, task_id: int) -> Task:
    t = await session.get(Task, task_id)
    if t is None or t.owner_id != user.id:
        raise HTTPException(404, "Task not found")
    return t


# The writes, shared by these routes and the contract 1.13 views
# (hmbi/api/views.py), so the page and a native client cannot disagree.

async def edit_event(session: AsyncSession, user: User, event_id: int,
                     request: EventCreateRequest) -> Event:
    """Owner only. Marks the row human-edited so no sync overwrites it."""
    event = await _own_event(session, user, event_id)
    _apply_event(event, request)
    mark_edited(event)
    await session.commit()
    await session.refresh(event)
    return event


async def remove_event(session: AsyncSession, user: User, event_id: int) -> None:
    """Deletes the event with its reminders (foreign keys cascade since 1.0.0)."""
    await session.delete(await _own_event(session, user, event_id))
    await session.commit()


def set_completed(task: Task, done: bool) -> None:
    """A task that repeats is due again: done moves it to its next date, not before now, so a long
    overdue one is not ticked once for every week missed. After its last date it is finished."""
    if done and task.rrule and task.due_date:
        due, rule = next_after(task.due_date, settings.tz, task.rrule,
                               max(as_utc(task.due_date), utcnow()), task.exdates)
        if due:
            left = [d for d in task.exdates or () if as_utc(datetime.fromisoformat(d.replace("Z", "+00:00"))) > due]
            task.due_date, task.rrule, task.exdates = due, rule, left or None
            mark_edited(task)
            return
    task.completed = done
    task.completed_at = utcnow() if done else None
    mark_edited(task)  # a source sync must not reopen homework the person finished


async def edit_task(session: AsyncSession, user: User, task_id: int,
                    request: TaskCreateRequest, completed: Optional[bool] = None) -> Task:
    task = await _own_task(session, user, task_id)
    _apply_task(task, request)
    if completed is not None and completed != task.completed:
        set_completed(task, completed)
    mark_edited(task)
    await session.commit()
    await session.refresh(task)
    return task


async def remove_task(session: AsyncSession, user: User, task_id: int) -> None:
    await session.delete(await _own_task(session, user, task_id))
    await session.commit()


async def new_event(session: AsyncSession, user: User, request: EventCreateRequest) -> Event:
    """The page's create, shared with the views' New event (views.py, contract 1.16)."""
    event = Event(owner_id=user.id, source_type=SourceType.UI, human_edited=True)
    _apply_event(event, request)
    session.add(event)
    await session.commit()
    await session.refresh(event)
    return event


async def new_task(session: AsyncSession, user: User, request: TaskCreateRequest) -> Task:
    task = Task(owner_id=user.id, source_type=SourceType.UI, human_edited=True)
    _apply_task(task, request)
    session.add(task)
    await session.commit()
    await session.refresh(task)
    return task


@router.post("/events", status_code=201)
async def create_event(
    request: EventCreateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(db_dependency),
):
    return event_view(await new_event(session, user, request))


@router.put("/events/{event_id}")
async def update_event(
    event_id: int,
    request: EventCreateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(db_dependency),
):
    return event_view(await edit_event(session, user, event_id, request))


@router.delete("/events/{event_id}")
async def delete_event(
    event_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(db_dependency),
):
    await remove_event(session, user, event_id)
    return {"ok": True}


@router.post("/tasks", status_code=201)
async def create_task(
    request: TaskCreateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(db_dependency),
):
    return task_view(await new_task(session, user, request))


@router.put("/tasks/{task_id}")
async def update_task(
    task_id: int,
    request: TaskCreateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(db_dependency),
):
    return task_view(await edit_task(session, user, task_id, request))


@router.delete("/tasks/{task_id}")
async def delete_task(
    task_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(db_dependency),
):
    await remove_task(session, user, task_id)
    return {"ok": True}


@router.post("/tasks/{task_id}/toggle")
async def toggle_task(
    task_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(db_dependency),
):
    task = await _own_task(session, user, task_id)
    set_completed(task, not task.completed)
    await session.commit()
    return {"id": task.id, "completed": task.completed, "due_date": task.due_date.isoformat() if task.due_date else None}


@router.get("/events/{event_id}")
async def get_event(
    event_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(db_dependency),
):
    return event_view(await _own_event(session, user, event_id))


@router.get("/tasks/{task_id}")
async def get_task(
    task_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(db_dependency),
):
    return task_view(await _own_task(session, user, task_id))


@router.get("/events")
async def list_events(
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    events = (await session.execute(
        select(Event).where(Event.owner_id == user.id, Event.cancelled.is_(False))
        .order_by(Event.dtstart)
    )).scalars().all()
    return [event_view(e) for e in events]


@router.get("/tasks")
async def list_tasks(
    completed: bool = False,
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    """The open tasks by due date; `?completed=true` the last 200 settled ones, latest first."""
    query = select(Task).where(Task.owner_id == user.id, Task.completed.is_(completed))
    query = query.order_by(Task.completed_at.desc()).limit(200) if completed else query.order_by(Task.due_date)
    tasks = (await session.execute(query)).scalars().all()
    return [task_view(t) for t in tasks]


def _length(e: Event) -> timedelta:
    return (as_utc(e.dtend) - as_utc(e.dtstart)) if e.dtend else timedelta(0)


@router.get("/occurrences")
async def list_occurrences(
    start: str = Query(..., alias="from"),
    end: str = Query(..., alias="to"),
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    """Every event occurrence in [from, to), recurring events expanded in
    their own zone. What a calendar view draws; /api/events is the rows."""
    lo, hi = _parse(start, settings.tz), _parse(end, settings.tz)
    if lo is None or hi is None or hi <= lo:
        raise HTTPException(422, "from and to are required, from before to")
    if hi - lo > timedelta(days=62):
        raise HTTPException(422, "at most 62 days at a time")
    rows = (await session.execute(
        select(Event).where(
            Event.owner_id == user.id, Event.cancelled.is_(False),
            or_(Event.rrule.isnot(None), Event.rdates.isnot(None),
                (Event.dtstart < hi) & (Event.dtstart >= lo - timedelta(days=31))))
    )).scalars().all()
    out = []
    closed = await lessons.closings(session, user.id)
    for row in rows:
        for occ, e in lessons.expand(row, lo - _length(row), hi, closed):
            length = _length(e)
            if occ + length < lo and length:
                continue
            out.append({
                "event_id": e.id,
                "title": e.title,
                "location": e.location,
                "start": occ.isoformat(),
                "end": (occ + length).isoformat() if e.dtend else None,
                "start_local": to_local(occ, e.timezone).replace(tzinfo=None).isoformat(),
                "end_local": to_local(occ + length, e.timezone).replace(tzinfo=None).isoformat() if e.dtend else None,
                "timezone": e.timezone,
                "all_day": e.all_day,
                # The day an all-day item ends on, typed or imported alike (lessons.days).
                "last_day": (to_local(occ, e.timezone).date() + timedelta(days=lessons.days(e) - 1)).isoformat()
                            if e.all_day else None,
                "recurring": bool(e.rrule or e.rdates),
                "source_type": e.source_type.value,
                "confidence": e.confidence,
                "human_edited": e.human_edited,
            })
    out.sort(key=lambda o: o["start"])
    return out
