"""The body of a §13 form action (hmbi/api/views.py): the form's keys only, each of its input's
type, and what an event's `repeat` and all-day `end` mean in the row. Its own module so the router
stays small."""
import re
from datetime import datetime, time, timedelta

from fastapi import HTTPException, Request

from hmbi import lessons
from hmbi.timeutil import to_local, to_utc

# The web's choices (web/src/components/RepeatPicker.vue): six everyday answers; any other stored
# rule is `custom` and is given as it stands in `rule`, so none is lost or rewritten unasked.
REPEATS = {"never": None, "daily": "FREQ=DAILY", "weekly": "FREQ=WEEKLY",
           "biweekly": "FREQ=WEEKLY;INTERVAL=2", "monthly": "FREQ=MONTHLY", "yearly": "FREQ=YEARLY"}
CUSTOM = "custom"
REPEAT_CHOICES = [*REPEATS, CUSTOM]


def repeat(rrule: str | None) -> str:
    rule = (rrule or "").strip().upper().removeprefix("RRULE:") or None
    return next((word for word, r in REPEATS.items() if r == rule), CUSTOM)


def new_rule(body: dict, rrule: str | None = None) -> str | None:
    """The rule an answered form asks for. A choice that is already the row's leaves its rule as it
    is; `rule` counts only with `custom`, so one still filled in beside another choice is no error."""
    choice = body.get("repeat") or (CUSTOM if body.get("rule") else repeat(rrule))
    if choice != CUSTOM:
        return rrule if choice == repeat(rrule) else REPEATS[choice]
    rule = body["rule"] if "rule" in body else rrule if repeat(rrule) == CUSTOM else None
    if not (rule or "").strip():
        raise HTTPException(400, "rule: required for a custom repeat")
    return rule


def day_end(end: datetime, start: datetime, tz: str, imported: bool) -> str:
    """An all-day event's end as the row keeps it, from the end's date in the event's zone, which is
    its last day whatever the time: an imported row keeps the day after (`lessons.days`)."""
    last = to_local(end, tz).date()
    if last < to_local(start, tz).date():
        raise HTTPException(400, "an event cannot end before it starts")
    if imported:
        return datetime.combine(last + timedelta(days=1), time()).isoformat()
    return datetime.combine(last, time(23, 59, 59)).isoformat()


def turned_all_day(start: datetime, end: datetime, tz: str, imported: bool) -> str:
    """The end of a timed event that becomes all-day: it covers the days it touched, midnight
    excluded. The typed times are kept where they already say so, so switching back restores them."""
    touched = max(start, end - timedelta(microseconds=1))
    if not imported and to_local(touched, tz).date() == to_local(end, tz).date():
        return to_local(end, tz).replace(tzinfo=None).isoformat()
    return day_end(touched, start, tz, imported)


def skipped(given: str | None, now: list[str]) -> list[str]:
    """The form's dates to skip, a day in a line (or by commas), as `items._parse_list` takes them.
    A day already skipped at another time than the series' own keeps that time."""
    kept = {d[:10]: d for d in now}
    out = [x for x in re.split(r"[\s,;]+", given or "") if x]
    for d in out:
        try:
            datetime.fromisoformat(d)
        except ValueError:
            raise HTTPException(400, f"skipped: not a date: {d[:40]}")
    return sorted({kept.get(d, d) for d in out})


def moved(dates: list | None, was: datetime, now: datetime, tz: str) -> list | None:
    """Skipped and extra dates follow a series whose start moves: they are matched as exact starts,
    so a lesson skipped once would come back at the new time."""
    by = to_local(now, tz).replace(tzinfo=None) - to_local(was, tz).replace(tzinfo=None)
    if not dates or not by:
        return dates
    return [(to_local(to_utc(datetime.fromisoformat(d), tz), tz).replace(tzinfo=None) + by).isoformat()
            for d in dates]


async def form_body(request: Request, form: list, required: tuple = ()) -> dict:
    """The form's keys only, each of its input's type (§13); a datetime is RFC 3339 with
    an offset (1.16), which the page's own parse reads in the row's zone."""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "a JSON object expected")
    types = {x["key"]: x["type"] for x in form}
    choices = {x["key"]: x["choices"] for x in form if x["type"] == "enum"}
    if not isinstance(body, dict) or not body or set(body) - set(types):
        raise HTTPException(400, "only " + ", ".join(sorted(types)))
    for k in required:
        if body.get(k) in (None, ""):
            raise HTTPException(400, f"{k}: required")
    for k, v in body.items():
        # null clears a text or an end; the title, the start, a yes or no and a choice take their
        # own type only.
        if v is None and k not in ("title", "start") and types[k] not in ("bool", "enum"):
            continue
        if not isinstance(v, bool if types[k] == "bool" else str):
            raise HTTPException(400, f"{k}: a {types[k]}")
        if k in choices and v not in choices[k]:
            raise HTTPException(400, f"{k}: one of " + ", ".join(choices[k]))
        if types[k] == "datetime":
            try:
                aware = datetime.fromisoformat(v.replace("Z", "+00:00")).tzinfo is not None
            except ValueError:
                aware = False
            if not aware:
                raise HTTPException(400, f"{k}: RFC 3339 with an offset")
    return body
