"""Contract 1.13 views (hmkit contract/spec.md §13, hmkit#221).

What a native client (HMobile) needs to draw HMbi without code for it: the
three kinds routing already names (`routing.ENTITIES`: document, event, task),
with typed fields, the layouts they draw in and the actions on them.

- **Scope is the owner's**, as everywhere in HMbi: another person's row is a
  404, never a 403 (`_own_event`, `_own_task`).
- **The writes are the page's own functions** (`items.new_event`,
  `items.edit_event`, `items.new_task`, `items.edit_task`, `items.remove_*`,
  `documents.remove`), so validation and the human-edited mark cannot differ
  between the page and a native client. Since contract 1.16 the forms take
  `datetime` inputs, RFC 3339 with an offset (a start, an end, a due time).
- **An event's edit is the whole series**, in the event's own zone. `repeat` is
  the web's choice in words and `rule` the rule of a custom one; `all_day`
  changes the flag, and an all-day event's `end` names its last day by date
  (`viewforms`).
- **A task repeats too** (3.24.0): `repeat`, `rule` as an event's, and done moves a repeating one
  to its next date (`items.set_completed`). `skipped` names the days left out, one a line.
- **New event, New task** (1.16, hmobile#85): entity actions, a `POST` to the
  list path answering 201 and the new item, as the web's + buttons.
- **The calendar is the home** (1.16, hmobile#84): `occurrence` is the first
  entity because the web opens on it.
- **`theme`** (1.16, hmobile#86) is the instance theme (`hm/theme`): auto
  names no scheme (Tron went in 3.01.0).
- **Times are datetimes in the row's own zone**: an event's `timezone`, a
  task's household zone (`settings.tz`), the offset written out, as §13 asks.
- **The calendar** (`custom:hmbi.calendar`, hmobile#7):
  a native month grid. Its data is the `occurrence` kind: every occurrence
  of an event, recurring events expanded here by `recurrence.occurrences` in
  the event's own zone (as `/api/occurrences`), because a client expanding an
  RRULE itself would get exdates, rdates and zone changes wrong. A month is
  reached with 1.14's `until`; the buckets say which months have anything.
  The list starts `HORIZON_MONTHS` ahead (a weekly rule has no last one).
  Read-only: an occurrence is edited as its event (`event` ref).
- **Paging**: events by start, newest first, keyset `<microseconds>.<id>`
  (two events can start together); tasks and documents by id, newest first.
  A search (`q`) is one page of at most 50, on the columns routing's search
  reads.
"""

import re
from datetime import UTC, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi import carried, documents, runtime
from hmbi.api import items as items_api
from hmbi.api.items import EventCreateRequest, TaskCreateRequest
from hmbi.german import german
from hmbi.viewforms import (CUSTOM, REPEAT_CHOICES, day_end, form_body, moved, new_rule, repeat,
                            skipped, turned_all_day)
from hmbi.auth import get_current_user
from hmbi.config import settings
from hmbi.database import db_dependency
from hmbi.models import Document, Event, Task, User
from hmbi.timeutil import as_utc, to_local

router = APIRouter(prefix="/api/hm", tags=["views"])

PREFIX = "/api/hm/items/"
ITEMS = "api/hm/items"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _both(en: str, ru: str) -> dict:
    return {"en": en, "ru": ru}


def _f(key: str, type_: str, en: str, ru: str, role: Optional[str] = None) -> dict:
    out = {"key": key, "type": type_, "label": _both(en, ru)}
    if role:
        out["role"] = role
    return out


def _input(key: str, type_: str, en: str, ru: str, *, help_text: dict | None = None,
           **options) -> dict:
    item = {"key": key, "type": type_, "label": en, "labels": _both(en, ru), **options}
    if help_text:
        item.update(help=help_text["en"], helps=help_text)
    return item


EDIT = _both("Edit", "Изменить")
NEW = {"event": _both("New event", "Новое событие"), "task": _both("New task", "Новая задача"),
       "document": _both("New document", "Новый документ")}
DEFAULT_ACCENT = "#ff543a"
TITLE = _input("title", "string", "Title", "Название")
NOTES = _input("description", "string", "Notes", "Заметки")
START = _input("start", "datetime", "Starts", "Начало")
END = _input("end", "datetime", "Ends", "Конец")
ALL_DAY = _input("all_day", "bool", "All day", "Весь день")
REPEAT = _input("repeat", "enum", "Repeats", "Повторяется", choices=REPEAT_CHOICES, choices_texts={
    "never": _both("Never", "Никогда"),
    "daily": _both("Every day", "Каждый день"),
    "weekly": _both("Every week", "Каждую неделю"),
    "biweekly": _both("Every two weeks", "Каждые две недели"),
    "monthly": _both("Every month", "Каждый месяц"),
    "yearly": _both("Every year", "Каждый год"),
    "custom": _both("Custom", "Своё правило"),
})
RULE = _input("rule", "string", "Custom rule", "Своё правило", help_text=_both(
    "Calendar rule (RFC 5545), read only when Repeats is Custom.",
    "Правило календаря (RFC 5545), применяется только при выборе своего правила.",
))
SKIPPED = _input("skipped", "string", "Dates to skip", "Пропустить даты", help_text=_both(
    "One day a line, such as 2027-01-31. For something that repeats.",
    "По одной дате на строку, например 2027-01-31. Для повторяющихся записей.",
))
DUE = _input("due", "datetime", "Due", "Срок")
DELETE = _both("Delete", "Удалить")

REPEATING = [
    _f("repeats", "bool", "Repeats", "Повторяется"),
    {**_f("repeat", "enum", "Repeat", "Повтор"), "choices": REPEAT_CHOICES},
    _f("rule", "text", "Custom rule", "Своё правило"),
    _f("skipped", "text", "Dates to skip", "Пропустить даты"),
]

# kind -> (title, icon, fields, layouts, edit form or None)
KINDS = {
    "event": (_both("Events", "События"), "calendar", [
        _f("title", "text", "Title", "Название", "title"),
        _f("location", "text", "Place", "Место", "subtitle"),
        _f("start", "datetime", "Starts", "Начало", "date"),
        _f("end", "datetime", "Ends", "Конец"),
        _f("all_day", "bool", "All day", "Весь день"),
        *REPEATING,
        _f("description", "text", "Notes", "Заметки"),
    ], ["timeline", "list"], [
        TITLE,
        START, END, ALL_DAY,
        _input("location", "string", "Place", "Место"),
        REPEAT, RULE, SKIPPED,
        NOTES,
    ]),
    "task": (_both("Tasks", "Задачи"), "checklist", [
        _f("title", "text", "Title", "Название", "title"),
        _f("description", "text", "Notes", "Заметки", "subtitle"),
        _f("due", "datetime", "Due", "Срок", "date"),
        _f("completed", "bool", "Done", "Выполнено"),
        *REPEATING,
    ], ["list", "timeline"], [
        TITLE,
        DUE,
        REPEAT, RULE, SKIPPED,
        NOTES,
        _input("completed", "bool", "Done", "Выполнено"),
    ]),
    # A document is read into proposals and keeps its original (documents.py):
    # nothing to edit, and its delete is HMC's undo.
    "document": (_both("Documents", "Документы"), "document", [
        _f("filename", "text", "File", "Файл", "title"),
        _f("type", "text", "Type", "Тип", "subtitle"),
        _f("added", "datetime", "Added", "Добавлен", "date"),
        _f("size", "number", "Size, bytes", "Размер, байт"),
        _f("original", "file", "Original", "Оригинал"),
    ], ["list", "timeline"], None),
}


# The create forms (1.16): the edit form without done, and without days to skip in what does not
# exist yet; an event needs its start.
CREATE = {kind: [x for x in KINDS[kind][4] if x["key"] not in ("completed", "skipped")] for kind in ("event", "task")}
REQUIRED = {"event": ("title", "start"), "task": ("title",)}


def _file_form() -> list:
    """New document (§13 `file` input, §16 staged files, hmbi/api/sync.py): what HMC's upload
    takes, at its cap (routing.ACCEPTS, routing.MAX_BYTES)."""
    from hmbi.api.routing import ACCEPTS, MAX_BYTES
    return [_input("file", "file", "File", "Файл", accepts=ACCEPTS, max_bytes=MAX_BYTES)]


def theme() -> dict:
    t = runtime.theme()
    out = {"accent": DEFAULT_ACCENT}
    if t in ("light", "dark"):
        out["scheme"] = "light" if t == "light" else "dark"
    return out


def document() -> dict:
    entities = []
    for kind, (title, icon, fields, layouts, form) in KINDS.items():
        path = f"{ITEMS}/{kind}"
        actions = []
        if form:
            actions.append({"id": "edit", "label": EDIT, "method": "PATCH",
                            "path": path + "/{id}", "form": form})
        actions.append({"id": "delete", "label": DELETE, "method": "DELETE", "path": path + "/{id}"})
        if kind in CREATE or kind == "document":
            actions.append({"id": "new", "label": NEW[kind], "method": "POST", "path": path,
                            "form": CREATE[kind] if kind in CREATE else _file_form()})
        entities.append({"kind": kind, "title": title, "icon": icon,
                         "list": {"path": path, "page": "cursor", "search": True},
                         "detail": {"path": path + "/{id}"},
                         "fields": fields, "layouts": layouts, "actions": actions})
    # A custom layout names this install (§13, contract 2.23 rule 8): `hmbi.calendar` standalone.
    calendar = {**OCCURRENCE, "layouts": [f"custom:{documents.app()}.calendar", *OCCURRENCE["layouts"]]}
    return german({"schema": "hm-views/1", "entities": [calendar] + entities, "theme": theme()})


OCCURRENCES = "api/hm/occurrences"
HORIZON_MONTHS = 12
RANGE_DAYS = 366   # the longest `from` to `to` answered (§13 Range): a year view in one read
OCCURRENCE = {
    "kind": "occurrence", "title": _both("Calendar", "Календарь"), "icon": "calendar",
    "list": {"path": OCCURRENCES, "page": "cursor", "search": True, "histogram": True,
             "range": {"end": "end", "days": RANGE_DAYS}},
    "detail": {"path": OCCURRENCES + "/{id}"},
    "fields": [
        _f("title", "text", "Title", "Название", "title"),
        _f("location", "text", "Place", "Место", "subtitle"),
        _f("start", "datetime", "Starts", "Начало", "date"),
        _f("end", "datetime", "Ends", "Конец"),
        _f("all_day", "bool", "All day", "Весь день"),
        *REPEATING[:2], REPEATING[3],
        {"key": "event", "type": "ref", "of": "event", "label": _both("Event", "Событие")},
    ],
    "layouts": ["timeline", "list"],
}


def _iso(dt: Optional[datetime], tz: Optional[str]) -> Optional[str]:
    return to_local(dt, tz).isoformat() if dt else None


def _repeating(row, tz: str, start: Optional[datetime]) -> dict:
    word = repeat(row.rrule)
    return {"repeats": bool(row.rrule), "repeat": word, "rule": row.rrule if word == CUSTOM else None,
            "skipped": "\n".join(items_api.days(row.exdates, tz, start)) or None}


def item(kind: str, row) -> dict:
    if kind == "event":
        from hmbi.api.calendar import _end   # it imports this module
        return {"id": str(row.id), "title": row.title, "location": row.location,
                "start": _iso(row.dtstart, row.timezone),
                "end": _iso(_end(as_utc(row.dtstart), row), row.timezone),
                "all_day": bool(row.all_day), **_repeating(row, row.timezone, row.dtstart),
                "description": row.description}
    if kind == "task":
        return {"id": str(row.id), "title": row.title, "description": row.description,
                "due": _iso(row.due_date, settings.tz), "completed": bool(row.completed),
                **_repeating(row, settings.tz, row.due_date)}
    out = {"id": str(row.id), "filename": row.filename, "type": row.content_type,
           "added": _iso(row.created_at, "UTC"), "size": row.size}
    if documents.original(row).is_file():  # absent on a row from before originals were kept
        out["original"] = {"path": f"{ITEMS}/document/{row.id}/original", "mime": _mime(row),
                           "name": row.filename.replace("/", "_") or "document", "bytes": row.size}
    return out


def _mime(row) -> str:
    t = (row.content_type or "").strip().lower()
    return t if re.fullmatch(r"[\w.+-]+/[\w.+-]+", t) else "application/octet-stream"


MODEL = {"event": Event, "task": Task, "document": Document}
SEARCH = {"event": (Event.title, Event.location, Event.description),
          "task": (Task.title, Task.description), "document": (Document.filename,)}


def _kind(kind: str) -> str:
    if kind not in KINDS:
        raise HTTPException(404, "no such kind")
    return kind


async def _one(session: AsyncSession, user: User, kind: str, item_id: str):
    row = await session.get(MODEL[_kind(kind)], int(item_id)) if item_id.isdigit() else None
    if row is None or row.owner_id != user.id:
        raise HTTPException(404, "no such item")
    return row


def _us(dt: datetime) -> int:
    return (as_utc(dt) - EPOCH) // timedelta(microseconds=1)


@router.get("/views")
async def views(user: User = Depends(get_current_user)):
    return document()


@router.get("/items/{kind}")
async def page(kind: str, after: Optional[str] = None, limit: str = "50", q: str = "",
               user: User = Depends(get_current_user),
               session: AsyncSession = Depends(db_dependency)):
    model = MODEL[_kind(kind)]
    if not limit.isdigit():
        raise HTTPException(400, "malformed limit")
    n = max(1, min(int(limit), 200))
    query = select(model).where(model.owner_id == user.id)
    by_start = kind == "event"
    if q.strip():
        like = f"%{q.strip().lower()}%"
        query = query.where(or_(*[func.lower(c).like(like) for c in SEARCH[kind]]))
        order = (Event.dtstart.desc(), Event.id.desc()) if by_start else (model.id.desc(),)
        rows = (await session.execute(query.order_by(*order).limit(min(n, 50)))).scalars().all()
        return {"items": [item(kind, r) for r in rows], "next": None}
    if after is not None:
        try:
            if by_start:
                us, _, last = after.partition(".")
                at, last = EPOCH + timedelta(microseconds=int(us)), int(last)
                query = query.where(or_(Event.dtstart < at,
                                        and_(Event.dtstart == at, Event.id < last)))
            else:
                if not after.isdigit():
                    raise ValueError(after)
                query = query.where(model.id < int(after))
        except (ValueError, OverflowError):
            raise HTTPException(400, "malformed after")
    order = (Event.dtstart.desc(), Event.id.desc()) if by_start else (model.id.desc(),)
    rows = list((await session.execute(query.order_by(*order).limit(n + 1))).scalars().all())
    more = len(rows) > n
    rows = rows[:n]
    nxt = None
    if more:
        last = rows[-1]
        nxt = f"{_us(last.dtstart)}.{last.id}" if by_start else str(last.id)
    return {"items": [item(kind, r) for r in rows], "next": nxt}


@router.get("/items/{kind}/{item_id}")
async def one(kind: str, item_id: str, user: User = Depends(get_current_user),
              session: AsyncSession = Depends(db_dependency)):
    return item(kind, await _one(session, user, kind, item_id))


@router.get("/items/document/{item_id}/original")
async def original(item_id: str, user: User = Depends(get_current_user),
                   session: AsyncSession = Depends(db_dependency)):
    """The document's bytes, to its owner only (hmkit blocks/security.md, "Serving back a file
    somebody uploaded"): a PDF, JPEG or PNG inline, anything else a download under a sandbox CSP,
    so an uploaded HTML or SVG never runs as this origin. No sandbox on the PDF: Chromium's
    viewer shows a sandboxed PDF blank."""
    row = await _one(session, user, "document", item_id)
    path = documents.original(row)
    if not path.is_file():
        raise HTTPException(404, "no original kept")
    mime = _mime(row)
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"}
    if mime not in INLINE:
        headers["Content-Security-Policy"] = "sandbox"
    return FileResponse(path, media_type=mime, filename=row.filename.replace("/", "_") or "document",
                        content_disposition_type="inline" if mime in INLINE else "attachment", headers=headers)


INLINE = ("application/pdf", "image/jpeg", "image/png")


def _skipped(body: dict, stored: Optional[list], tz: str, start: Optional[datetime]) -> Optional[list]:
    """The days to skip as the row keeps them: the form's when it sent them, else the stored ones."""
    if "skipped" not in body:
        return stored
    return items_api._parse_list(skipped(body["skipped"], items_api.days(stored, tz, start)), tz, start)


def _task_edit(row: Task, body: dict) -> TaskCreateRequest:
    """The whole task: the row's own values, and the form's over them. A moved due time takes the
    skipped days along, as an event's start does."""
    tz, was = settings.tz, as_utc(row.due_date)
    due = body["due"] if "due" in body else row.due_date and to_local(row.due_date, tz).replace(tzinfo=None).isoformat()
    rule = new_rule(body, row.rrule)
    exdates = None if row.rrule and rule is None else _skipped(body, row.exdates, tz, was)
    if was and body.get("due"):
        exdates = moved(exdates, was, datetime.fromisoformat(due), tz)
    req = TaskCreateRequest(
        title=body.get("title", row.title), description=body.get("description", row.description),
        due_date=due, rrule=None if rule == row.rrule else rule, exdates=exdates)
    req.rrule = req.rrule or rule   # as `_event_edit`
    return req


def _event_edit(row: Event, body: dict) -> EventCreateRequest:
    """The whole event as the page would send it: the row's own values, and the form's over them."""
    tz, imported = row.timezone, bool(row.uid)
    all_day = body.get("all_day", bool(row.all_day))
    was = as_utc(row.dtstart)
    start = datetime.fromisoformat(body["start"]) if body.get("start") else was
    if "end" in body:
        end = body["end"] and (day_end(datetime.fromisoformat(body["end"]), start, tz, imported)
                               if all_day else body["end"])
    elif row.dtend is None:
        end = None
    elif all_day and not row.all_day:
        end = turned_all_day(start, as_utc(row.dtend), tz, imported)
    else:
        # Only the start was given: the event moves and keeps its length, in its own zone, so that
        # an hour stays an hour across a change of the clocks (hmbi#174).
        shift = to_local(start, tz).replace(tzinfo=None) - to_local(was, tz).replace(tzinfo=None)
        end = (to_local(row.dtend, tz).replace(tzinfo=None) + shift).isoformat()
    if end and not all_day and to_local(datetime.fromisoformat(end), tz) == to_local(start, tz):
        end = None   # no length is no end: the calendar draws both as an hour (hmbi#174)
    rule = new_rule(body, row.rrule)
    # One event is left of a series that stops repeating: its skipped and extra dates go with it.
    stops = bool(row.rrule) and rule is None
    req = EventCreateRequest(
        title=body.get("title", row.title), description=body.get("description", row.description),
        location=body.get("location", row.location),
        dtstart=to_local(start, tz).replace(tzinfo=None).isoformat(), dtend=end or None, timezone=tz,
        rrule=None if rule == row.rrule else rule,
        exdates=None if stops else moved(_skipped(body, row.exdates, tz, was), was, start, tz),
        rdates=None if stops else moved(row.rdates, was, start, tz), all_day=all_day)
    # A stored rule nobody touched is not checked again, or an old broken one blocks every edit.
    req.rrule = req.rrule or rule
    return req


@router.patch("/items/{kind}/{item_id}")
async def edit(request: Request, kind: str, item_id: str,
               user: User = Depends(get_current_user),
               session: AsyncSession = Depends(db_dependency)):
    """The form's keys only, through the page's own edit; the fresh item (§13), with §16's
    `If-Match` checked first and its `ETag` answered."""
    if (refusal := await carried.precheck(session, request, user, kind, item_id)) is not None:
        return refusal
    row = await _one(session, user, kind, item_id)
    if (refusal := await carried.stale(session, request, kind, row, item)) is not None:
        return refusal
    form = KINDS[kind][4]
    if not form:
        raise HTTPException(405, "a document is not edited")
    body = await form_body(request, form)
    try:
        if kind == "event":
            req = _event_edit(row, body)
            fresh = await items_api.edit_event(session, user, row.id, req)
        else:
            fresh = await items_api.edit_task(session, user, row.id, _task_edit(row, body), body.get("completed"))
    except ValidationError as e:
        raise HTTPException(400, e.errors()[0].get("msg", "invalid"))
    except HTTPException as e:
        if e.status_code == 422:
            raise HTTPException(400, e.detail)
        raise
    return await carried.tagged(session, kind, fresh.id, item(kind, fresh))


@router.post("/items/{kind}", status_code=201)
async def create(request: Request, kind: str, user: User = Depends(get_current_user),
                 session: AsyncSession = Depends(db_dependency)):
    """New event, New task (1.16): through the page's own create; 201 and the new item."""
    if _kind(kind) not in CREATE:
        raise HTTPException(405, "a document arrives through HMC")
    body = await form_body(request, CREATE[kind], REQUIRED[kind])
    try:
        if kind == "event":
            all_day, end = body.get("all_day", False), body.get("end")
            if all_day and end:
                end = day_end(datetime.fromisoformat(end), datetime.fromisoformat(body["start"]), settings.tz, False)
            elif end and datetime.fromisoformat(end) == datetime.fromisoformat(body["start"]):
                end = None
            row = await items_api.new_event(session, user, EventCreateRequest(
                title=body["title"], description=body.get("description"), location=body.get("location"),
                dtstart=body["start"], dtend=end, all_day=all_day, rrule=new_rule(body)))
        else:
            row = await items_api.new_task(session, user, TaskCreateRequest(
                title=body["title"], description=body.get("description"), due_date=body.get("due"),
                rrule=new_rule(body)))
    except ValidationError as e:
        raise HTTPException(400, e.errors()[0].get("msg", "invalid"))
    except HTTPException as e:
        if e.status_code == 422:
            raise HTTPException(400, e.detail)
        raise
    return await carried.tagged(session, kind, row.id, item(kind, row), created=True)


@router.delete("/items/{kind}/{item_id}")
async def delete(request: Request, kind: str, item_id: str, user: User = Depends(get_current_user),
                 session: AsyncSession = Depends(db_dependency)):
    if (refusal := await carried.precheck(session, request, user, kind, item_id)) is not None:
        return refusal
    row = await _one(session, user, kind, item_id)
    if (refusal := await carried.stale(session, request, kind, row, item)) is not None:
        return refusal
    if kind == "event":
        await items_api.remove_event(session, user, row.id)
    elif kind == "task":
        await items_api.remove_task(session, user, row.id)
    else:
        await documents.remove(session, user, row, "ui")
        await session.commit()
    return Response(status_code=204, headers={"ETag": f'"{await carried.rev(session, kind, row.id)}"'})

