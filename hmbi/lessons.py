"""What a school closing does to lessons (3.17.0).

A lesson is an `Event` with `lesson` set: every series read from a timetable, or one a person
ticked. A closing is an `Event` with `closing` set, or an ordinary one whose title says so
("Unterrichtsschluss" at 11:15, "Weihnachtsschließung" over two weeks). Lessons are fitted around closings when the calendar is
READ, never written: moving or deleting the closing brings the lessons back, and an accepted
timetable keeps the rule the school gave it.

- an early end (timed) covers the rest of that day; a closing covers its own span;
- a lesson that starts inside is not shown and does not remind; one already running ends there.

Every reader expands through `expand`, so the web, the phone, the displays, the feed and the
reminders agree. Titles are matched by words, not asked of a model: the answer is the same on
every read.
"""
import hashlib
import re
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi.models import Event
from hmbi.recurrence import occurrences
from hmbi.timeutil import as_utc, to_local, to_utc

Span = tuple[datetime, datetime]

_ENDS = re.compile(r"\b(unterrichts|schul)(schluss|ende)\b|\bhitzefrei\b|\bearly (dismissal|closing)\b"
                   r"|\bschool (ends|closes)\b|\bконец (уроков|занятий)\b", re.I)
_CLOSED = re.compile(r"(?<!ehe)schlie?(ß|ss)ung\b|\b\w+ferien\b|^\s*ferien\b|\b(schul|unterrichts)frei\b"
                     r"|\bschule (ist )?geschlossen\b|\bunterricht (entfällt|fällt aus)\b|\bunterrichtsausfall\b"
                     r"|\bschool (is )?(closed|holidays?)\b|\bканикулы\b|\bшкола закрыта\b|\bнет уроков\b", re.I)
# "Letzter Tag vor den Weihnachtsferien" names a holiday and is not one.
_AROUND = re.compile(r"\b(vor|nach|bis|before|after|until|до|перед|после)\b", re.I)


def _midnight(day, tz: str | None) -> datetime:
    return to_utc(datetime.combine(day, datetime.min.time()), tz)


def days(e: Event) -> int:
    """How many days an all-day event covers. Typed here the end is its last day; an imported one
    (with a uid) ends on the day after it, as iCalendar writes it."""
    start = to_local(e.dtstart, e.timezone).date()
    n = (to_local(e.dtend, e.timezone).date() - start).days + (0 if e.uid else 1) if e.dtend else 1
    return max(n, 1)


def closing(e: Event) -> Span | None:
    """The time this event takes away from lessons, or None when it is no closing."""
    title = e.title or ""
    if e.lesson or e.rrule or e.cancelled or not e.closing and _AROUND.search(title):
        return None
    start = as_utc(e.dtstart)
    first = to_local(start, e.timezone).date()
    next_day = _midnight(first + timedelta(days=1), e.timezone)
    if not e.closing and _ENDS.search(title):
        return None if e.all_day else (start, next_day)
    if e.closing or _CLOSED.search(title):
        if e.all_day:
            return start, _midnight(first + timedelta(days=days(e)), e.timezone)
        end = as_utc(e.dtend) if e.dtend else start
        return start, end if end > start else next_day
    return None


def spans(rows) -> list[Span]:
    return sorted(s for e in rows if (s := closing(e)))


async def closings(session: AsyncSession, owner_id: int) -> list[Span]:
    return spans((await session.execute(select(Event).where(
        Event.owner_id == owner_id, Event.cancelled.is_(False), Event.lesson.is_(False),
        Event.rrule.is_(None)))).scalars())


def digest(closed: list[Span]) -> str:
    return hashlib.sha256(repr([(a.timestamp(), b.timestamp()) for a, b in closed]).encode()).hexdigest()


class Cut:
    """An event as one occurrence of it shows: everything the row's, but the end."""

    def __init__(self, event: Event, dtend: datetime):
        self._event, self.dtend = event, dtend

    def __getattr__(self, name):
        return getattr(self._event, name)


def fit(occ: datetime, e: Event, closed: list[Span]):
    """The event as it shows at `occ`: itself, a `Cut`, or None when a closing takes it."""
    if not e.lesson:
        return e
    length = as_utc(e.dtend) - as_utc(e.dtstart) if e.dtend else timedelta(0)
    end = occ + length
    for a, b in closed:
        if a <= occ < b:
            return None
        if occ < a < end:
            end = a
    return e if end == occ + length else Cut(e, as_utc(e.dtstart) + (end - occ))


def expand(e: Event, lo: datetime, hi: datetime, closed: list[Span]) -> list[tuple]:
    """(start, event) for every occurrence shown that starts in [lo, hi)."""
    found = [(occ, fit(occ, e, closed)) for occ in
             occurrences(e.dtstart, e.timezone, e.rrule, lo, hi, e.exdates, e.rdates)]
    return [(occ, shown) for occ, shown in found if shown is not None]


def exceptions(e: Event, closed: list[Span]) -> tuple[list[datetime], list[tuple]]:
    """For a calendar file, which holds the series: the starts to leave out, and the
    (start, Cut) pairs that end early."""
    gone, cut = set(), {}
    length = as_utc(e.dtend) - as_utc(e.dtstart) if e.dtend else timedelta(0)
    for a, b in closed if e.lesson else ():
        for occ in occurrences(e.dtstart, e.timezone, e.rrule, a - length, b, e.exdates, e.rdates):
            shown = fit(occ, e, closed)
            if shown is None:
                gone.add(occ)
            elif shown is not e:
                cut[occ] = shown
    return sorted(gone), sorted(cut.items())
