"""Widgets (contract 2.29, vendor/hmkit/contract/spec.md §11 `widgets`): the calendar's cards for
HMC's feed. Both `personal`, each left out when it has nothing to say:

- `today`, a `stat`: how many of the person's occurrences fall on today in the household's zone,
  the next one still to come as its note.
- `next-events`, a `list`: the next five occurrences from now, within `AHEAD`. Its role is
  `agenda`, so a phone's Today widget finds it; the count has none and is not offered there.

Occurrences are calendar.py's: recurring events expanded in their own zone, cancelled ones out.
The GET changes nothing.
"""
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi import documents, lessons
from hmbi.api.calendar import _events, _expand
from hmbi.api.views import _both
from hmbi.auth import get_current_user
from hmbi.config import settings
from hmbi.database import db_dependency
from hmbi.models import Event, User
from hmbi.timeutil import to_local

router = APIRouter(prefix="/api/hm", tags=["widgets"])

AHEAD = timedelta(days=60)
ROWS = 5
UNIT = _both("today", "сегодня")
ALL_DAY = _both("all day", "весь день")


def _lang(request: Request, user: User) -> str:
    asked = (request.headers.get("accept-language") or "").split(",")[0].split(";")[0].split("-")[0]
    return asked if asked in UNIT else (user.language if user.language in UNIT else "en")


def _when(occ: datetime, e: Event, lang: str) -> str:
    local = to_local(occ, e.timezone)
    return f"{local:%d.%m} " + (ALL_DAY[lang] if e.all_day else f"{local:%H:%M}")


def _row(occ: datetime, e: Event, lang: str) -> dict:
    sub = " · ".join(p for p in (_when(occ, e, lang), e.location) if p)
    return {"text": (e.title or "")[:80], "sub": sub[:80],
            "at": to_local(occ, e.timezone).isoformat(), "uri": documents.hm_uri("event", e.id)}


def cards(found: list[tuple[datetime, Event]], now: datetime, lang: str) -> dict:
    """The two cards from the occurrences between the start of today and `now + AHEAD`."""
    today = to_local(now, settings.tz).date()
    on_today = {(o, e.id) for o, e in found if to_local(o, settings.tz).date() == today}
    coming = sorted(((o, e) for o, e in found if o >= now or (e.all_day and (o, e.id) in on_today)),
                    key=lambda x: (x[0], x[1].id))
    out = []
    if on_today:
        nxt = next(((o, e) for o, e in coming if (o, e.id) in on_today), None)
        data = {"value": str(len(on_today)), "unit": UNIT[lang]}
        if nxt:
            data["note"] = f"{_when(*nxt, lang)} {nxt[1].title or ''}".strip()[:80]
        out.append({"id": "today", "title": _both("Today", "Сегодня"), "template": "stat",
                    "data": data, "sensitivity": "personal", "refresh": 900})
    if coming:
        out.append({"id": "next-events", "role": "agenda", "title": _both("Next events", "Ближайшие события"),
                    "template": "list", "data": {"rows": [_row(o, e, lang) for o, e in coming[:ROWS]]},
                    "sensitivity": "personal", "refresh": 900})
    return {"cards": out}


@router.get("/widgets")
async def widgets(request: Request, user: User = Depends(get_current_user),
                  session: AsyncSession = Depends(db_dependency)):
    now = datetime.now(UTC)
    start = to_local(now, settings.tz).replace(hour=0, minute=0, second=0, microsecond=0)
    found = _expand(await _events(session, user, ""), start.astimezone(UTC), now + AHEAD,
                    await lessons.closings(session, user.id))
    return cards(found, now, _lang(request, user))
