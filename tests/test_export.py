"""Tests for the wall dashboard export: data, SVG, rasteriser, fallbacks."""

import io
import os
import xml.etree.ElementTree as ET

import pytest
from unittest.mock import AsyncMock, patch


class Item:
    """Stands in for an Event, a Task and a ReminderSend at once."""
    def __init__(self, title, dtstart=None, due_date=None, message_template=None):
        self.title = title
        self.dtstart = _dt(dtstart)
        self.due_date = _dt(due_date)
        self.fire_at = self.dtstart
        self.message_template = message_template
        self.all_day = False


def _dt(v):
    from datetime import datetime, timezone
    if v is None:
        return None
    if isinstance(v, str):
        v = datetime.fromisoformat(v)
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


async def svg_for(items, width=1920, height=1080):
    """Draw `items` as the wall's rows, in UTC."""
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from hmbi.export import build_wall, render_svg

    upcoming = [(i.dtstart, i) for i in items if i.dtstart]
    tasks = [i for i in items if not i.dtstart]
    sends = [SimpleNamespace(title=i.message_template, fire_at=i.fire_at or datetime(2026, 10, 1, tzinfo=timezone.utc))
             for i in items if i.message_template]
    data = build_wall("calendar", upcoming, tasks, sends, "UTC", datetime(2026, 9, 30, tzinfo=timezone.utc))
    return render_svg(data, width, height)


@pytest.mark.asyncio
async def test_svg_contains_sections():
    svg = await svg_for([
        Item("Math Test", dtstart="2026-10-01T10:00:00+00:00"),
        Item("Buy groceries", due_date="2026-10-02T18:00:00+00:00"),
        Item("Logbuch", message_template="Logbuch eintragen"),
    ])
    ET.fromstring(svg)  # well-formed, or resvg would refuse it
    for text in ("HMbi", "Upcoming events", "Pending tasks", "Reminders",
                 "Math Test", "Buy groceries", "Logbuch eintragen", "01.10 10:00"):
        assert text in svg


@pytest.mark.asyncio
async def test_svg_empty_sections():
    svg = await svg_for([])
    for text in ("No events", "No tasks", "No reminders"):
        assert text in svg


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(320, 240), (899, 600), (1920, 1080), (3840, 2160)])
async def test_svg_every_size_is_well_formed(size):
    items = [Item("x" * 300, dtstart="2026-10-01T10:00") for _ in range(20)]
    root = ET.fromstring(await svg_for(items, *size))
    assert root.get("width") == str(size[0]) and root.get("height") == str(size[1])


@pytest.mark.asyncio
async def test_svg_truncates_long_titles():
    svg = await svg_for([Item("y" * 500, dtstart="2026-10-01T10:00")])
    assert "y" * 500 not in svg
    assert "…" in svg


@pytest.mark.asyncio
async def test_svg_drops_xml_invalid_control_chars():
    svg = await svg_for([Item("bell\x07tab\x0bnul\x00", message_template="a\x1bb")])
    ET.fromstring(svg)
    assert "belltabnul" in svg


@pytest.mark.skipif(not os.path.exists("/usr/bin/resvg"), reason="resvg not installed")
@pytest.mark.asyncio
async def test_rasterise_real_resvg():
    """The image path end to end: resvg is in the image, so this runs there."""
    from PIL import Image
    from hmbi.export import rasterise

    png = await rasterise(await svg_for([Item("Мама: врач", dtstart="2026-10-01T10:00")], 800, 600))
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    img = Image.open(io.BytesIO(png))
    assert img.size == (800, 600)
    # Not a blank canvas: text was drawn, so more than the background colour appears.
    assert len(img.convert("RGB").getcolors(maxcolors=1 << 16) or []) > 3


@pytest.mark.asyncio
async def test_export_png_falls_back_to_pillow():
    """A missing or failing resvg still returns a real PNG of the same data."""
    from hmbi.export import export_png

    from datetime import datetime, timezone
    from hmbi.export import build_wall
    data = build_wall("calendar", [], [Item("Math")], [], "UTC", datetime(2026, 9, 30, tzinfo=timezone.utc))
    with patch("hmbi.export.get_wall_data", new_callable=AsyncMock, return_value=data), \
         patch("hmbi.export.rasterise", new_callable=AsyncMock, side_effect=RuntimeError("no resvg")):
        out = await export_png("calendar", 640, 360, 1)
    assert out[:8] == b"\x89PNG\r\n\x1a\n"


def test_tiny_png_fallback():
    from hmbi.export import _tiny_png
    assert _tiny_png()[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.asyncio
async def test_export_png_base64_roundtrip():
    from hmbi.export import export_png_base64

    with patch("hmbi.export.export_png", new_callable=AsyncMock, return_value=b"\x89PNG fake"):
        b64 = await export_png_base64("calendar", 1920, 1080, 1)
        import base64
        assert base64.b64decode(b64) == b"\x89PNG fake"


# ---- every calendar view as a picture (hmbi#114) -----------------------------

from datetime import datetime, timedelta, timezone  # noqa: E402
from types import SimpleNamespace as N  # noqa: E402

THU = datetime(2026, 12, 3, 9, tzinfo=timezone.utc)  # a Thursday, 09:00 UTC


def _occ(title, iso, all_day=False, minutes=None):
    """(occurrence, event) as the DB query yields them, in UTC; invented titles."""
    start = datetime.fromisoformat(iso).replace(tzinfo=timezone.utc)
    return (start, N(title=title, all_day=all_day, timezone="UTC", dtstart=start,
                     dtend=start + timedelta(minutes=minutes) if minutes else None))


PAIRS = [
    _occ("Maths", "2026-12-03T08:00", minutes=90), _occ("Choir", "2026-12-03T10:00", minutes=45),
    _occ("Bins", "2026-12-03T00:00", all_day=True), _occ("Art", "2026-12-04T09:00", minutes=60),
    _occ("Brunch", "2026-12-06T11:00", minutes=120),          # the Sunday
    _occ("Pottery", "2026-12-07T18:00", minutes=60),          # next Monday
    _occ("Garden day", "2026-07-20T00:00", all_day=True),
]


def test_seven_days_run_monday_to_sunday_and_hold_a_sunday_event():
    from hmbi.export import build_days
    week = build_days(PAIRS, "UTC", THU, "en", 7)
    assert [d.label for d in week.days][0] == "Mon 30.11" and week.days[6].label == "Sun 06.12"
    assert [i.title for i in week.days[6].timed] == ["Brunch"]
    assert [d.today for d in week.days] == [False, False, False, True, False, False, False]
    assert week.title == "Week 49 · 30.11.–06.12.2026"
    assert sum(len(d.timed) + len(d.all_day) for d in week.days) == 5  # next Monday is out


def test_one_and_three_days_start_today():
    from hmbi.export import build_days, days_start
    one = build_days(PAIRS, "UTC", THU, "de", 1)
    assert [d.label for d in one.days] == ["Do 03.12"] and one.days[0].today
    assert one.title == "Do 03.12.2026"
    assert [i.title for i in one.days[0].all_day] == ["Bins"]
    three = build_days(PAIRS, "UTC", THU, "en", 3)
    assert [d.label for d in three.days] == ["Thu 03.12", "Fri 04.12", "Sat 05.12"]
    assert three.title == "03.12.–05.12.2026"
    assert str(days_start(THU.date(), 5)) == "2026-11-30" and str(days_start(THU.date(), 7)) == "2026-11-30"
    # Today is local: 23:30 UTC on the 3rd is already the 4th in Berlin.
    late = datetime(2026, 12, 3, 23, 30, tzinfo=timezone.utc)
    assert build_days([], "Europe/Berlin", late, "en", 1).days[0].label == "Fri 04.12"


def test_month_grid_is_whole_weeks_from_a_monday():
    from hmbi.export import build_month, month_grid
    month = build_month(PAIRS, "UTC", THU, "ru")
    assert month.title == "Декабрь 2026"
    assert len(month.weeks) == 5 and all(len(w) == 7 for w in month.weeks)
    first = month.weeks[0][0]
    assert first.day.weekday() == 0 and str(first.day) == "2026-11-30" and not first.in_month
    assert month.weeks[0][3].today and month.weeks[0][3].items == ["Bins", "08:00 Maths", "10:00 Choir"]
    assert [c.in_month for c in month.weeks[-1]] == [True] * 4 + [False] * 3
    assert month.weekdays[:2] == ["Пн", "Вт"]
    # Six rows when the month needs them: August 2026 starts on a Saturday.
    assert month_grid(datetime(2026, 8, 15).date())[1] == 6
    assert month_grid(datetime(2027, 2, 15).date())[1] == 4  # February 2027: 28 days from a Monday


def test_year_marks_the_days_with_an_event():
    from hmbi.export import build_year
    year = build_year(PAIRS, "UTC", THU, "de")
    assert year.title == "2026" and len(year.months) == 12 and year.months[2].name == "März"
    cells = {(m.name, c[0]): c for m in year.months for w in m.weeks for c in w if c}
    assert cells[("Juli", 20)][1] and cells[("Dezember", 3)][1:] == (True, True)
    assert not cells[("Juli", 21)][1] and not cells[("Dezember", 8)][1]
    assert sum(len(m.weeks) and sum(1 for w in m.weeks for c in w if c and c[1]) for m in year.months) == 5


@pytest.mark.parametrize("size", [(640, 384), (384, 640)])
@pytest.mark.parametrize("palette", ["bwr", "dark"])
def test_every_view_draws_at_the_asked_size(size, palette):
    """Each form of each view in both orientations; bwr holds three colours only."""
    from PIL import Image
    from hmbi.export import (build_days, build_month, build_year, render_agenda_png,
                             render_month_png, render_week_png, render_year_png)
    w, h = size
    pngs = [(render_agenda_png if h > w else render_week_png)(build_days(PAIRS, "UTC", THU, "en", n), w, h, palette)
            for n in (1, 3, 5, 7)]
    pngs += [render_month_png(build_month(PAIRS, "UTC", THU, "de"), w, h, palette),
             render_year_png(build_year(PAIRS, "UTC", THU, "ru"), w, h, palette)]
    for png in pngs:
        img = Image.open(io.BytesIO(png)).convert("RGB")
        assert img.size == size
        if palette == "bwr":
            colours = {c for _, c in img.getcolors(1 << 16)}
            assert colours <= {(255, 255, 255), (0, 0, 0), (255, 0, 0)}, colours


def test_agenda_folds_what_does_not_fit_into_a_count():
    from hmbi.export import build_days, render_agenda_png
    many = [_occ(f"Slot {k}", f"2026-12-03T{8 + k:02d}:00", minutes=30) for k in range(10)]
    png = render_agenda_png(build_days(many, "UTC", THU, "en", 7), 384, 640, "bwr")
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.fixture
def _display_owner(monkeypatch):
    """HMC's copy lists the test admin, which a display key's owner must be, and the pod secret
    HMBI_DISPLAY_KEY_TEST is that person's display key."""
    from hmbi import runtime
    monkeypatch.setenv("HMBI_DISPLAY_KEY_TEST", "hmbd_export-test-key")
    runtime.use({}, people=[{"handle": "test", "display": "Test User", "email": "", "level": "admin"}])
    yield
    runtime.use({})


VIEW_QUERIES = ["view=days&days=1", "view=days&days=3", "view=days&days=5", "view=days&days=7",
                "view=days", "view=month", "view=year"]


async def test_route_serves_every_view_in_both_orientations(raw_client, _display_owner):
    from PIL import Image
    made = {"key": "hmbd_export-test-key"}
    for query in VIEW_QUERIES:
        for w, h in ((640, 384), (384, 640)):
            for palette in ("bwr", "dark"):
                r = await raw_client.get(
                    f"/api/export/png?{query}&width={w}&height={h}&palette={palette}&key={made['key']}")
                assert r.status_code == 200, (query, w, h, palette, r.text)
                assert r.headers["content-type"] == "image/png"
                img = Image.open(io.BytesIO(r.content)).convert("RGB")
                assert img.size == (w, h), (query, palette)
                if palette == "bwr":
                    assert {c for _, c in img.getcolors(1 << 16)} <= {(255, 255, 255), (0, 0, 0), (255, 0, 0)}, query
    for bad in ("2", "0", "4", "6", "8", "-1", "x"):
        r = await raw_client.get(f"/api/export/png?view=days&days={bad}&key={made['key']}")
        assert r.status_code == 422, (bad, r.status_code)
