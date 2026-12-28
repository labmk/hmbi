"""Rework stage B (1.1.0): zone-aware ingest, UID dedupe, CalDAV, LLM errors,
the job-based folder watch, one-shot accept, the wall export, snapshots."""

import asyncio
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select

from unittest.mock import patch

from hmbi import caldav, hmai, ical, llm
from hmbi.database import get_session
from hmbi.models import Event, Proposal, SourceConfig, SourceType, Task, User
from hmbi.timeutil import utcnow

UTC = timezone.utc

VCAL = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
{body}
END:VCALENDAR
"""


def cal(*events: str) -> bytes:
    return VCAL.format(body="\n".join(events)).encode()


def vevent(uid: str, start: str, *extra: str) -> str:
    return "\n".join(["BEGIN:VEVENT", f"UID:{uid}", f"DTSTART{start}", "SUMMARY:" + uid, *extra, "END:VEVENT"])


async def _user() -> User:
    async with get_session() as s:
        return (await s.execute(select(User).where(User.email == "test@example.com"))).scalar_one()


async def _wipe():
    async with get_session() as s:
        for m in (Proposal, Event, Task, SourceConfig):
            await s.execute(delete(m))
        await s.commit()


@pytest.fixture(autouse=True)
async def _clean():
    # Before as well as after: the database lives for the session, and under
    # `-n auto` a test from another file can run on this worker first and leave
    # its events behind, so a count here read 2 where it meant 1 (CI of 1.24.7).
    await _wipe()
    yield
    await _wipe()


# ---------------------------------------------------------------- iCal reading

def test_tzid_is_read_and_kept():
    items, skipped = ical.parse(cal(vevent("a", ";TZID=America/New_York:20261001T180000")))
    f = items[0].fields
    assert skipped == 0
    assert f["timezone"] == "America/New_York"
    assert f["dtstart"] == datetime(2026, 10, 1, 22, 0, tzinfo=UTC)


def test_windows_tzid_maps_to_iana():
    items, _ = ical.parse(cal(vevent("a", ";TZID=W. Europe Standard Time:20261001T180000")))
    assert items[0].fields["timezone"] == "Europe/Berlin"
    assert items[0].fields["dtstart"] == datetime(2026, 10, 1, 16, 0, tzinfo=UTC)


def test_floating_time_is_the_owners_wall_clock():
    items, _ = ical.parse(cal(vevent("a", ":20261001T180000")), default_tz="Europe/Berlin")
    assert items[0].fields["dtstart"] == datetime(2026, 10, 1, 16, 0, tzinfo=UTC)


def test_date_is_local_midnight_and_all_day():
    items, _ = ical.parse(cal(vevent("a", ";VALUE=DATE:20261001")), default_tz="Europe/Berlin")
    f = items[0].fields
    assert f["all_day"] is True
    assert f["dtstart"] == datetime(2026, 9, 30, 22, 0, tzinfo=UTC)


def test_duration_gives_an_end():
    items, _ = ical.parse(cal(vevent("a", ":20261001T180000Z", "DURATION:PT90M")))
    assert items[0].fields["dtend"] - items[0].fields["dtstart"] == timedelta(minutes=90)


def test_hourly_rule_is_skipped_not_imported():
    items, skipped = ical.parse(cal(vevent("a", ":20261001T180000Z", "RRULE:FREQ=HOURLY")))
    assert items == [] and skipped == 1


def test_override_becomes_its_own_item_and_an_exdate():
    data = cal(
        vevent("s", ";TZID=Europe/Berlin:20261001T180000", "RRULE:FREQ=WEEKLY;COUNT=4"),
        vevent("s", ";TZID=Europe/Berlin:20261008T190000", "RECURRENCE-ID;TZID=Europe/Berlin:20261008T180000"),
    )
    items, _ = ical.parse(data)
    master = next(i for i in items if i.recurrence_id is None)
    override = next(i for i in items if i.recurrence_id is not None)
    assert override.recurrence_id == datetime(2026, 10, 8, 16, 0, tzinfo=UTC)
    assert master.fields["exdates"] == [override.recurrence_id.isoformat()]


def test_not_a_calendar():
    with pytest.raises(ical.BadCalendar):
        ical.parse(b"hello")


# ---------------------------------------------------------------- import / export

async def test_import_twice_updates_instead_of_doubling(client):
    data = cal(vevent("dup-1", ":20261001T180000Z"), vevent("dup-2", ":20261002T180000Z"))
    r1 = await client.post("/api/ical/import", files={"file": ("a.ics", data, "text/calendar")})
    r2 = await client.post("/api/ical/import", files={"file": ("a.ics", data, "text/calendar")})
    assert r1.json()["created"] == 2
    assert r2.json() == {"created": 0, "updated": 2, "kept": 0, "skipped": 0}
    async with get_session() as s:
        assert await s.scalar(select(func.count()).select_from(Event)) == 2


async def test_import_keeps_a_row_a_person_edited(client):
    data = cal(vevent("ed-1", ":20261001T180000Z"))
    await client.post("/api/ical/import", files={"file": ("a.ics", data, "text/calendar")})
    async with get_session() as s:
        e = (await s.execute(select(Event))).scalar_one()
        e.title, e.human_edited = "mine", True
        await s.commit()
    r = await client.post("/api/ical/import", files={"file": ("a.ics", data, "text/calendar")})
    assert r.json()["kept"] == 1
    async with get_session() as s:
        assert (await s.execute(select(Event))).scalar_one().title == "mine"


async def test_export_then_import_adds_no_copy(client):
    res = await client.post("/api/events", json={"title": "Dentist", "dtstart": "2026-10-01T09:00",
                                                 "timezone": "Europe/Berlin"})
    assert res.status_code == 201
    exported = (await client.get("/api/ical/export")).content
    assert b"TZID=Europe/Berlin" in exported and b"BEGIN:VTIMEZONE" in exported
    r = await client.post("/api/ical/import", files={"file": ("x.ics", exported, "text/calendar")})
    assert r.json()["created"] == 0
    async with get_session() as s:
        assert await s.scalar(select(func.count()).select_from(Event)) == 1


async def test_bad_file_is_422(client):
    r = await client.post("/api/ical/import", files={"file": ("a.ics", b"nope", "text/calendar")})
    assert r.status_code == 422


# ---------------------------------------------------------------- review

async def test_ics_proposal_carries_wall_clock_and_zone():
    user = await _user()
    async with get_session() as s:
        items = await ical.queue_calendar_for_review(
            s, cal(vevent("p", ";TZID=Europe/Berlin:20261001T180000")), user, SourceType.UI, "a.ics")
        await s.commit()
    assert items[0]["dtstart"] == "2026-10-01T18:00"
    assert items[0]["timezone"] == "Europe/Berlin"


async def _proposal(item: dict, kind: str = "event") -> int:
    user = await _user()
    async with get_session() as s:
        p = Proposal(owner_id=user.id, kind=kind, status="pending", item=item,
                     provider="ollama", source_type=SourceType.UI)
        s.add(p)
        await s.commit()
        return p.id


async def test_accept_reads_the_form_as_local_time(client):
    pid = await _proposal({"title": "Training", "dtstart": "2026-10-01T18:00", "timezone": "Europe/Berlin"})
    r = await client.post(f"/api/proposals/{pid}/accept",
                          json={"dtstart": "2026-10-01T18:30", "timezone": "Europe/Berlin"})
    assert r.status_code == 200
    async with get_session() as s:
        e = (await s.execute(select(Event))).scalar_one()
    assert e.dtstart == datetime(2026, 10, 1, 16, 30, tzinfo=UTC)
    assert e.timezone == "Europe/Berlin" and e.human_edited


async def test_double_tap_creates_one_event(client):
    pid = await _proposal({"title": "Once", "dtstart": "2026-10-01T18:00", "timezone": "Europe/Berlin"})
    a, b = await asyncio.gather(client.post(f"/api/proposals/{pid}/accept"),
                                client.post(f"/api/proposals/{pid}/accept"))
    assert sorted([a.status_code, b.status_code]) == [200, 409]
    async with get_session() as s:
        assert await s.scalar(select(func.count()).select_from(Event)) == 1


async def test_reject_after_accept_is_409(client):
    pid = await _proposal({"title": "X", "dtstart": "2026-10-01T18:00", "timezone": "UTC"})
    assert (await client.post(f"/api/proposals/{pid}/accept")).status_code == 200
    assert (await client.post(f"/api/proposals/{pid}/reject")).status_code == 409


# ---------------------------------------------------------------- LLM

def test_unwrap_every_shape():
    item = {"type": "event", "title": "a", "dtstart": "2026-10-01T18:00"}
    assert llm.unwrap('[{"type":"event","title":"a"}]') == [{"type": "event", "title": "a"}]
    assert llm.unwrap('{"items": [1]}') == [1]
    assert llm.unwrap('{"events": [2]}') == [2]
    assert llm.unwrap('{"type":"event","title":"a"}') == [{"type": "event", "title": "a"}]
    assert llm.unwrap('```json\n{"items": []}\n```') == []
    assert len(llm.validate([item], "Europe/Berlin")) == 1
    with pytest.raises(llm.LLMUnavailable):
        llm.unwrap("Sorry, I cannot")


def test_one_bad_item_drops_only_itself():
    got = llm.validate([
        {"type": "event", "title": "ok", "dtstart": "2026-10-01T18:00", "timezone": "Mars/Base"},
        {"type": "event", "title": "no start"},
        {"type": "meeting", "title": "bad type", "dtstart": "2026-10-01T18:00"},
        {"type": "task", "title": "homework", "due_date": "2026-10-02T08:00+02:00"},
    ], "Europe/Berlin")
    assert [g["title"] for g in got] == ["ok", "homework"]
    assert got[0]["timezone"] == "Europe/Berlin"  # an unknown zone falls back
    assert got[1]["due_date"] == "2026-10-02T08:00"  # wall clock kept, offset dropped


def test_prompt_carries_date_and_zone():
    p = llm.system_prompt("Europe/Berlin", datetime(2026, 9, 24, 10, 0, tzinfo=UTC))
    assert "2026-09-24" in p and "Europe/Berlin" in p and "LOCAL wall clock" in p


async def test_model_down_is_unavailable_not_empty():
    from tests.hmc import gateway
    down = hmai.Unavailable("HMC unreachable: refused")
    with patch("hmbi.llm.gateway", return_value=gateway(down)):
        with pytest.raises(llm.LLMUnavailable) as e:
            await llm.extract("ollama", "Dentist on Friday at 9")
    assert e.value.state == "unreachable"


async def test_upload_with_model_down_says_so(client, monkeypatch):
    async def down(*a, **k):
        raise llm.LLMUnavailable("down")
    monkeypatch.setattr("hmbi.ingest.extract", down)
    r = await client.post("/api/upload/document", files={"file": ("n.txt", b"Dentist Friday 9:00", "text/plain")})
    assert r.status_code == 200
    assert r.json() == {"results": [], "count": 0, "queued_for_review": False, "model": "unreachable"}


async def test_upload_queues_extracted_items(client, monkeypatch):
    async def found(provider, text, *a, **k):
        return [{"type": "event", "title": "Dentist", "dtstart": "2026-10-02T09:00",
                 "timezone": "Europe/Berlin", "provider": provider, "extracted_by": "m"}]
    monkeypatch.setattr("hmbi.ingest.extract", found)
    r = await client.post("/api/upload/document", files={"file": ("n.txt", b"Dentist", "text/plain")})
    assert r.status_code == 200 and r.json()["count"] == 1
    async with get_session() as s:
        p = (await s.execute(select(Proposal))).scalar_one()
    assert p.item["dtstart"] == "2026-10-02T09:00" and p.model == "m"


# ---------------------------------------------------------------- CalDAV

async def _caldav_config() -> SourceConfig:
    user = await _user()
    async with get_session() as s:
        sc = SourceConfig(owner_id=user.id, source_type=SourceType.CALDAV, config_key=caldav.CONFIG_KEY,
                          display_name="CalDAV", settings={"username": "u", "password": "p"})
        s.add(sc)
        await s.commit()
        return sc


def _soon(days: int) -> str:
    return (utcnow() + timedelta(days=days)).strftime(":%Y%m%dT180000Z")


async def test_caldav_sync_applies_server_deletions(monkeypatch):
    sc = await _caldav_config()
    served = [cal(vevent("keep", _soon(3))), cal(vevent("gone", _soon(4)))]

    async def fetch(acc, start, end):
        return list(served)
    monkeypatch.setattr(caldav, "fetch", fetch)
    monkeypatch.setattr(caldav, "unseal", lambda v: v)
    async with get_session() as s:
        r = await caldav.sync(s, await s.get(SourceConfig, sc.id))
    assert r["ok"] and r["created"] == 2
    served.pop()
    async with get_session() as s:
        r = await caldav.sync(s, await s.get(SourceConfig, sc.id))
    assert r["deleted"] == 1
    async with get_session() as s:
        assert [e.uid for e in (await s.execute(select(Event))).scalars()] == ["keep"]


async def test_caldav_failure_changes_nothing(monkeypatch):
    sc = await _caldav_config()

    async def ok(acc, start, end):
        return [cal(vevent("stays", _soon(3)))]

    async def fail(acc, start, end):
        raise caldav.SyncError("sign-in refused (HTTP 401)")
    monkeypatch.setattr(caldav, "unseal", lambda v: v)
    monkeypatch.setattr(caldav, "fetch", ok)
    async with get_session() as s:
        await caldav.sync(s, await s.get(SourceConfig, sc.id))
    monkeypatch.setattr(caldav, "fetch", fail)
    async with get_session() as s:
        r = await caldav.sync(s, await s.get(SourceConfig, sc.id))
    assert r == {"ok": False, "error": "sign-in refused (HTTP 401)"}
    async with get_session() as s:
        assert await s.scalar(select(func.count()).select_from(Event)) == 1
        assert (await s.get(SourceConfig, sc.id)).last_sync_status == "error"


def _multistatus(*responses: str) -> bytes:
    return ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" '
            'xmlns:c="urn:ietf:params:xml:ns:caldav">' + "".join(responses) + "</d:multistatus>").encode()


def _resp(href: str, prop: str) -> str:
    return (f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>{prop}</d:prop>"
            "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>")


async def test_caldav_discovery_follows_principal_to_named_calendar(monkeypatch):
    from hmbi.netguard import Fetched
    answers = {
        ("PROPFIND", "https://dav.example.org/"): _multistatus(_resp(
            "/", "<d:resourcetype><d:collection/></d:resourcetype>"
                 "<d:current-user-principal><d:href>/p/u/</d:href></d:current-user-principal>")),
        ("PROPFIND", "https://dav.example.org/p/u/"): _multistatus(_resp(
            "/p/u/", "<c:calendar-home-set><d:href>/cal/u/</d:href></c:calendar-home-set>")),
        ("PROPFIND", "https://dav.example.org/cal/u/"): _multistatus(
            _resp("/cal/u/", "<d:resourcetype><d:collection/></d:resourcetype>"),
            _resp("/cal/u/default/", "<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
                                     "<d:displayname>Default</d:displayname>"),
            _resp("/cal/u/school/", "<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
                                    "<d:displayname>School</d:displayname>")),
    }

    async def fake(method, url, **kw):
        return Fetched(url, "application/xml", answers[(method, url)], 207)
    monkeypatch.setattr(caldav, "request_public", fake)
    acc = caldav.Account("https://dav.example.org/", "u", "p", "School")
    assert await caldav.discover(acc) == "https://dav.example.org/cal/u/school/"
    acc.calendar_name = None
    assert await caldav.discover(acc) == "https://dav.example.org/cal/u/default/"


async def test_caldav_401_is_a_readable_error(monkeypatch):
    from hmbi.netguard import Fetched

    async def fake(method, url, **kw):
        return Fetched(url, "text/plain", b"", 401)
    monkeypatch.setattr(caldav, "request_public", fake)
    with pytest.raises(caldav.SyncError, match="sign-in refused"):
        await caldav.discover(caldav.Account("https://dav.example.org/", "u", "p"))


async def test_caldav_config_keeps_password_and_refuses_lan(client, monkeypatch):
    async def public(url):
        if "10.0.0.1" in url:
            from hmbi.netguard import BlockedURL
            raise BlockedURL("resolves to a non-public address")
    monkeypatch.setattr("hmbi.api.caldav.check_public_https", public)
    r = await client.put("/api/caldav/config", json={"url": "https://dav.example.org/", "username": "u", "password": "secret"})
    assert r.status_code == 200 and r.json()["password_set"] and "secret" not in r.text
    r = await client.put("/api/caldav/config", json={"url": "https://dav.example.org/", "calendar_name": "School"})
    assert r.status_code == 200 and r.json()["password_set"]
    r = await client.put("/api/caldav/config", json={"url": "https://10.0.0.1/"})
    assert r.status_code == 422
    assert (await client.delete("/api/caldav/config")).status_code == 200


# ---------------------------------------------------------------- folder watch

async def test_folder_file_is_queued_only_once_stable(tmp_path, monkeypatch):
    from hmbi import folder_watch, jobs
    from hmbi.models import IngestJob
    user = await _user()
    (tmp_path / folder_watch.folder_slug(user)).mkdir()
    f = tmp_path / folder_watch.folder_slug(user) / "letter.txt"
    f.write_text("Dentist Friday")
    sc = folder_watch.Scanner(tmp_path)
    assert await sc.scan(now=0) == 0  # first sight
    assert await sc.scan(now=2) == 0  # not yet stable
    assert await sc.scan(now=6) == 1
    assert await sc.scan(now=20) == 0  # same file, same key
    async with get_session() as s:
        job = (await s.execute(select(IngestJob).where(IngestJob.kind == "file"))).scalar_one()
        payload = job.payload
        await s.execute(delete(IngestJob))
        await s.commit()

    async def down(*a, **k):
        raise llm.LLMUnavailable("down")
    monkeypatch.setattr("hmbi.ingest.extract", down)
    with pytest.raises(llm.LLMUnavailable):
        await folder_watch.run_file_job(payload, tmp_path)
    assert f.exists()  # not archived after a failure

    async def found(provider, text, *a, **k):
        return [{"type": "task", "title": "Call dentist", "timezone": "Europe/Berlin", "provider": provider}]
    monkeypatch.setattr("hmbi.ingest.extract", found)
    await folder_watch.run_file_job(payload, tmp_path)
    assert not f.exists()
    assert len(list((tmp_path / "archive").iterdir())) == 1


# ---------------------------------------------------------------- wall export

async def test_wall_shows_next_occurrences_in_order_and_zone():
    from hmbi.export import get_wall_data
    user = await _user()
    now = utcnow()
    async with get_session() as s:
        s.add(Event(owner_id=user.id, title="Weekly", dtstart=now - timedelta(days=30, hours=-2),
                    timezone="Europe/Berlin", rrule="FREQ=WEEKLY"))
        s.add(Event(owner_id=user.id, title="Tomorrow", dtstart=now + timedelta(days=1), timezone="UTC"))
        s.add(Event(owner_id=user.id, title="Past", dtstart=now - timedelta(days=3), timezone="UTC"))
        await s.commit()
    data = await get_wall_data("calendar", user.id, "America/New_York")
    titles = [t for t, _ in data.sections[0].rows]
    assert "Past" not in titles
    assert titles.count("Weekly") >= 2
    assert data.sections[0].rows == sorted(data.sections[0].rows, key=lambda r: titles.index(r[0]))


# ---------------------------------------------------------------- snapshots

def test_snapshot_cleans_parts_and_old_premigrate(tmp_path, monkeypatch):
    from hmbi import snapshot
    monkeypatch.setattr(snapshot, "backup_dir", lambda: tmp_path)
    (tmp_path / "hmbi-20260101-000000.db.part").write_bytes(b"x")
    old = (utcnow() - timedelta(days=40)).strftime(snapshot.STAMP)
    new = (utcnow() - timedelta(days=2)).strftime(snapshot.STAMP)
    (tmp_path / f"hmbi-{old}-premigrate.db").write_bytes(b"x")
    (tmp_path / f"hmbi-{new}-premigrate.db").write_bytes(b"x")
    assert snapshot.clean_parts() == ["hmbi-20260101-000000.db.part"]
    gone = snapshot.prune(keep=14)
    assert gone == [f"hmbi-{old}-premigrate.db"]
    assert (tmp_path / f"hmbi-{new}-premigrate.db").exists()
