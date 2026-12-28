"""iCalendar in and out, zone-aware (rework stage B, 1.1.0).

Three rules, each one a bug the 1.0.0 parser had:

- An instant is read with its zone. A TZID value arrives aware (icalendar
  maps IANA and Windows names to zoneinfo) and is converted to UTC; a
  floating value ("18:00", no zone) is the owner's wall clock, never UTC; a
  DATE is local midnight. The zone NAME is kept beside the instant, because
  a weekly 18:00 stays 18:00 across DST only when it is expanded in its zone.
  The old parser read `tzid` as a VEVENT property, which no calendar sends,
  so every event was filed under Europe/Berlin whatever it said.
- An item has an identity: UID plus RECURRENCE-ID. Importing the same file
  twice updated nothing and added everything again. Now a row with the same
  identity is updated, unless a person edited it, and then it is left alone.
- A changed occurrence of a series (RECURRENCE-ID) is its own row, and the
  instant it replaces is added to the series' exdates, so the calendar shows
  the moved one and not both. The old parser dropped RECURRENCE-ID and the
  override arrived as a second, unrelated event.

`parse()` is the one reader. The direct import (Settings), the review queue
(upload, Telegram, watched folder) and the CalDAV sync all go through it.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from icalendar import Calendar
from icalendar import Event as VEvent
from icalendar import Todo as VTodo
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi import lessons
from hmbi.config import settings
from hmbi.models import Event, SourceType, Task
from hmbi.recurrence import BadRule, check_rrule
from hmbi.timeutil import as_utc, to_local, to_utc, utcnow, valid_zone

logger = logging.getLogger(__name__)

MAX_ICS_BYTES = 5 * 1024 * 1024
MAX_ICS_COMPONENTS = 2000

# A school closing (Event.closing) in a calendar file.
CLOSING = "X-HMBI-CLOSING"

# What this app writes as a UID when a row has none of its own. Read back,
# it names the row, so exporting and re-importing adds no copy.
_OWN_UID = re.compile(r"^hmbi-(event|task)-(\d+)@hmbi\.local$")


class BadCalendar(ValueError):
    """The bytes are not an iCalendar file."""


@dataclass
class Item:
    """One VEVENT or VTODO, normalised. Instants are aware UTC."""
    kind: str  # event, task
    uid: str | None
    recurrence_id: datetime | None
    fields: dict


@dataclass
class ImportResult:
    created: int = 0
    updated: int = 0
    kept: int = 0  # matched a row a person edited; left as it is
    skipped: int = 0  # unreadable or refused (e.g. an HOURLY rule)
    seen: set = field(default_factory=set)  # (uid, recurrence_id) of every item read


# ---------------------------------------------------------------- reading

def _zone_of(prop, default_tz: str) -> str:
    dt = prop.dt
    if isinstance(dt, datetime) and dt.tzinfo is not None:
        key = getattr(dt.tzinfo, "key", None)
        if key and valid_zone(key):
            return key
        if dt.utcoffset() == timedelta(0):
            return "UTC"
    tzid = prop.params.get("TZID") if hasattr(prop, "params") else None
    if tzid and valid_zone(str(tzid)):
        return str(tzid)
    return default_tz


def _instant(value, tz: str) -> datetime:
    """A DATE-TIME or DATE as a UTC instant; floating and DATE are in `tz`."""
    if isinstance(value, datetime):
        return as_utc(value) if value.tzinfo is not None else to_utc(value, tz)
    if isinstance(value, date):
        return to_utc(value, tz)
    raise ValueError(f"not a date: {value!r}")


def _date_list(comp, name: str, tz: str) -> list[str] | None:
    raw = comp.get(name)
    if raw is None:
        return None
    out = []
    for group in raw if isinstance(raw, list) else [raw]:
        for d in getattr(group, "dts", [group]):
            try:
                out.append(_instant(d.dt, tz).isoformat())
            except ValueError:
                continue
    return out or None


def _text(comp, name: str, limit: int) -> str | None:
    v = comp.get(name)
    if v is None:
        return None
    s = str(v).strip()
    return s[:limit] or None


def _rrule(comp) -> str | None:
    prop = comp.get("rrule")
    if prop is None:
        return None
    return check_rrule(prop.to_ical().decode())  # BadRule refuses the component


def _event(comp: VEvent, default_tz: str) -> Item:
    start = comp.get("dtstart")
    if start is None:
        raise ValueError("VEVENT without DTSTART")
    tz = _zone_of(start, default_tz)
    all_day = not isinstance(start.dt, datetime)
    dtstart = _instant(start.dt, tz)
    dtend = None
    if comp.get("dtend") is not None:
        dtend = _instant(comp["dtend"].dt, tz)
    elif comp.get("duration") is not None:
        dtend = dtstart + comp["duration"].dt
    if dtend is not None and dtend < dtstart:
        dtend = None
    rid = comp.get("recurrence-id")
    # Said only when present: a calendar that does not know the category never takes it away.
    closing = {"closing": True} if str(comp.get(CLOSING, "")).upper() == "TRUE" else {}
    return Item(
        kind="event",
        uid=_text(comp, "uid", 255),
        recurrence_id=_instant(rid.dt, tz) if rid is not None else None,
        fields={
            "title": _text(comp, "summary", 500) or "Untitled",
            "description": _text(comp, "description", 10000),
            "location": _text(comp, "location", 500),
            "dtstart": dtstart,
            "dtend": dtend,
            "timezone": tz,
            "all_day": all_day,
            "rrule": _rrule(comp),
            "exdates": _date_list(comp, "exdate", tz),
            "rdates": _date_list(comp, "rdate", tz),
            "cancelled": str(comp.get("status", "")).upper() == "CANCELLED",
            **closing,
        },
    )


def _task(comp: VTodo, default_tz: str) -> Item:
    due = comp.get("due")
    tz = _zone_of(due, default_tz) if due is not None else default_tz
    done = comp.get("completed")
    return Item(
        kind="task",
        uid=_text(comp, "uid", 255),
        recurrence_id=None,
        fields={
            "title": _text(comp, "summary", 500) or "Untitled",
            "description": _text(comp, "description", 10000),
            "due_date": _instant(due.dt, tz) if due is not None else None,
            "timezone": tz,
            "completed": str(comp.get("status", "")).upper() == "COMPLETED",
            "completed_at": _instant(done.dt, tz) if done is not None else None,
            "rrule": _rrule(comp),
        },
    )


def parse(data: bytes, default_tz: str | None = None) -> tuple[list[Item], int]:
    """Every VEVENT and VTODO in `data`, and how many were skipped.

    Overrides (RECURRENCE-ID) come back as their own items, and the instant
    each replaces is already added to its series' exdates."""
    tz = default_tz or settings.tz
    try:
        cal = Calendar.from_ical(data)
    except Exception as e:
        raise BadCalendar(f"not an iCalendar file ({type(e).__name__})") from None
    items, skipped = [], 0
    for n, comp in enumerate(cal.walk()):
        if n > MAX_ICS_COMPONENTS:
            logger.warning("calendar has more than %d components; the rest ignored", MAX_ICS_COMPONENTS)
            skipped += 1  # an incomplete snapshot must never prune source rows
            break
        try:
            if comp.name == "VEVENT":
                items.append(_event(comp, tz))
            elif comp.name == "VTODO":
                items.append(_task(comp, tz))
        except (ValueError, BadRule) as e:
            skipped += 1
            logger.info("calendar component skipped: %s", e)
    masters = {i.uid: i for i in items if i.kind == "event" and i.uid and i.recurrence_id is None}
    for o in items:
        m = masters.get(o.uid) if o.recurrence_id is not None else None
        if m is not None:
            ex = set(m.fields["exdates"] or ())
            ex.add(o.recurrence_id.isoformat())
            m.fields["exdates"] = sorted(ex)
    return items, skipped


# ---------------------------------------------------------------- writing rows

_EVENT_FIELDS = ("title", "description", "location", "dtstart", "dtend", "timezone",
                 "all_day", "rrule", "exdates", "rdates", "cancelled", "closing")
_TASK_FIELDS = ("title", "description", "due_date", "completed", "completed_at", "rrule")


async def find_existing(session: AsyncSession, owner_id: int, kind: str,
                        uid: str | None, recurrence_id: datetime | None,
                        source_type: SourceType | None = None, source_ref: str | None = None,
                        *, allow_own_uid: bool = False):
    """The row with this identity, or None. A UID this app wrote on export
    names the row directly."""
    if not uid:
        return None
    model = Event if kind == "event" else Task
    own = _OWN_UID.match(uid)
    if own and own.group(1) == kind:
        row = await session.get(model, int(own.group(2)))
        if (row is not None and row.owner_id == owner_id and
                (allow_own_uid or source_type is None or
                 (row.source_type == source_type and row.source_ref == source_ref))):
            return row
        # A foreign feed may copy an exported UID. Its own scoped copy still
        # needs to match on the next poll, rather than inserting every time.
    q = select(model).where(model.owner_id == owner_id, model.uid == uid)
    if source_type is not None:
        q = q.where(model.source_type == source_type, model.source_ref == source_ref)
    if kind == "event":
        q = q.where(Event.recurrence_id.is_(None) if recurrence_id is None
                    else Event.recurrence_id == recurrence_id)
    return (await session.execute(q.limit(1))).scalar_one_or_none()


def apply(row, item: Item) -> None:
    for k in (_EVENT_FIELDS if item.kind == "event" else _TASK_FIELDS):
        if k in item.fields:
            setattr(row, k, item.fields[k])
    row.uid = item.uid
    if item.kind == "event":
        row.recurrence_id = item.recurrence_id
        row.source_origin = "structured"  # a structured item now owns this row
        row.source_event_key = (item.uid + (":" + item.recurrence_id.isoformat()
                               if item.recurrence_id else "")) if item.uid else None


async def upsert(session: AsyncSession, owner_id: int, item: Item, source_type: SourceType,
                 source_ref: str | None, result: ImportResult, *, allow_own_uid: bool = False) -> None:
    """Insert, update, or keep (a row a person edited). Caller commits."""
    result.seen.add((item.uid, item.recurrence_id))
    row = await find_existing(session, owner_id, item.kind, item.uid, item.recurrence_id,
                              source_type, source_ref, allow_own_uid=allow_own_uid)
    if row is None:
        model = Event if item.kind == "event" else Task
        row = model(owner_id=owner_id, source_type=source_type, source_ref=source_ref,
                    human_edited=False)
        apply(row, item)
        session.add(row)
        result.created += 1
    elif row.human_edited:
        result.kept += 1
    else:
        apply(row, item)
        row.updated_at = utcnow()
        result.updated += 1


async def import_calendar(session: AsyncSession, data: bytes, owner_id: int,
                          source_type: SourceType = SourceType.ICAL,
                          source_ref: str | None = None) -> ImportResult:
    """Straight into the calendar (the explicit import in Settings, and the
    CalDAV sync). Caller commits."""
    items, skipped = parse(data)
    result = ImportResult(skipped=skipped)
    for item in items:
        await upsert(session, owner_id, item, source_type, source_ref, result,
                     allow_own_uid=source_type == SourceType.ICAL)
    return result


# ---------------------------------------------------------------- review queue

def _wall(dt: datetime | None, tz: str) -> str | None:
    """The review form's value: a local wall clock without offset."""
    return to_local(dt, tz).replace(tzinfo=None).isoformat(timespec="minutes") if dt else None


def proposal_item(item: Item) -> dict:
    """An Item as the review form shows it: wall clocks plus their zone."""
    f, tz = item.fields, item.fields["timezone"]
    out = {"type": item.kind, "title": f["title"], "description": f.get("description"),
           "timezone": tz, "rrule": f.get("rrule"), "uid": item.uid,
           "recurrence_id": item.recurrence_id.isoformat() if item.recurrence_id else None,
           "provider": "ical"}
    if item.kind == "event":
        out.update(location=f.get("location"), dtstart=_wall(f["dtstart"], tz),
                   dtend=_wall(f.get("dtend"), tz), all_day=f["all_day"],
                   exdates=f.get("exdates"), rdates=f.get("rdates"), closing=f.get("closing", False))
    else:
        out.update(due_date=_wall(f.get("due_date"), tz))
    return out


async def queue_calendar_for_review(session: AsyncSession, data: bytes, user,
                                    source_type: SourceType, source_ref: str | None) -> list[dict]:
    """An .ics that arrived by Telegram, upload or the watched folder becomes
    proposals like every other channel (blocks/llm.md: nothing enters the
    calendar until a person accepts). Cancelled items are not proposed."""
    from hmbi.ingest import save_extracted_item
    items, _ = parse(data)
    out = []
    for item in items:
        if item.fields.get("cancelled") or item.fields.get("completed"):
            continue
        p = proposal_item(item)
        if await save_extracted_item(session, user, p, source_type, source_ref):
            out.append(p)
    return out


# ---------------------------------------------------------------- export

def event_to_ical(event: Event) -> VEvent:
    v = VEvent()
    tz = event.timezone or settings.tz
    v.add("uid", event.uid or f"hmbi-event-{event.id}@hmbi.local")
    v.add("dtstamp", utcnow())
    v.add("summary", event.title)
    if event.description:
        v.add("description", event.description)
    if event.location:
        v.add("location", event.location)
    if event.all_day:
        start = to_local(event.dtstart, tz).date()
        v.add("dtstart", start)
        v.add("dtend", start + timedelta(days=lessons.days(event)))
    else:
        v.add("dtstart", to_local(event.dtstart, tz))
        if event.dtend:
            v.add("dtend", to_local(event.dtend, tz))
    if event.recurrence_id:
        v.add("recurrence-id", to_local(event.recurrence_id, tz))
    if event.rrule:
        v.add("rrule", event.rrule)  # icalendar parses the RRULE string
    for name, values in (("exdate", event.exdates), ("rdate", event.rdates)):
        for s in values or ():
            try:
                v.add(name, to_local(datetime.fromisoformat(s), tz))
            except ValueError:
                continue
    if event.closing:
        v.add(CLOSING, "TRUE")
    v.add("status", "CANCELLED" if event.cancelled else "CONFIRMED")
    return v


def _ends_early(occ: datetime, shown) -> VEvent:
    """One lesson of a series that a closing ends early: a changed occurrence (RECURRENCE-ID)."""
    v = event_to_ical(shown)
    for name in ("dtstart", "dtend", "rrule", "exdate", "rdate"):
        v.pop(name, None)
    end = occ + (as_utc(shown.dtend) - as_utc(shown.dtstart))
    v.add("dtstart", to_local(occ, shown.timezone))
    v.add("dtend", to_local(end, shown.timezone))
    v.add("recurrence-id", to_local(occ, shown.timezone))
    return v


def task_to_ical(task: Task) -> VTodo:
    v = VTodo()
    v.add("uid", task.uid or f"hmbi-task-{task.id}@hmbi.local")
    v.add("dtstamp", utcnow())
    v.add("summary", task.title)
    if task.description:
        v.add("description", task.description)
    if task.due_date:
        v.add("due", to_local(task.due_date, settings.tz))
    if task.rrule:
        v.add("rrule", task.rrule)
    if task.completed:
        v.add("status", "COMPLETED")
        if task.completed_at:
            v.add("completed", as_utc(task.completed_at))
    else:
        v.add("status", "NEEDS-ACTION")
    return v


async def export_user_calendar(session: AsyncSession, owner_id: int) -> bytes:
    """Every event and open task of one person, with the VTIMEZONEs they use."""
    events = (await session.execute(
        select(Event).where(Event.owner_id == owner_id, Event.cancelled.is_(False))
        .order_by(Event.dtstart))).scalars().all()
    tasks = (await session.execute(
        select(Task).where(Task.owner_id == owner_id, Task.completed.is_(False))
        .order_by(Task.id))).scalars().all()
    closed = lessons.spans(events)
    cal = Calendar()
    cal.add("prodid", "-//HMbi//Family Daily Planning//EN")
    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("x-wr-calname", "HMbi")
    cal.add("x-wr-timezone", settings.tz)
    for e in events:
        gone, cut = lessons.exceptions(e, closed)
        if gone and not e.rrule and not e.rdates:
            continue   # a single lesson, and a closing took it
        v = event_to_ical(e)
        for occ in gone:
            v.add("exdate", to_local(occ, e.timezone))
        cal.add_component(v)
        for occ, shown in cut:
            cal.add_component(_ends_early(occ, shown))
    for t in tasks:
        cal.add_component(task_to_ical(t))
    cal.add_missing_timezones()
    return cal.to_ical()


async def export_closings(session: AsyncSession, owner_id: int) -> bytes:
    """One person's school closings as a calendar of their own, for a house or an alarm clock to
    follow: the official holidays and the closings a person marked. A closing told by its title
    alone is left out: a kindergarten's day off would silence a school morning's alarm. Only the
    title and the time leave the app."""
    rows = (await session.execute(select(Event).where(
        Event.owner_id == owner_id, Event.closing.is_(True), Event.cancelled.is_(False))
        .order_by(Event.dtstart))).scalars().all()
    since = utcnow() - timedelta(days=31)
    cal = Calendar()
    cal.add("prodid", "-//HMbi//School closings//EN")
    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("x-wr-timezone", settings.tz)
    for e in rows:
        span = lessons.closing(e)
        if span is None or span[1] < since:
            continue
        tz = e.timezone or settings.tz
        start, end = (to_local(x, tz) for x in span)
        v = VEvent()
        v.add("uid", f"hmbi-closing-{e.id}@hmbi.local")
        v.add("dtstamp", as_utc(e.updated_at or e.created_at or utcnow()))
        v.add("summary", e.title)
        v.add("dtstart", start.date() if e.all_day else start)
        v.add("dtend", end.date() if e.all_day else end)
        v.add("transp", "TRANSPARENT")
        cal.add_component(v)
    cal.add_missing_timezones()
    return cal.to_ical()
