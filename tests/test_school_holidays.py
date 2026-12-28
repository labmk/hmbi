"""School holidays (hmbi/sources/school_holidays): asked for by the home's region, proposed on
Review first, straight into the calendar once a person says so."""
import json
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import delete, select

import hmbi.runtime as runtime
from hmbi import home, lessons, sources
from hmbi.database import get_session
from hmbi.models import Event, Proposal, SourceConfig, User
from hmbi.netguard import Fetched
from hmbi.sources import school_holidays as sh
from hmbi.timeutil import utcnow
from tests.test_home import MOCKTOWN

API = "/api/sources/school_holidays"
TODAY = utcnow().date()


def _row(name, first, last, **kw):
    return {"id": "x", "startDate": (TODAY + timedelta(days=first)).isoformat(),
            "endDate": (TODAY + timedelta(days=last)).isoformat(),
            "name": [{"language": "DE", "text": name}, {"language": "EN", "text": "Break"}],
            "nationwide": False, **kw}


@pytest.fixture
async def service(client, monkeypatch):
    """The service, answering `rows`; `asked` holds every query it got."""
    class S:
        rows, asked = [_row("Winterferien", 10, 14)], []
    S.asked = []

    async def fake(method, url, **kw):
        assert url.startswith("https://openholidaysapi.org/SchoolHolidays?") and kw["https_only"]
        S.asked.append({k: v[0] for k, v in parse_qs(urlsplit(url).query).items()})
        return Fetched(url, "application/json", json.dumps(S.rows).encode(), 200)
    monkeypatch.setattr(sh, "request_public", fake)
    runtime.use({"home": {**MOCKTOWN, "region": "DE-BY"}})
    yield S
    runtime.use({})
    async with get_session() as s:
        for table in (Proposal, Event, SourceConfig):
            await s.execute(delete(table))
        await s.commit()


async def _sync(client):
    return (await client.post(f"{API}/sync")).json()


async def _rows(model):
    async with get_session() as s:
        return list((await s.execute(select(model).order_by(model.id))).scalars())


async def test_nothing_is_asked_without_a_place(client, service):
    runtime.use({})
    assert (await client.put(f"{API}/config", json={})).status_code == 200
    r = await _sync(client)
    assert not r["ok"] and "holds no home" in r["error"] and service.asked == []


async def test_the_region_asked_for(client, service):
    await client.put(f"{API}/config", json={})
    assert (await _sync(client))["ok"]
    assert (service.asked[-1]["countryIsoCode"], service.asked[-1]["subdivisionCode"]) == ("DE", "DE-BY")
    await client.put(f"{API}/config", json={"region": "at-9"})
    await _sync(client)
    assert service.asked[-1]["subdivisionCode"] == "AT-9"
    await client.put(f"{API}/config", json={"region": "Bavaria"})
    n = len(service.asked)
    assert "ISO code" in (await _sync(client))["error"] and len(service.asked) == n


async def test_a_home_without_a_region_gets_only_what_holds_for_the_country(client, service):
    runtime.use({"home": MOCKTOWN})
    await client.put(f"{API}/config", json={})
    assert "name the region" in (await _sync(client))["error"]
    service.rows = [_row("Winterferien", 10, 14), _row("Überall", 20, 21, nationwide=True)]
    assert (await _sync(client))["created"] == 1


async def test_review_first_each_holiday_once(client, service):
    await client.put(f"{API}/config", json={})
    r = await _sync(client)
    assert r["ok"] and r["created"] == 1 and await _rows(Event) == []
    assert (await _sync(client))["created"] == 0
    view = next(v for v in (await client.get("/api/sources")).json()["sources"]
                if v["source"]["id"] == "school_holidays")
    assert view["review_count"] == 1 and view["source"]["lands"] == "review"

    service.rows = [_row("Winterferien", 11, 14)]          # moved while it waits: the card moves
    assert (await _sync(client))["updated"] == 1
    [p] = await _rows(Proposal)
    assert (await client.post(f"/api/proposals/{p.id}/accept", json={})).status_code == 200
    [e] = await _rows(Event)
    assert e.title == "Winterferien" and e.closing and e.all_day and not e.lesson and lessons.days(e) == 4
    assert (await _sync(client))["created"] == 0            # decided

    service.rows = [_row("Winterferien", 12, 14)]          # moved after: asked again
    assert (await _sync(client))["created"] == 1
    p = (await _rows(Proposal))[-1]
    assert (await client.post(f"/api/proposals/{p.id}/reject")).status_code == 200
    assert (await _sync(client))["created"] == 0            # and a no is a no


async def test_an_empty_answer_withdraws_nothing(client, service):
    await client.put(f"{API}/config", json={})
    await _sync(client)
    service.rows = []
    assert "lists no school holidays" in (await _sync(client))["error"]
    assert len(await _rows(Proposal)) == 1
    service.rows = [_row("Osterferien", 60, 70)]
    r = await _sync(client)
    assert (r["created"], r["deleted"]) == (1, 1)


async def test_automatic_writes_the_calendar_and_keeps_a_no(client, service):
    service.rows = [_row("Winterferien", 10, 14), _row("Osterferien", 60, 70)]
    await client.put(f"{API}/config", json={})
    await _sync(client)
    easter, first = await _rows(Proposal)                  # the next to come is on top
    await client.post(f"/api/proposals/{first.id}/reject")
    assert (await client.put(f"{API}/config", json={"automatic": True})).status_code == 200
    assert (await _sync(client))["created"] == 1
    [e] = await _rows(Event)
    assert e.title == "Osterferien" and e.closing
    waiting = (await _rows(Proposal))[0]
    assert waiting.id == easter.id and waiting.status == "accepted" and waiting.event_id == e.id


async def test_it_connects_itself_for_a_person_with_lessons_and_stays_removed(client, service):
    await client.get("/api/sources")
    async with get_session() as s:
        me = (await s.execute(select(User).where(User.hmc_sub == "test"))).scalar_one()
        await sources.adopt(s)
        assert await _rows(SourceConfig) == []              # no lessons
        s.add(Event(owner_id=me.id, title="Maths", dtstart=utcnow(), lesson=True))
        await s.commit()
        runtime.use({})
        await sources.adopt(s)
        assert await _rows(SourceConfig) == []              # no home
        runtime.use({"home": {**MOCKTOWN, "region": "DE-BY"}})
        await sources.adopt(s)
    [sc] = await _rows(SourceConfig)
    assert sc.config_key == "school_holidays" and sc.settings == {"automatic": False}
    assert (await _sync(client))["created"] == 1
    assert (await client.delete(f"{API}/config")).status_code == 200
    assert await _rows(Proposal) == []
    async with get_session() as s:
        await sources.adopt(s)
    view = next(v for v in (await client.get("/api/sources")).json()["sources"]
                if v["source"]["id"] == "school_holidays")
    assert view["configured"] is False
    assert (await client.put(f"{API}/config", json={})).status_code == 200
    assert (await _sync(client))["ok"]


def test_two_holidays_of_one_name_keep_their_ids():
    """The first one over, the second is still the second."""
    rows = [_row("Freier Tag", 1, 1), _row("Freier Tag", 3, 3)]
    uids = lambda start: [l for l in sh.calendar(rows, "DE", "DE-BY", start).decode()  # noqa: E731,E741
                          .replace("\r\n ", "").splitlines() if l.startswith("UID")]
    both = uids(TODAY)
    assert len(set(both)) == 2 and uids(TODAY + timedelta(days=2)) == both[1:]


def test_the_home_s_region():
    runtime.use({"home": {**MOCKTOWN, "region": "DE-BY"}})
    try:
        assert home.region() == ("DE", "DE-BY")
    finally:
        runtime.use({})
    assert home.region() is None
