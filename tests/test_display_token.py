"""Display keys as pod secrets and the work-week e-paper export (hmbi#101, 2.04.0).

A key is an environment variable, `HMBI_DISPLAY_KEY_<HANDLE>` with an optional `__<LABEL>`, that
an admin sets in HMC; the app keeps no table of them. The acceptance in hmbi#101: the PNG with a
key is a 640x384 image, the same URL without the key is 401. Plus the edges: a WAN caller, a key
whose handle matches nobody, a person HMC removed, and the three-colour palette."""

import io
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as N

import pytest

from tests.conftest import make_user

URL = "/api/export/png?view=workweek&width=640&height=384&palette=bwr"
WAN = {"CF-Connecting-IP": "1.1.1.1", "X-Forwarded-For": "1.1.1.1"}
KEY = "hmbd_test-owner-key-0123456789"


@pytest.fixture(autouse=True)
def _hmc_lists_the_admin(monkeypatch):
    """HMC's copy lists the test admin (conftest ADMIN_SUB), which a key's owner must be, and the
    pod secret HMBI_DISPLAY_KEY_TEST is that person's key."""
    from hmbi import runtime
    monkeypatch.setenv("HMBI_DISPLAY_KEY_TEST", KEY)
    runtime.use({}, people=[{"handle": "test", "display": "Test User", "email": "", "level": "admin"}])
    yield
    runtime.use({})


async def _owner(key, host="10.0.0.5"):
    """Who `display_user` says a key belongs to, called as the route calls it."""
    from fastapi import Request
    from hmbi.auth import display_user
    from hmbi.database import get_session
    request = Request({"type": "http", "headers": [], "client": (host, 1234)})
    async with get_session() as session:
        return (await display_user(request, session, key)).hmc_sub


async def test_key_gets_a_640x384_three_colour_png(raw_client):
    from PIL import Image
    r = await raw_client.get(f"{URL}&key={KEY}")
    assert r.status_code == 200, r.text
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    img = Image.open(io.BytesIO(r.content)).convert("RGB")
    assert img.size == (640, 384)
    colours = {c for _, c in img.getcolors(1 << 16)}
    assert colours <= {(255, 255, 255), (0, 0, 0), (255, 0, 0)}, colours


async def test_no_key_bad_key_are_401_wan_is_403(raw_client):
    assert (await raw_client.get(URL)).status_code == 401
    assert (await raw_client.get(f"{URL}&key=hmbd_not-a-real-key")).status_code == 401
    r = await raw_client.get(f"{URL}&key={KEY}", headers=WAN)
    assert r.status_code == 403 and "home network" in r.json()["detail"]
    # The WAN answer is the same for a key that does not exist: no oracle.
    r = await raw_client.get(f"{URL}&key=hmbd_not-a-real-key", headers=WAN)
    assert r.status_code == 403


async def test_a_key_draws_the_person_its_handle_names(monkeypatch):
    """The handle is normalised (upper case, anything outside A-Z0-9 an underscore), and the row
    is found by the HMC handle it keeps, not by id or position."""
    from hmbi import runtime
    await make_user("anna-lena.k", "user", "Anna Lena")
    await make_user("bo", "user", "Bo")
    runtime.use({}, people=[{"handle": h, "level": "user"} for h in ("test", "anna-lena.k", "bo")])
    monkeypatch.setenv("HMBI_DISPLAY_KEY_ANNA_LENA_K", "hmbd_anna-key")
    monkeypatch.setenv("HMBI_DISPLAY_KEY_BO", "hmbd_bo-key")
    assert await _owner("hmbd_anna-key") == "anna-lena.k"
    assert await _owner("hmbd_bo-key") == "bo"
    assert await _owner(KEY) == "test"


async def test_a_label_lets_one_person_hold_several_displays(monkeypatch):
    from hmbi import runtime
    await make_user("a-b", "user", "A B")       # `A_B`: `A_B__HALL` is its label, not handle `a`
    await make_user("a", "user", "A")
    runtime.use({}, people=[{"handle": h, "level": "user"} for h in ("test", "a-b", "a")])
    monkeypatch.setenv("HMBI_DISPLAY_KEY_TEST__HALL", "hmbd_hall-key")
    monkeypatch.setenv("HMBI_DISPLAY_KEY_TEST__KITCHEN", "hmbd_kitchen-key")
    monkeypatch.setenv("HMBI_DISPLAY_KEY_A_B__HALL", "hmbd_ab-hall-key")
    monkeypatch.setenv("HMBI_DISPLAY_KEY_A__HALL", "hmbd_a-hall-key")
    assert await _owner("hmbd_hall-key") == "test"
    assert await _owner("hmbd_kitchen-key") == "test"
    assert await _owner("hmbd_ab-hall-key") == "a-b"
    assert await _owner("hmbd_a-hall-key") == "a"


async def test_a_key_whose_handle_matches_nobody_is_401(raw_client, monkeypatch):
    monkeypatch.setenv("HMBI_DISPLAY_KEY_NOBODY_HERE", "hmbd_orphan-key")
    assert (await raw_client.get(f"{URL}&key=hmbd_orphan-key")).status_code == 401
    # An empty secret is never a key.
    monkeypatch.setenv("HMBI_DISPLAY_KEY_TEST__EMPTY", "")
    assert (await raw_client.get(f"{URL}&key=")).status_code == 401


async def test_a_key_is_read_from_the_environment_at_each_call(raw_client, monkeypatch):
    """Nothing is cached: a key taken out of the environment stops working at once."""
    assert (await raw_client.get(f"{URL}&key={KEY}")).status_code == 200
    monkeypatch.delenv("HMBI_DISPLAY_KEY_TEST")
    assert (await raw_client.get(f"{URL}&key={KEY}")).status_code == 401


async def test_key_opens_nothing_but_the_png(raw_client):
    for path in ("/api/export/png/base64", "/api/events"):
        r = await raw_client.get(f"{path}?key={KEY}")
        assert r.status_code == 401, (path, r.status_code)
    r = await raw_client.get("/api/events", headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 401


async def test_the_routes_that_minted_keys_are_gone(client):
    assert (await client.get("/api/settings/display-tokens")).status_code == 404
    assert (await client.post("/api/settings/display-tokens", json={"label": "Tag"})).status_code == 404


async def test_key_dies_with_its_owner_in_hmc_but_not_before_the_first_copy(raw_client, monkeypatch):
    """HMC removing the person ends their keys (hmbi#109); before the first copy the empty list
    means "not heard yet", so a restart does not blank the wall."""
    from types import SimpleNamespace
    from hmbi import runtime
    assert (await raw_client.get(f"{URL}&key={KEY}")).status_code == 200
    runtime.use({}, people=[{"handle": "someone-else", "level": "user"}])
    assert (await raw_client.get(f"{URL}&key={KEY}")).status_code == 401
    runtime.use({}, people=[{"handle": "test", "level": "none"}])
    assert (await raw_client.get(f"{URL}&key={KEY}")).status_code == 401
    monkeypatch.setattr(runtime, "STATE", SimpleNamespace(settings={}, people=[], version=None))
    assert (await raw_client.get(f"{URL}&key={KEY}")).status_code == 200


def test_access_log_line_is_scrubbed():
    from hmbi.logscrub import scrub
    line = '10.0.0.5:4242 - "GET /hmbi/api/export/png?view=workweek&key=hmbd_AbC123xyz_-987&palette=bwr HTTP/1.1" 200'
    out = scrub(line)
    assert "AbC123xyz" not in out and "palette=bwr" in out


# ---- the week itself ---------------------------------------------------------

def _ev(title, iso, all_day=False):
    return (datetime.fromisoformat(iso).replace(tzinfo=timezone.utc),
            N(title=title, all_day=all_day, timezone="Europe/Berlin"))


def test_week_is_this_week_on_weekdays_and_next_from_saturday():
    from hmbi.export import week_monday
    assert str(week_monday(datetime(2026, 12, 2, 12))) == "2026-11-30"   # Wednesday
    assert str(week_monday(datetime(2026, 12, 4, 23))) == "2026-11-30"   # Friday
    assert str(week_monday(datetime(2026, 12, 5, 8))) == "2026-12-07"    # Saturday
    assert str(week_monday(datetime(2026, 12, 6, 8))) == "2026-12-07"    # Sunday


def test_build_week_places_items_in_local_time():
    from hmbi.export import build_week
    now = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)  # Tuesday
    pairs = [_ev("Late", "2026-11-30T23:30"),           # Tue 00:30 in Berlin
             _ev("Early", "2026-12-01T06:00"),          # Tue 07:00
             _ev("Bins", "2026-11-30T23:00", True),     # all-day Tue (midnight Berlin)
             _ev("Saturday", "2026-12-05T10:00"),       # outside Mon-Fri
             _ev("Last week", "2026-11-27T10:00")]
    week = build_week(pairs, "Europe/Berlin", now, "de")
    assert [d.label for d in week.days][:2] == ["Mo 30.11", "Di 01.12"]
    assert [d.today for d in week.days] == [False, True, False, False, False]
    assert [(i.time, i.title) for i in week.days[1].timed] == [("00:30", "Late"), ("07:00", "Early")]
    assert [i.title for i in week.days[1].all_day] == ["Bins"]
    assert sum(len(d.timed) + len(d.all_day) for d in week.days) == 3
    assert week.title.startswith("KW 49")


def test_week_svg_is_crisp_escaped_and_overflows_to_a_count():
    import xml.etree.ElementTree as ET
    from hmbi.export import build_week, render_week_svg
    now = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)
    pairs = [_ev(f"<b>Item {n}</b> & more words here", f"2026-12-02T{6 + n:02d}:00") for n in range(14)]
    pairs += [_ev(f"Holiday {n}", "2026-12-02T00:00", True) for n in range(3)]  # all-day past 2 rows
    svg = render_week_svg(build_week(pairs, "UTC", now), 640, 384, "bwr")
    ET.fromstring(svg)
    assert 'shape-rendering="crispEdges"' in svg and "<b>" not in svg
    assert "#737373" not in svg  # no grey in bwr
    assert ">+" in svg


@pytest.mark.parametrize("size", [(640, 384), (320, 240), (1920, 1080)])
def test_week_svg_every_size_is_well_formed(size):
    import xml.etree.ElementTree as ET
    from hmbi.export import build_week, render_week_svg
    now = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)
    ET.fromstring(render_week_svg(build_week([], "UTC", now), *size))


def test_week_shows_time_ranges_on_the_same_day():
    from hmbi.export import build_week
    now = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)
    s = datetime(2026, 12, 1, 7, tzinfo=timezone.utc)
    pairs = [(s, N(title="Lesson", all_day=False, timezone="Europe/Berlin",
                   dtstart=s, dtend=s + timedelta(minutes=90))),
             (s, N(title="Open", all_day=False, timezone="Europe/Berlin", dtstart=s, dtend=None)),
             (s, N(title="Night", all_day=False, timezone="Europe/Berlin",
                   dtstart=s, dtend=s + timedelta(hours=20)))]
    week = build_week(pairs, "Europe/Berlin", now, "ru")
    assert sorted(i.time for i in week.days[1].timed) == ["08:00", "08:00", "08:00–09:30"]
    assert sorted((i.start, i.end or -1) for i in week.days[1].timed) == [(480, -1), (480, 570), (480, 1440)]
    assert week.days[0].label.startswith("Пн") and week.title.startswith("Неделя 49")


def _lesson(title, start, minutes):
    s = datetime.fromisoformat(start).replace(tzinfo=timezone.utc)
    return (s, N(title=title, all_day=False, timezone="UTC", dtstart=s, dtend=s + timedelta(minutes=minutes)))


def test_week_grid_heights_follow_the_clock():
    """A day to 13:00 reaches lower than a day to 12:15 with more lessons
   : the time grid, not a list."""
    from hmbi.export import build_week, _week_geo
    now = datetime(2026, 11, 30, 7, tzinfo=timezone.utc)
    pairs = [_lesson("A", "2026-11-30T08:00", 90), _lesson("B", "2026-11-30T09:45", 90),
             _lesson("C", "2026-11-30T11:30", 45),
             _lesson("D", "2026-12-01T08:00", 90), _lesson("E", "2026-12-01T10:30", 150)]
    g = _week_geo(build_week(pairs, "UTC", now), 560, 364)
    mon, tue = g.blocks[0], g.blocks[1]
    assert max(b.y1 for b in tue) > max(b.y1 for b in mon)
    assert [h for h, _ in g.hours] == [8, 9, 10, 11, 12, 13]
    hour = g.hours[1][1] - g.hours[0][1]
    assert abs((tue[1].y1 - tue[1].y0 + 4) - 2.5 * hour) < 1   # 150 min is 2.5 hours tall
    assert g.hours[-1][1] == g.grid[1]


def test_week_grid_puts_overlaps_side_by_side_and_keeps_a_minimum_span():
    from hmbi.export import build_week, _week_geo
    now = datetime(2026, 11, 30, 7, tzinfo=timezone.utc)
    pairs = [_lesson("A", "2026-12-02T09:00", 60), _lesson("B", "2026-12-02T09:30", 60),
             _lesson("C", "2026-12-02T11:00", 30)]
    g = _week_geo(build_week(pairs, "UTC", now), 640, 384)
    a, b, c = sorted(g.blocks[2], key=lambda blk: blk.item.title)
    assert a.x1 <= b.x0 and a.y0 < b.y0 < a.y1                 # two lanes
    assert c.x0 == a.x0 and c.x1 > b.x0                        # alone again: full width
    assert [h for h, _ in g.hours][0] == 9 and len(g.hours) == 5  # 09-13, four hours at least


def test_week_grid_empty_week_has_no_hours():
    from hmbi.export import build_week, _week_geo
    g = _week_geo(build_week([], "UTC", datetime(2026, 11, 30, 7, tzinfo=timezone.utc)), 640, 384)
    assert g.hours == [] and all(not b for b in g.blocks)


@pytest.mark.parametrize("size", [(640, 384), (320, 240), (1920, 1080)])
def test_week_png_is_three_colours_every_size(size):
    from PIL import Image
    from hmbi.export import build_week, render_week_png
    now = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)
    pairs = [_ev(f"Item {n} with a rather long title", f"2026-12-0{1 + n % 4}T{6 + n:02d}:00") for n in range(14)]
    pairs.append(_ev("Bins", "2026-11-30T23:00", True))
    png = render_week_png(build_week(pairs, "UTC", now), *size, "bwr")
    img = Image.open(io.BytesIO(png)).convert("RGB")
    assert img.size == size
    colours = {c for _, c in img.getcolors(1 << 16)}
    assert colours <= {(255, 255, 255), (0, 0, 0), (255, 0, 0)}, colours
    assert (0, 0, 0) in colours and (255, 0, 0) in colours  # text, and today's band


async def test_inset_leaves_a_white_border_at_the_asked_size(raw_client):
    """A frame's mat hides the tag's edges; `inset` keeps the view inside (hmaut#8)."""
    from PIL import Image
    r = await raw_client.get(f"{URL}&lang=de&inset=10,40&key={KEY}")
    assert r.status_code == 200, r.text
    img = Image.open(io.BytesIO(r.content)).convert("RGB")
    assert img.size == (640, 384)
    white = (255, 255, 255)
    for box in [(0, 0, 640, 10), (0, 374, 640, 384), (0, 0, 40, 384), (600, 0, 640, 384)]:
        assert img.crop(box).getcolors() == [(img.crop(box).width * img.crop(box).height, white)], box
    assert len(img.crop((40, 10, 600, 374)).getcolors(1 << 16)) > 1
    for bad in ("1,2,3", "-1", "300", "x", "0,200"):
        r = await raw_client.get(f"{URL}&inset={bad}&key={KEY}")
        assert r.status_code == 422, (bad, r.status_code)


async def test_closings_calendar_holds_the_marked_closings_only(raw_client):
    """Followed by the house's alarms: the marked closings of the key's owner, whole days as DATEs
    with the end the day after, and neither guessed closings nor anyone's notes."""
    from icalendar import Calendar
    from sqlalchemy import select
    from hmbi.database import get_session
    from hmbi.models import Event, User
    other = await make_user("closing-other", "user", "Other")
    tz = "Europe/Berlin"
    day = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    from hmbi.timeutil import to_utc
    first = (day + timedelta(days=10)).date()
    at = lambda d: to_utc(datetime.combine(d, datetime.min.time()), tz)  # noqa: E731
    async with get_session() as s:
        me = (await s.execute(select(User).where(User.hmc_sub == "test"))).scalar_one()
        def add(owner=me.id, **kw):
            s.add(Event(**{"owner_id": owner, "timezone": tz, "all_day": True, "closing": True, **kw}))
        add(title="Ferien imported", uid="f1", dtstart=at(first), dtend=at(first + timedelta(days=5)),
            description="private note", location="somewhere")
        add(title="Frei typed", dtstart=at(first), dtend=at(first + timedelta(days=1)))  # its last day
        add(title="Hitzefrei", all_day=False, dtstart=at(first) + timedelta(hours=11), dtend=None)
        add(title="Haus geschlossen", closing=False, dtstart=at(first))
        add(title="Cancelled", cancelled=True, dtstart=at(first))
        add(title="Long gone", dtstart=at(first - timedelta(days=90)))
        add(title="Not mine", owner=other.id, dtstart=at(first))
        await s.commit()
    url = "/api/export/closings.ics"
    r = await raw_client.get(f"{url}?key={KEY}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/calendar")
    assert "private" not in r.text and "somewhere" not in r.text
    got = {str(v["summary"]): (v["dtstart"].dt, v["dtend"].dt) for v in Calendar.from_ical(r.text).walk("VEVENT")}
    assert set(got) == {"Ferien imported", "Frei typed", "Hitzefrei"}
    assert got["Ferien imported"] == (first, first + timedelta(days=5))
    assert got["Frei typed"] == (first, first + timedelta(days=2))
    assert got["Hitzefrei"][0].hour == 11 and got["Hitzefrei"][1].date() == first + timedelta(days=1)
    assert (await raw_client.get(url)).status_code == 401
    assert (await raw_client.get(f"{url}?key=hmbd_wrong")).status_code == 401
    assert (await raw_client.get(f"{url}?key={KEY}", headers=WAN)).status_code == 403
