"""A photographed timetable becomes a weekly schedule (1.26.0): the picture
goes to a model that sees it, OCR missing is a refusal and not a 500, and the
schedule card's end date is stored as RFC 5545 wants it."""

import io
import json
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from PIL import Image
from sqlalchemy import select

from hmbi import llm
from tests.conftest import hold_policy, reset_policy
from tests.hmc import gateway
from hmbi.database import get_session
from hmbi.ingest import Unreadable, ingest_document, save_extracted_item, text_from_image
from hmbi.models import Event, SourceType, User
from hmbi.recurrence import BadRule, check_rrule, occurrences, until_utc

UTC = timezone.utc


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 20), "white").save(out, "PNG")
    return out.getvalue()


@pytest.fixture(autouse=True)
def _policy_reset():
    reset_policy()
    yield
    reset_policy()


async def _user(email: str) -> User:
    async with get_session() as s:
        u = (await s.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if u is None:
            u = User(username=email.split("@")[0].lower(), email=email,
                     display_name=email.split("@")[0], role="user")
            s.add(u)
            await s.commit()
            await s.refresh(u)
        return u


# ---- the end date -----------------------------------------------------------

def test_a_utc_until_is_understood():
    """Every other calendar sends UNTIL in UTC; up to 1.25 it was refused."""
    assert check_rrule("FREQ=WEEKLY;BYDAY=MO;UNTIL=20261130T225959Z")
    with pytest.raises(BadRule):
        check_rrule("FREQ=WEEKLY;UNTIL=nonsense")


def test_until_is_stored_as_utc_and_ends_on_the_local_day():
    rule = until_utc("FREQ=WEEKLY;BYDAY=MO;UNTIL=20261130T235959", "Europe/Berlin")
    assert rule == "FREQ=WEEKLY;BYDAY=MO;UNTIL=20261130T225959Z"
    start = datetime(2026, 11, 16, 7, 0, tzinfo=UTC)  # Monday 08:00 Berlin
    got = occurrences(start, "Europe/Berlin", rule, start, datetime(2027, 1, 1, tzinfo=UTC))
    assert [d.day for d in got] == [16, 23, 30]


# ---- reading the picture ----------------------------------------------------

def test_missing_tesseract_is_unreadable_not_a_crash():
    import pytesseract
    with patch.object(pytesseract, "image_to_string", side_effect=pytesseract.TesseractNotFoundError()):
        with pytest.raises(Unreadable):
            text_from_image(_png())


def test_a_hosted_backend_sees_the_picture_and_a_local_one_is_read_through_ocr():
    assert llm.sees_images("gemini") and llm.sees_images("openai") and not llm.sees_images("ollama")


@pytest.mark.asyncio
async def test_a_photo_goes_to_a_seeing_model_as_a_picture_not_ocr():
    u = await _user("timetable@example.com")
    hold_policy(hosted_llm_allowed=True)
    gate = gateway('{"items": [{"type": "event", "title": "Sport", "dtstart": "2026-11-17T08:00",'
                   ' "dtend": "2026-11-17T09:30", "rrule": "FREQ=WEEKLY;BYDAY=TU"}]}', model="openai/gpt-5-mini")
    with patch("hmbi.llm.gateway", return_value=gate), \
            patch("hmbi.ingest.text_from_image", side_effect=AssertionError("OCR ran")):
        async with get_session() as s:
            items = await ingest_document(s, u, "plan.png", _png(), "image/png",
                                          SourceType.UI, provider="openai")
    sent = gate.calls[0]["input"]
    assert len(sent["images"]) == 1 and sent["images"][0][:2] == b"\xff\xd8"   # the JPEG itself
    assert sent["prompt"] == llm.IMAGE_PROMPT
    assert items[0]["provider"] == "openai" and items[0]["extracted_by"] == "gpt-5-mini"
    assert items[0]["rrule"] == "FREQ=WEEKLY;BYDAY=TU"


@pytest.mark.asyncio
async def test_a_local_model_is_never_sent_a_picture():
    with pytest.raises(llm.LLMUnavailable):
        await llm.extract("ollama", "", image=(b"x", "image/jpeg"))


# ---- accepting a schedule row -----------------------------------------------

@pytest.mark.asyncio
async def test_accept_takes_the_schedule_rule(client):
    async with get_session() as s:
        p = await save_extracted_item(s, await _user("test@example.com"), {
            "type": "event", "title": "GU", "dtstart": "2026-11-16T08:00", "dtend": "2026-11-16T09:30",
            "timezone": "Europe/Berlin", "rrule": "FREQ=WEEKLY;BYDAY=MO"}, SourceType.UI, "plan.png")
        await s.commit()
        pid = p.id
    bad = await client.post(f"/api/proposals/{pid}/accept", json={"rrule": "FREQ=HOURLY"})
    assert bad.status_code == 422
    res = await client.post(f"/api/proposals/{pid}/accept", json={
        "dtstart": "2027-01-11T08:00", "dtend": "2027-01-11T09:30",
        "rrule": "FREQ=WEEKLY;BYDAY=MO;UNTIL=20270731T235959"})
    assert res.status_code == 200, res.text
    async with get_session() as s:
        ev = await s.get(Event, res.json()["event_id"])
    assert ev.rrule == "FREQ=WEEKLY;BYDAY=MO;UNTIL=20270731T215959Z"
    assert ev.human_edited is True


# ---- a transcribed grid -----------------------------------------------------

GRID = {"columns": ["Zeit", "Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag"], "rows": [
    ["8.00 -8.45", "GU", "Sport", "GU/D+", "GU", "GU"],
    ["8.45-9.30", "GU", "Sport", "GU", "WUG", "GU"],
    ["9.45-10.30", "Eth/Reli", "Chor", "GU", "GU", "GU"],
    ["10.30-11.15", "Eth/Reli", "GU", "GU", "GU", "GU"],
    ["11.30-12.15", "D+", "GU", "GU", "Chor", "GU"],
    ["12.15-13.00", "", "GU", "", "", ""]]}


def test_a_transcribed_timetable_becomes_weekly_lessons():
    """The operator's timetable as gpt-4.1-mini transcribed it (3 of 3 runs
    exact); reading it into events directly merged Thursday's GU across WUG
    and ended Friday at 13:00."""
    now = datetime(2026, 11, 15, 9, 0, tzinfo=UTC)  # a Sunday
    got = [(i["dtstart"], i["dtend"][11:], i["title"], i["rrule"][-2:])
           for i in llm.timetable_items(GRID, "Europe/Berlin", now)]
    assert got == [
        ("2026-11-16T08:00", "09:30", "GU", "MO"), ("2026-11-16T09:45", "11:15", "Eth/Reli", "MO"),
        ("2026-11-16T11:30", "12:15", "D+", "MO"),
        ("2026-11-17T08:00", "09:30", "Sport", "TU"), ("2026-11-17T09:45", "10:30", "Chor", "TU"),
        ("2026-11-17T10:30", "13:00", "GU", "TU"),
        ("2026-11-18T08:00", "08:45", "GU/D+", "WE"), ("2026-11-18T08:45", "12:15", "GU", "WE"),
        ("2026-11-19T08:00", "08:45", "GU", "TH"), ("2026-11-19T08:45", "09:30", "WUG", "TH"),
        ("2026-11-19T09:45", "11:15", "GU", "TH"), ("2026-11-19T11:30", "12:15", "Chor", "TH"),
        ("2026-11-20T08:00", "12:15", "GU", "FR")]


@pytest.mark.asyncio
async def test_extract_builds_the_schedule_from_a_timetable_answer():
    with patch("hmbi.llm.gateway", return_value=gateway(json.dumps({"timetable": GRID}), model="openai/m")):
        items = await llm.extract("openai", "", tz="Europe/Berlin",
                                  now=datetime(2026, 11, 15, tzinfo=UTC), image=(b"x", "image/jpeg"))
    assert len(items) == 13 and all(i["rrule"].startswith("FREQ=WEEKLY;BYDAY=") for i in items)
    assert items[0]["provider"] == "openai"


def test_a_table_without_weekdays_or_times_is_no_schedule():
    assert llm.timetable_items({"columns": ["Name", "Preis"], "rows": [["A", "1"]]},
                               "Europe/Berlin", datetime(2026, 11, 15, tzinfo=UTC)) == []
