"""Reminder engine (rewritten in 1.0.0): offsets, recurrence, the ledger.

Every test here would have failed on 0.5.1, where no direct reminder ever
fired and rules ignored their offset (review 2026-09-23).
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import delete, func, select

from hmbi import reminder
from hmbi.database import get_session
from hmbi.models import Event, Reminder, ReminderRule, ReminderSend, Task, TelegramChat, User
from hmbi.recurrence import BadRule, check_rrule, occurrences
from hmbi.reminder import BadOffset, parse_offset
from hmbi.timeutil import UTC, utcnow

BERLIN = "Europe/Berlin"


# --- offsets ---------------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    ("-P1D", timedelta(days=-1)),
    ("-PT2H", timedelta(hours=-2)),
    ("-P1DT2H30M", -timedelta(days=1, hours=2, minutes=30)),
    ("PT0M", timedelta(0)),
    ("P1W", timedelta(weeks=1)),
    ("+PT15M", timedelta(minutes=15)),
])
def test_offsets_parse(value, expected):
    assert parse_offset(value) == expected


@pytest.mark.parametrize("value", ["", "P", "-PT", "1D", "-P1Y", "-P200D", "tomorrow", "-P1DT"])
def test_bad_offsets_refused(value):
    with pytest.raises(BadOffset):
        parse_offset(value)


# --- recurrence --------------------------------------------------------------

def test_weekly_keeps_its_wall_clock_across_dst():
    """18:00 Berlin every Friday is 16:00 UTC in summer and 17:00 in winter."""
    start = datetime(2026, 10, 16, 16, 0, tzinfo=UTC)  # Fri 18:00 CEST
    occ = occurrences(start, BERLIN, "FREQ=WEEKLY", start, start + timedelta(days=15))
    assert [o.hour for o in occ] == [16, 16, 17]  # DST ends 25 Oct


def test_exdate_removes_one_occurrence():
    start = datetime(2026, 9, 7, 6, 0, tzinfo=UTC)
    ex = [(start + timedelta(days=7)).isoformat()]
    occ = occurrences(start, BERLIN, "FREQ=WEEKLY", start, start + timedelta(days=21), exdates=ex)
    assert len(occ) == 2


@pytest.mark.parametrize("rule", ["FREQ=SECONDLY", "FREQ=MINUTELY;INTERVAL=1", "FREQ=HOURLY", "BOGUS"])
def test_fast_or_bad_rules_refused(rule):
    with pytest.raises(BadRule):
        check_rrule(rule)


# --- the engine --------------------------------------------------------------

@pytest.fixture
async def owner():
    async with get_session() as s:
        u = (await s.execute(select(User).order_by(User.id))).scalars().first()
        await s.execute(delete(ReminderSend))
        await s.execute(delete(Reminder))
        await s.execute(delete(ReminderRule))
        await s.commit()
        return u


async def _event(owner, title, start, rrule=None):
    async with get_session() as s:
        e = Event(owner_id=owner.id, title=title, dtstart=start, timezone=BERLIN, rrule=rrule)
        s.add(e)
        await s.commit()
        await s.refresh(e)
        return e


async def _sends(**where):
    async with get_session() as s:
        q = select(ReminderSend)
        for k, v in where.items():
            q = q.where(getattr(ReminderSend, k) == v)
        return (await s.execute(q)).scalars().all()


async def test_direct_reminder_fires_once(owner):
    now = utcnow()
    ev = await _event(owner, "Dentist", now + timedelta(hours=2))
    async with get_session() as s:
        s.add(Reminder(owner_id=owner.id, event_id=ev.id, offset="-PT2H", channel="in_view"))
        await s.commit()
    await reminder.tick(now + timedelta(minutes=1))
    await reminder.tick(now + timedelta(minutes=2))
    sends = await _sends(event_id=ev.id)
    assert len(sends) == 1 and sends[0].status == "sent"
    assert "Dentist" in sends[0].message


async def test_not_before_its_time(owner):
    now = utcnow()
    ev = await _event(owner, "Later", now + timedelta(days=3))
    async with get_session() as s:
        s.add(Reminder(owner_id=owner.id, event_id=ev.id, offset="-P1D", channel="in_view"))
        await s.commit()
    await reminder.tick(now)
    assert await _sends(event_id=ev.id) == []


async def test_rule_uses_its_offset_and_matches_titles(owner):
    now = utcnow()
    hit = await _event(owner, "Sport club", now + timedelta(days=1, minutes=-1))
    miss = await _event(owner, "Piano", now + timedelta(days=1, minutes=-1))
    async with get_session() as s:
        s.add(ReminderRule(owner_id=owner.id, name="sport", offset="-P1D", channel="in_view",
                           match_criteria={"type": "event", "title_contains": "sport"}))
        await s.commit()
    await reminder.tick(now)
    await reminder.tick(now + timedelta(minutes=1))
    assert len(await _sends(event_id=hit.id)) == 1
    assert await _sends(event_id=miss.id) == []


async def test_recurring_event_fires_per_occurrence(owner):
    first = utcnow().replace(second=0, microsecond=0) - timedelta(days=7) + timedelta(minutes=30)
    ev = await _event(owner, "Training", first, rrule="FREQ=WEEKLY")
    # The occurrence keeps its Berlin wall clock, so in a week that crosses a
    # DST switch it is an hour off first + 7 days in UTC: tick half an hour
    # before the real one. Ticking at a fixed offset failed on 2026-10-25.
    occ = occurrences(first, BERLIN, "FREQ=WEEKLY", first + timedelta(days=1), first + timedelta(days=8))[0]
    now = occ - timedelta(minutes=30)
    async with get_session() as s:
        s.add(Reminder(owner_id=owner.id, event_id=ev.id, offset="-PT1H", channel="in_view"))
        await s.commit()
    await reminder.tick(now)
    sends = await _sends(event_id=ev.id)
    assert len(sends) == 1
    assert sends[0].occurrence_at == occ


async def test_catches_up_after_downtime_but_not_ancient_history(owner):
    now = utcnow()
    soon = await _event(owner, "Soon", now + timedelta(hours=1))
    gone = await _event(owner, "Gone", now - timedelta(hours=3))
    async with get_session() as s:
        # fired 3h ago while the pod was down: still caught up
        s.add(Reminder(owner_id=owner.id, event_id=soon.id, offset="-PT4H", channel="in_view"))
        # the event itself is over: nothing to remind about
        s.add(Reminder(owner_id=owner.id, event_id=gone.id, offset="-PT1H", channel="in_view"))
        await s.commit()
    await reminder.tick(now)
    assert len(await _sends(event_id=soon.id)) == 1
    assert await _sends(event_id=gone.id) == []


async def test_telegram_failure_is_retried_not_marked_sent(owner):
    now = utcnow()
    async with get_session() as s:       # a household chat that concerns this person
        s.add(TelegramChat(chat_id="4242", name="Family", state="approved",
                           concerns=[owner.hmc_sub or owner.username]))
        await s.commit()
    ev = await _event(owner, "a <b> & c", now + timedelta(minutes=30))
    async with get_session() as s:
        s.add(Reminder(owner_id=owner.id, event_id=ev.id, offset="-PT30M", channel="telegram"))
        await s.commit()
    boom = AsyncMock(side_effect=RuntimeError("Bad Request"))
    with patch("hmbi.telegram.send_reminder", boom):
        await reminder.tick(now + timedelta(seconds=30))
    [send] = await _sends(event_id=ev.id)
    assert send.status == "pending" and send.attempts == 1 and "Bad Request" in send.last_error
    ok = AsyncMock()
    with patch("hmbi.telegram.send_reminder", ok):
        await reminder.tick(now + timedelta(minutes=10))
    [send] = await _sends(event_id=ev.id)
    assert send.status == "sent"
    # plain text, the title unescaped and whole
    assert ok.await_args.args == ("4242", send.message) and "a <b> & c" in send.message
    async with get_session() as s:
        await s.execute(delete(TelegramChat))
        await s.commit()


async def test_a_reminder_goes_to_every_chat_that_concerns_its_owner_and_to_no_other(owner):
    now = utcnow()
    me = owner.hmc_sub or owner.username
    async with get_session() as s:
        s.add_all([TelegramChat(chat_id="1", name="Mine", state="approved", concerns=[me.upper()]),
                   TelegramChat(chat_id="2", name="Both", state="approved", concerns=["someone", me]),
                   TelegramChat(chat_id="3", name="Not me", state="approved", concerns=["someone"]),
                   TelegramChat(chat_id="4", name="Waiting", state="waiting", concerns=[me])])
        await s.commit()
    ev = await _event(owner, "Dentist", now + timedelta(minutes=30))
    async with get_session() as s:
        s.add(Reminder(owner_id=owner.id, event_id=ev.id, offset="-PT30M", channel="telegram"))
        await s.commit()
    ok = AsyncMock()
    with patch("hmbi.telegram.send_reminder", ok):
        await reminder.tick(now + timedelta(seconds=30))
    assert sorted(c.args[0] for c in ok.await_args_list) == ["1", "2"]
    async with get_session() as s:
        await s.execute(delete(TelegramChat))
        await s.commit()


async def test_a_reminder_with_no_chat_that_concerns_its_owner_is_kept_and_says_why(owner):
    now = utcnow()
    ev = await _event(owner, "Dentist", now + timedelta(minutes=30))
    async with get_session() as s:
        s.add(Reminder(owner_id=owner.id, event_id=ev.id, offset="-PT30M", channel="telegram"))
        await s.commit()
    await reminder.tick(now + timedelta(seconds=30))
    [send] = await _sends(event_id=ev.id)
    assert send.status == "pending" and "no approved Telegram chat" in send.last_error


async def test_deleting_an_event_deletes_its_reminders(owner):
    """Foreign keys are enforced since 1.0.0; the cascade was decorative."""
    ev = await _event(owner, "Temp", utcnow() + timedelta(days=5))
    async with get_session() as s:
        s.add(Reminder(owner_id=owner.id, event_id=ev.id, offset="-P1D", channel="in_view"))
        await s.commit()
        await s.delete(await s.get(Event, ev.id))
        await s.commit()
        n = await s.scalar(select(func.count()).select_from(Reminder).where(Reminder.event_id == ev.id))
    assert n == 0


# --- the API -------------------------------------------------------------------

async def test_api_validates_offset_channel_and_rrule(client):
    r = await client.post("/api/events", json={
        "title": "x", "dtstart": "2026-10-01T18:00", "rrule": "FREQ=SECONDLY"})
    assert r.status_code == 422
    r = await client.post("/api/events", json={"title": "x", "dtstart": "2026-10-01T18:00"})
    ev = r.json()
    for bad in ({"offset": "soon", "channel": "in_view"}, {"offset": "-P1D", "channel": "email"}):
        r = await client.post("/api/reminders", json={"event_id": ev["id"], **bad})
        assert r.status_code == 422, bad
    r = await client.post("/api/reminder-rules", json={
        "name": "n", "offset": "-P1D", "channel": "telegram", "evaluation_rrule": "FREQ=SECONDLY"})
    assert r.status_code == 201  # the old field is ignored, not stored


async def test_local_time_is_stored_as_the_right_instant(client):
    r = await client.post("/api/events", json={
        "title": "Zoned", "dtstart": "2026-07-01T18:00", "timezone": BERLIN})
    ev = r.json()
    assert ev["dtstart"].startswith("2026-07-01T16:00")  # CEST = UTC+2
    assert ev["start_local"] == "2026-07-01T18:00:00"


async def test_exdates_on_create_do_not_500(client):
    r = await client.post("/api/events", json={
        "title": "Weekly", "dtstart": "2026-10-02T18:00", "rrule": "FREQ=WEEKLY",
        "exdates": ["2026-10-09T18:00"]})
    assert r.status_code == 201


async def test_due_list_and_dismiss(client, owner):
    now = utcnow()
    ev = await _event(owner, "Shown", now + timedelta(minutes=20))
    async with get_session() as s:
        s.add(Reminder(owner_id=owner.id, event_id=ev.id, offset="-PT30M", channel="in_view"))
        await s.commit()
    await reminder.tick(now)
    body = (await client.get("/api/reminders/due")).json()
    fired = [f for f in body["fired"] if f["event_id"] == ev.id]
    assert len(fired) == 1
    assert (await client.post(f"/api/reminders/sends/{fired[0]['id']}/dismiss")).status_code == 200
    body = (await client.get("/api/reminders/due")).json()
    assert not [f for f in body["fired"] if f["event_id"] == ev.id]


async def test_occurrences_endpoint_expands(client):
    await client.post("/api/events", json={
        "title": "Choir", "dtstart": "2026-11-02T19:00", "rrule": "FREQ=WEEKLY"})
    r = await client.get("/api/occurrences", params={"from": "2026-11-01T00:00", "to": "2026-11-30T00:00"})
    assert [o["start_local"][11:16] for o in r.json() if o["title"] == "Choir"] == ["19:00"] * 4
    assert all(o["recurring"] and o["last_day"] is None for o in r.json() if o["title"] == "Choir")


async def test_an_all_day_occurrence_names_its_last_day(client):
    """The calendar draws it as a band to that day; a typed end is the day itself."""
    await client.post("/api/events", json={
        "title": "Trip", "dtstart": "2026-11-03T00:00", "dtend": "2026-11-05T00:00", "all_day": True})
    r = await client.get("/api/occurrences", params={"from": "2026-11-01T00:00", "to": "2026-11-30T00:00"})
    trip = next(o for o in r.json() if o["title"] == "Trip")
    assert (trip["start_local"][:10], trip["last_day"], trip["recurring"]) == ("2026-11-03", "2026-11-05", False)
