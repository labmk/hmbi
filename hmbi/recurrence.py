"""Occurrences of a recurring item, expanded as a wall clock in its own zone.

A weekly 18:00 training is 18:00 in winter and in summer. Expanding the RRULE
on UTC instants would move it by an hour at every DST change, so the rule runs
on the naive local time and each occurrence is then placed in the zone.

Only DAILY and slower are accepted: SECONDLY over a month is 2.6 million
occurrences, and the reminder engine used to iterate exactly that on every
tick (review 2026-09-23, 9.9 s per tick after 30 days).
"""

import re
from datetime import datetime, timedelta
from typing import Iterable

from dateutil.rrule import rrulestr

from hmbi.timeutil import UTC, as_utc, zone

ALLOWED_FREQ = {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
MAX_OCCURRENCES = 500


class BadRule(ValueError):
    pass


def check_rrule(rule: str | None) -> str | None:
    """Normalise and validate an RRULE value; None/"" means not recurring."""
    if not rule:
        return None
    rule = rule.strip()
    if rule.upper().startswith("RRULE:"):
        rule = rule[6:]
    if len(rule) > 500:
        raise BadRule("recurrence rule too long")
    parts = {}
    for p in rule.split(";"):
        if "=" not in p:
            raise BadRule("recurrence rule is not KEY=VALUE;…")
        k, v = p.split("=", 1)
        parts[k.strip().upper()] = v.strip().upper()
    if parts.get("FREQ") not in ALLOWED_FREQ:
        raise BadRule("recurrence must be daily, weekly, monthly or yearly")
    try:
        rrulestr(_naive_until(rule), dtstart=datetime(2000, 1, 1))
    except (ValueError, TypeError) as e:
        raise BadRule(f"recurrence rule not understood: {e}") from None
    return rule


_UNTIL = re.compile(r"UNTIL=(\d{8}T\d{6})(Z?)", re.I)


def _naive_until(rule: str, z=None) -> str:
    """The rule with a UTC UNTIL as a wall clock in `z` (or just unmarked).
    RFC 5545 requires UNTIL in UTC when DTSTART has a zone, and every other
    calendar sends it that way; dateutil refuses a UTC UNTIL against the naive
    local start this module expands on, so up to 1.25 such a rule was refused
    as "not understood"."""
    def local(m):
        if not m.group(2):
            return m.group(0)
        if z is None:
            return f"UNTIL={m.group(1)}"
        at = datetime.strptime(m.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
        return "UNTIL=" + at.astimezone(z).strftime("%Y%m%dT%H%M%S")
    return _UNTIL.sub(local, rule)


def until_utc(rule: str | None, tz: str | None) -> str | None:
    """A wall-clock UNTIL (the review form's "until 31.07.") as UTC, which is
    how the rule is stored and exported (RFC 5545 3.3.10)."""
    if not rule:
        return rule
    z = zone(tz)
    def utc(m):
        if m.group(2):
            return m.group(0)
        at = datetime.strptime(m.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=z)
        return "UNTIL=" + at.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return _UNTIL.sub(utc, rule)


def _instants(values: Iterable | None) -> set[datetime]:
    out = set()
    for v in values or ():
        try:
            dt = v if isinstance(v, datetime) else datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except ValueError:
            continue
        out.add(as_utc(dt))
    return out


def next_after(start: datetime, tz: str | None, rule: str | None, after: datetime,
               exdates: Iterable | None = None) -> tuple[datetime | None, str | None]:
    """(the first occurrence later than `after`, the rule from there on): a repeating task moves on
    to it when it is done. (None, rule) once the rule has ended or was never understood. A COUNT is
    counted from the start, so the ones gone by are taken off it."""
    z = zone(tz)
    try:
        rule = check_rrule(rule)
        r = rrulestr(_naive_until(rule, z), dtstart=as_utc(start).astimezone(z).replace(tzinfo=None)) if rule else None
    except (BadRule, ValueError, TypeError):
        r = None
    if r is None:
        return None, rule
    skipped, gone = _instants(exdates), 0
    for occ in r:
        at = occ.replace(tzinfo=z).astimezone(UTC)
        if at > as_utc(after) and at not in skipped:
            return at, _COUNT.sub(lambda m: f"COUNT={int(m.group(1)) - gone}", rule)
        gone += 1
    return None, rule


_COUNT = re.compile(r"COUNT=(\d+)", re.I)


def occurrences(dtstart: datetime, tz: str | None, rule: str | None,
                start: datetime, end: datetime,
                exdates: Iterable | None = None, rdates: Iterable | None = None) -> list[datetime]:
    """UTC starts of every occurrence in [start, end). A non-recurring item has
    one occurrence, its own start. Exdates are matched as instants."""
    dtstart, start, end = as_utc(dtstart), as_utc(start), as_utc(end)
    excluded = _instants(exdates)
    found: set[datetime] = set()
    if not rule:
        if start <= dtstart < end:
            found.add(dtstart)
    else:
        z = zone(tz)
        local_start = dtstart.astimezone(z).replace(tzinfo=None)
        try:
            r = rrulestr(_naive_until(check_rrule(rule), z), dtstart=local_start)
        except BadRule:
            r = None
        if r is None:
            if start <= dtstart < end:
                found.add(dtstart)
        else:
            # A day of margin on each side: the window is in UTC, the rule in
            # local time, and the two differ by up to 14 hours.
            lo = start.astimezone(z).replace(tzinfo=None) - timedelta(days=1)
            hi = end.astimezone(z).replace(tzinfo=None) + timedelta(days=1)
            for n, occ in enumerate(r.xafter(lo, inc=True)):
                if occ > hi or n >= MAX_OCCURRENCES:
                    break
                inst = occ.replace(tzinfo=z).astimezone(UTC)
                if start <= inst < end:
                    found.add(inst)
    for extra in _instants(rdates):
        if start <= extra < end:
            found.add(extra)
    return sorted(found - excluded)
