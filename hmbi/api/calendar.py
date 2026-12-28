"""The calendar's data: `occurrence`, declared in views.OCCURRENCE (contract
1.14 §13, custom:hmbi.calendar, hmobile#7). Every occurrence of the person's
events, recurring ones expanded by `lessons.expand` in the event's own
zone, newest first; a month reached with `until`, the months listed by
`histogram=month`, and what touches the days `from` to `to` oldest first (2.26). Its own module: views.py is a router module and those stay
under 400 lines (tests/test_phase4_kit.py).
"""
import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi import documents, lessons
from hmbi.api import items as items_api
from hmbi.api.views import HORIZON_MONTHS, RANGE_DAYS, SEARCH, _iso
from hmbi.auth import get_current_user
from hmbi.config import settings
from hmbi.database import db_dependency
from hmbi.models import Event, User
from hmbi.timeutil import as_utc, to_local, to_utc
from hmbi.viewforms import repeat

router = APIRouter(prefix="/api/hm", tags=["views"])

# Windows of a year: the expansion
# stops at recurrence.MAX_OCCURRENCES per call, and a daily rule fits a year.

WINDOW = timedelta(days=365)
MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
DAY = re.compile(r"^\d{4}-\d\d-\d\d$")


def _month_key(occ: datetime, e: Event) -> str:
    """The month of the date the item shows: the event's own zone (§13 `until`)."""
    return to_local(occ, e.timezone).strftime("%Y-%m")


def _horizon() -> str:
    now = to_local(datetime.now(UTC), settings.tz)
    m = now.year * 12 + now.month - 1 + HORIZON_MONTHS
    return f"{m // 12:04d}-{m % 12 + 1:02d}"


def _after_month(key: str) -> datetime:
    """The first instant after month `key` anywhere on Earth (UTC-12)."""
    y, m = int(key[:4]), int(key[5:])
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return datetime(y, m, 1, tzinfo=UTC) + timedelta(hours=14)


async def _events(session: AsyncSession, user: User, q: str) -> list[Event]:
    query = select(Event).where(Event.owner_id == user.id, Event.cancelled.is_(False))
    if q.strip():
        like = f"%{q.strip().lower()}%"
        query = query.where(or_(*[func.lower(c).like(like) for c in SEARCH["event"]]))
    return list((await session.execute(query)).scalars().all())


def _expand(rows: list[Event], lo: datetime, hi: datetime, closed: list) -> list[tuple[datetime, Event]]:
    return [pair for e in rows for pair in lessons.expand(e, lo, hi, closed)]


def _end(occ: datetime, e: Event) -> Optional[datetime]:
    """An all-day occurrence ends in the last second of its last day, typed or imported alike, so
    a client that reads the end's date and one that reads midnight as exclusive agree."""
    if not e.dtend:
        return None
    if e.all_day:
        after = to_local(occ, e.timezone).date() + timedelta(days=lessons.days(e))
        return to_utc(datetime.combine(after, time()), e.timezone) - timedelta(seconds=1)
    return occ + (as_utc(e.dtend) - as_utc(e.dtstart))


def _last_day(occ: datetime, e: Event) -> date:
    """The last day the item touches (§13 Range): an end at midnight is the day before."""
    end = _end(occ, e)
    if end is None or end <= occ:
        return to_local(occ, e.timezone).date()
    return to_local(end - timedelta(microseconds=1), e.timezone).date()


def _occurrence(occ: datetime, e: Event) -> dict:
    end = _end(occ, e)
    return {"id": f"{e.id}.{int(occ.timestamp())}", "title": e.title, "location": e.location,
            "start": _iso(occ, e.timezone), "end": _iso(end, e.timezone),
            "all_day": bool(e.all_day), "repeats": bool(e.rrule), "repeat": repeat(e.rrule),   # how, for the page a client draws of it
            "skipped": "\n".join(items_api.days(e.exdates, e.timezone, e.dtstart)) or None,
            "event": documents.hm_uri("event", e.id)}


async def _walk(session, user, q: str, until: str, before=None):
    """Occurrences dated in or before `until`, newest first, a window at a
    time, each strictly before the `before` key (instant, event id)."""
    rows = await _events(session, user, q)
    if not rows:
        return
    closed = await lessons.closings(session, user.id)
    floor = min(as_utc(e.dtstart) for e in rows)
    hi = _after_month(until)
    if before is not None:
        hi = min(hi, before[0] + timedelta(seconds=1))
    while hi > floor:
        lo = hi - WINDOW
        found = [(o, e) for o, e in _expand(rows, lo, hi, closed) if _month_key(o, e) <= until
                 and (before is None or (o, e.id) < before)]
        for o, e in sorted(found, key=lambda x: (x[0], x[1].id), reverse=True):
            yield o, e
        hi = lo


def _days(first: Optional[str], last: Optional[str]) -> tuple[date, date]:
    try:
        if not (DAY.match(first or "") and DAY.match(last or "")):
            raise ValueError
        lo, hi = date.fromisoformat(first), date.fromisoformat(last)
    except ValueError:
        raise HTTPException(400, "from=YYYY-MM-DD&to=YYYY-MM-DD")
    if not 0 <= (hi - lo).days < RANGE_DAYS or lo.year < 1900 or hi.year > 9000:
        raise HTTPException(400, f"from and to: 1 to {RANGE_DAYS} days")
    return lo, hi


async def _between(session, user, q: str, first: date, last: date) -> list[tuple[datetime, Event]]:
    """Occurrences touching a day from `first` to `last` (§13 Range), oldest start first: each
    event is read from its own length before the range, so one still running is never missed."""
    lo = datetime.combine(first, time(), UTC) - timedelta(days=1)   # a day covers every zone
    hi = datetime.combine(last, time(), UTC) + timedelta(days=2)
    closed = await lessons.closings(session, user.id)
    found = []
    for e in await _events(session, user, q):
        length = (as_utc(e.dtend) - as_utc(e.dtstart) if e.dtend else timedelta(0)) + timedelta(days=1)
        found += [(o, x) for o, x in lessons.expand(e, lo - max(length, timedelta(0)), hi, closed)
                  if to_local(o, x.timezone).date() <= last and _last_day(o, x) >= first]
    return sorted(found, key=lambda x: (x[0], x[1].id))


@router.get("/occurrences")
async def occurrence_page(after: Optional[str] = None, limit: str = "50", q: str = "",
                          until: Optional[str] = None, histogram: Optional[str] = None,
                          first: Optional[str] = Query(None, alias="from"),
                          last: Optional[str] = Query(None, alias="to"),
                          user: User = Depends(get_current_user),
                          session: AsyncSession = Depends(db_dependency)):
    ranged = first is not None or last is not None
    if ranged and (until is not None or histogram is not None):
        raise HTTPException(400, "from and to: not with until or histogram")
    if histogram is not None:
        if histogram != "month":
            raise HTTPException(400, "histogram=month only")
        counts: dict[str, int] = {}
        async for o, e in _walk(session, user, q, _horizon()):
            k = _month_key(o, e)
            counts[k] = counts.get(k, 0) + 1
        return {"buckets": [{"key": k, "count": counts[k]} for k in sorted(counts, reverse=True)]}
    if not limit.isdigit():
        raise HTTPException(400, "malformed limit")
    if until is not None and not MONTH.match(until):
        raise HTTPException(400, "malformed until")
    n = max(1, min(int(limit), 200))
    before = None
    if after is not None:
        try:
            ts, _, eid = after.partition(".")
            before = (datetime.fromtimestamp(int(ts), UTC), int(eid))
        except (ValueError, OverflowError, OSError):
            raise HTTPException(400, "malformed after")
    out = []
    if ranged:
        out = [x for x in await _between(session, user, q, *_days(first, last))
               if before is None or (x[0], x[1].id) > before][:n + 1]
    else:
        async for o, e in _walk(session, user, q, until or _horizon(), before):
            out.append((o, e))
            if len(out) > n:
                break
    more, out = len(out) > n, out[:n]
    return {"items": [_occurrence(o, e) for o, e in out],
            "next": f"{int(out[-1][0].timestamp())}.{out[-1][1].id}" if more else None}


@router.get("/occurrences/{occ_id}")
async def occurrence_one(occ_id: str, user: User = Depends(get_current_user),
                         session: AsyncSession = Depends(db_dependency)):
    found = await occurrence_find(session, user, occ_id)
    if found is None:
        raise HTTPException(404, "no such occurrence")
    return _occurrence(*found)


async def occurrence_find(session: AsyncSession, user: User, occ_id: str):
    """(instant, event) when that event of this person occurs then, else None."""
    eid, _, ts = occ_id.partition(".")
    if not (eid.isdigit() and ts.isdigit()):
        return None
    e = await session.get(Event, int(eid))
    if e is None or e.owner_id != user.id or e.cancelled:
        return None
    at = datetime.fromtimestamp(int(ts), UTC)
    hit = lessons.expand(e, at, at + timedelta(seconds=1), await lessons.closings(session, user.id))
    return hit[0] if hit else None
