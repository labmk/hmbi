"""School closings and lessons (hmbi/lessons.py), and the weekday a document names (hmbi/llm.py)."""
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from icalendar import Calendar

from hmbi import lessons, llm, migrations
from hmbi.database import get_session
from hmbi.ical import export_user_calendar
from hmbi.models import Event
from tests.hmc import gateway
from tests.test_routing import _auth, rt  # noqa: F401
from tests.test_sync import _person, _walk

TZ = "Europe/Berlin"
WED, THU = datetime(2030, 12, 18, 7, tzinfo=UTC), datetime(2030, 12, 19, 7, tzinfo=UTC)   # 08:00 local
LO, HI = datetime(2030, 12, 17, tzinfo=UTC), datetime(2031, 1, 12, tzinfo=UTC)


def _lesson(start, hours=4, **kw):
    return Event(**{"title": "GU", "dtstart": start, "dtend": start + timedelta(hours=hours), "timezone": TZ,
                    "rrule": "FREQ=WEEKLY", "lesson": True, "all_day": False, "cancelled": False, **kw})


def _event(title, start, end=None, **kw):
    return Event(**{"title": title, "dtstart": start, "dtend": end, "timezone": TZ, "lesson": False,
                    "all_day": False, "cancelled": False, **kw})


def _days(e, *closers):
    return [(f"{o:%m-%d}", (shown.dtend - shown.dtstart).total_seconds() / 3600)
            for o, shown in lessons.expand(e, LO, HI, lessons.spans(closers))]


def test_an_early_end_cuts_the_lesson_running_and_takes_the_later_ones():
    end = _event("Unterrichtsschluss", WED + timedelta(hours=3))
    assert _days(_lesson(WED), end)[:2] == [("12-18", 3.0), ("12-25", 4.0)]
    assert _days(_lesson(WED + timedelta(hours=3)), end)[0][0] == "12-25"
    assert _days(_lesson(THU), end)[0] == ("12-19", 4.0)                  # that day only
    assert _days(_lesson(WED, lesson=False), end)[0] == ("12-18", 4.0)    # training stays


def test_a_closing_takes_every_lesson_in_its_span_and_its_removal_brings_them_back():
    first, last = datetime(2030, 12, 23, 23, tzinfo=UTC), datetime(2031, 1, 7, 23, tzinfo=UTC)
    typed = _event("Weihnachtsschließung", first, last, all_day=True)                # to 8 January, inclusive
    fed = _event("Weihnachtsschließung", first, last, all_day=True, uid="x@school")  # DTEND, the day after
    assert [d for d, _ in _days(_lesson(WED), typed)] == ["12-18"]
    assert [d for d, _ in _days(_lesson(WED), fed)] == ["12-18", "01-08"]
    assert len(_days(_lesson(WED))) == 4


@pytest.mark.parametrize("title,closes", [
    ("Weihnachtsferien", True), ("schulfrei", True), ("School closed", True), ("Каникулы", True),
    ("Hitzefrei", True), ("Letzter Tag vor den Weihnachtsferien", False), ("Eheschließung Anna", False),
    ("Schulfest", False), ("Buy new shoes", False)])
def test_which_titles_close(title, closes):
    assert (lessons.closing(_event(title, WED)) is not None) is closes


def test_the_category_closes_whatever_the_title_says():
    last = WED + timedelta(days=8)
    assert _days(_lesson(WED), _event("Tag vor dem Fest", WED, last, all_day=True, closing=True))[0][0] == "01-01"
    assert _days(_lesson(WED), _event("Lehrerausflug", WED, WED + timedelta(hours=4), closing=True))[0][0] == "12-25"


async def test_the_phone_the_web_and_the_feed_agree(rt):  # noqa: F811
    me = await _person("le-anna")
    day = (datetime.now(UTC) + timedelta(days=10)).replace(hour=8, minute=0, second=0, microsecond=0)
    async with get_session() as s:
        early, late = (_lesson(day + timedelta(hours=h), 2, owner_id=me, title=t, timezone="UTC")
                       for h, t in ((0, "Maths"), (2, "Art")))
        s.add_all([early, late])
        await s.commit()
        ids = early.id, late.id
    as_of, _ = await _walk(rt, "le-anna", limit=500)
    r = await rt.post("/api/hm/items/event", headers=_auth("le-anna"),
                      json={"title": "Unterrichtsschluss", "start": (day + timedelta(hours=1)).isoformat()})
    closer = r.json()["id"]
    at = [int((day + timedelta(hours=h)).timestamp()) for h in (0, 2)]
    as_of, changes = await _walk(rt, "le-anna", since=as_of, limit=500)
    got = {c["uri"].rsplit("/", 1)[1]: c for c in changes if "/occurrence/" in c["uri"]}
    assert got[f"{ids[1]}.{at[1]}"]["deleted"]
    assert datetime.fromisoformat(got[f"{ids[0]}.{at[0]}"]["item"]["end"]) == day + timedelta(hours=1)
    assert (await rt.get(f"/api/hm/items/occurrence/{ids[1]}.{at[1]}", headers=_auth("le-anna"))).status_code == 404
    async with get_session() as s:
        comps = [c for c in Calendar.from_ical(await export_user_calendar(s, me)).walk("VEVENT")]
    art, = (c for c in comps if c["summary"] == "Art")
    assert art["exdate"].dts[0].dt == day + timedelta(hours=2)
    changed, = (c for c in comps if c["summary"] == "Maths" and "recurrence-id" in c)
    assert changed["dtend"].dt == day + timedelta(hours=1) and "rrule" not in changed
    # the closing goes, the lessons return
    assert (await rt.delete(f"/api/hm/items/event/{closer}", headers=_auth("le-anna"))).status_code == 204
    _, changes = await _walk(rt, "le-anna", since=as_of, limit=500)
    assert f"{ids[1]}.{at[1]}" in {c["uri"].rsplit("/", 1)[1] for c in changes if not c.get("deleted")}


def test_a_timetable_accepted_before_is_marked():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE events (id INTEGER, owner_id INTEGER, source_ref TEXT, rrule TEXT, uid TEXT)")
    rows = [(n, 1, "plan.png", "FREQ=WEEKLY;BYDAY=MO", None) for n in range(5)]
    rows += [(9, 1, "club.pdf", "FREQ=WEEKLY", None), (10, 2, "plan.png", "FREQ=WEEKLY", None)]
    conn.executemany("INSERT INTO events VALUES (?,?,?,?,?)", rows)
    migrations._m18_lessons(conn)
    assert [r[0] for r in conn.execute("SELECT id FROM events WHERE lesson = 1")] == [0, 1, 2, 3, 4]


# Monday 2026-12-21, 22:00 in Berlin
MONDAY = datetime(2026, 12, 21, 21, tzinfo=UTC)


@pytest.mark.parametrize("text,item,start", [
    # what a small model did: Wednesday read as the 24th
    ("Am Mittwoch endet die Schule um 11:15", {"dtstart": "2026-12-24T11:15"}, "2026-12-23T11:15"),
    ("Schule aus", {"dtstart": "2026-12-24T11:15", "date_text": "Mittwoch"}, "2026-12-23T11:15"),
    ("Am Mittwoch um 11.15 Uhr", {"dtstart": "2026-12-24T11:15"}, "2026-12-23T11:15"),
    ("Montag Probe", {"dtstart": "2026-12-22T10:00"}, "2026-12-21T10:00"),
    ("Sonntag Probe", {"dtstart": "2026-12-21T10:00"}, "2026-12-27T10:00"),                    # never the past
    ("Mittwoch, 24.12.", {"dtstart": "2026-12-24T11:15"}, "2026-12-24T11:15"),                 # a printed date wins
    ("Mittwoch, 24. Dezember", {"dtstart": "2026-12-24T11:15"}, "2026-12-24T11:15"),
    ("Mittwoch oder Freitag", {"dtstart": "2026-12-24T11:15"}, "2026-12-24T11:15"),
    ("Jeden Mittwoch", {"dtstart": "2026-12-24T11:15", "rrule": "FREQ=WEEKLY"}, "2026-12-24T11:15"),
])
async def test_the_weekday_a_document_names_beats_the_models_date(text, item, start):
    gate = gateway(json.dumps({"items": [{"type": "event", "title": "Schule", "lesson": True, **item}]}))
    with patch("hmbi.llm.gateway", return_value=gate):
        found, = await llm.extract("ollama", text, tz=TZ, now=MONDAY)
    assert found["dtstart"] == start and "date_text" not in found and found["lesson"] is False
    assert "Wed 2026-12-23" in gate.calls[0]["input"]["system"]
