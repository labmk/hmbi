"""`/api/export/png/info`: whether the picture changed, without drawing it (hmaut#10).

Invented data only. The clock the builders read (`hmbi.timeutil.utcnow`) is
frozen where a digest is compared, so nothing here depends on the hour the
suite runs at."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

INFO = "/api/export/png/info"
PNG = "/api/export/png"
WAN = {"CF-Connecting-IP": "1.1.1.1", "X-Forwarded-For": "1.1.1.1"}
KEYS = {"view", "digest", "updated_at", "age_s", "valid_until"}
VIEWS = ["calendar", "timeline", "school", "reminders", "workweek", "days", "month", "year"]


@pytest.fixture(autouse=True)
def _hmc_lists_the_admin(monkeypatch):
    """HMC's copy lists the test admin, which a display key's owner must be."""
    from hmbi import runtime
    monkeypatch.setenv("HMBI_DISPLAY_KEY_TEST", "hmbd_info-test-key")   # the pod secret, not a row
    runtime.use({}, people=[{"handle": "test", "display": "Test User", "email": "", "level": "admin"}])
    yield
    runtime.use({})


@pytest.fixture
def clock(monkeypatch):
    """A Wednesday noon UTC (a weekday, so every day view has a today column), movable:
    `clock.now = ...`."""
    class Clock:
        now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    monkeypatch.setattr("hmbi.timeutil.utcnow", lambda: Clock.now)
    return Clock


def _query(**kw):
    q = {"view": "days", "days": 3, "width": 640, "height": 384, "palette": "bwr", "tz": "UTC"}
    q.update(kw)
    return "&".join(f"{k}={v}" for k, v in q.items())


async def _digest(client, **kw):
    r = await client.get(f"{INFO}?{_query(**kw)}")
    assert r.status_code == 200, r.text
    return r.json()["digest"]


async def _add(client, title, start):
    r = await client.post("/api/events", json={
        "title": title, "dtstart": start.isoformat(), "dtend": (start + timedelta(hours=1)).isoformat()})
    assert r.status_code == 201, r.text


async def test_every_view_answers_the_five_keys(client, clock):
    for view in VIEWS:
        r = await client.get(f"{INFO}?{_query(view=view)}")
        assert r.status_code == 200, (view, r.text)
        body = r.json()
        assert set(body) == KEYS, view
        assert body["view"] == view
        assert len(body["digest"]) == 64 and int(body["digest"], 16) >= 0
        # The today marker moves at the next local midnight, in the asked zone.
        assert body["valid_until"] == (clock.now + timedelta(hours=12)).isoformat()
        print(view, body)  # shown with `pytest -s`


async def test_unknown_view_resolves_to_the_calendar(client, clock):
    assert (await client.get(f"{INFO}?view=nope")).json()["view"] == "calendar"


async def test_valid_until_carries_the_local_offset(client, clock):
    r = await client.get(f"{INFO}?{_query(tz='Europe/Berlin')}")
    local = clock.now.astimezone(ZoneInfo("Europe/Berlin"))
    want = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), tzinfo=local.tzinfo)
    assert r.json()["valid_until"] == want.isoformat()
    assert r.json()["valid_until"][-6:] in ("+01:00", "+02:00")


async def test_digest_is_stable_and_follows_the_options(client, clock):
    assert await _digest(client) == await _digest(client)
    assert await _digest(client) != await _digest(client, palette="dark")
    assert await _digest(client) != await _digest(client, width=800)
    assert await _digest(client) != await _digest(client, days=7)
    assert await _digest(client) != await _digest(client, inset="10,20")
    assert await _digest(client) != await _digest(client, view="workweek")


async def test_digest_changes_for_an_event_in_range_not_far_outside(client, clock):
    before = await _digest(client)
    await _add(client, "Far away", clock.now + timedelta(days=3 * 365))
    assert await _digest(client) == before
    await _add(client, "Dentist Orchard", clock.now + timedelta(hours=1))
    after = await _digest(client)
    assert after != before
    assert await _digest(client) == after
    # Every view that can show it moves too.
    for view in ("calendar", "month", "year"):
        assert await _digest(client, view=view) != await _digest(client, view=view, palette="dark")


async def test_a_no_op_save_keeps_the_digest(client, clock):
    r = await client.post("/api/events", json={
        "title": "Choir", "dtstart": (clock.now + timedelta(hours=2)).isoformat()})
    eid = r.json()["id"]
    before = await _digest(client)
    r = await client.put(f"/api/events/{eid}", json={
        "title": "Choir", "dtstart": (clock.now + timedelta(hours=2)).isoformat()})
    assert r.status_code == 200
    assert await _digest(client) == before


@pytest.mark.parametrize("view", ["days", "workweek", "month", "year"])
async def test_digest_changes_when_the_clock_crosses_midnight(client, clock, view):
    before = await _digest(client, view=view)
    clock.now = clock.now + timedelta(hours=13)  # 01:00 the next day
    assert await _digest(client, view=view) != before


async def test_age_and_updated_at_follow_the_latest_write(client):
    first = (await client.get(f"{INFO}?{_query()}")).json()
    await _add(client, "Quiz Meadow", datetime.now(timezone.utc) + timedelta(hours=3))
    body = (await client.get(f"{INFO}?{_query()}")).json()
    assert body["updated_at"].endswith("Z")
    assert 0 <= body["age_s"] < 60
    assert first["updated_at"] is None or first["updated_at"] <= body["updated_at"]


async def test_nothing_to_age_is_null():
    from hmbi.export import export_info
    body = await export_info("days", 640, 384, user_id=987654, tz="UTC", days=3)
    assert body["updated_at"] is None and body["age_s"] is None and set(body) == KEYS


async def test_info_refuses_exactly_what_the_picture_refuses(raw_client):
    key = "hmbd_info-test-key"
    q = _query()
    # No key, no cookie: 401 on both.
    assert (await raw_client.get(f"{INFO}?{q}")).status_code == 401
    assert (await raw_client.get(f"{PNG}?{q}")).status_code == 401
    assert (await raw_client.get(f"{INFO}?{q}&key=hmbd_not-a-real-key")).status_code == 401
    # A key from the home network opens it; from outside it is the same 403 as the picture.
    ok = await raw_client.get(f"{INFO}?{q}&key={key}")
    assert ok.status_code == 200 and set(ok.json()) == KEYS
    wan_info = await raw_client.get(f"{INFO}?{q}&key={key}", headers=WAN)
    wan_png = await raw_client.get(f"{PNG}?{q}&key={key}", headers=WAN)
    assert wan_info.status_code == wan_png.status_code == 403
    assert wan_info.json() == wan_png.json()


async def test_info_validates_like_the_picture(client):
    for bad in ("2", "0", "6", "x"):
        assert (await client.get(f"{INFO}?view=days&days={bad}")).status_code == 422, bad
    assert (await client.get(f"{INFO}?inset=999")).status_code == 422
    assert (await client.get(f"{INFO}?inset=a,b")).status_code == 422
    assert (await client.get(f"{INFO}?width=10")).status_code == 422
