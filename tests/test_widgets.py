"""Widgets (contract 2.22, spec.md §11 `widgets`, hmbi/api/widgets.py): today's count and the
next events, the person's own only, every body checked with hmcontract's validator."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hmbi.api import widgets
from hmbi.models import Event
from tests.test_routing import _auth, hc, rt  # noqa: F401
from tests.test_views import _add, _clear, _person

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)


def _ev(i, title, start, **kw):
    e = Event(id=i, owner_id=1, title=title, dtstart=start, timezone="UTC", **kw)
    return start, e


def test_today_counts_the_day_and_the_list_starts_now():
    found = [_ev(1, "Gone", NOW - timedelta(hours=2)), _ev(2, "Dentist", NOW + timedelta(hours=3),
             location="Hauptstr. 1"), _ev(3, "Holiday", NOW.replace(hour=0), all_day=True),
             _ev(4, "Flight", NOW + timedelta(days=2))]
    body = widgets.cards(found, NOW, "en")
    assert hc.widgets_errors(body) == []
    today, nxt = body["cards"]
    assert nxt["role"] == "agenda" and "role" not in today, "a phone offers the agenda, not the count"
    assert today["data"]["value"] == "3" and today["data"]["unit"] == "today"
    assert today["data"]["note"] == "21.12 all day Holiday", "the all-day event of today is still to come"
    rows = nxt["data"]["rows"]
    assert [r["text"] for r in rows] == ["Holiday", "Dentist", "Flight"], "the past one is gone"
    assert rows[1]["sub"] == "21.12 13:00 · Hauptstr. 1" and rows[1]["uri"] == "hm://hmbi/event/2"


def test_nothing_ahead_is_no_card_and_russian_is_russian():
    assert widgets.cards([], NOW, "en") == {"cards": []}
    body = widgets.cards([_ev(5, "Отпуск", NOW + timedelta(days=3))], NOW, "ru")
    assert [c["id"] for c in body["cards"]] == ["next-events"]
    assert body["cards"][0]["title"]["ru"] == "Ближайшие события"


async def test_declared_refuses_a_stranger_and_shows_only_own_events(rt):  # noqa: F811
    doc = (await rt.get("/.well-known/hm-app.json")).json()
    assert doc["contract"] == "2.36" and doc["widgets"] == "api/hm/widgets"
    assert (await rt.get("/api/hm/widgets")).status_code == 401
    await _clear()
    soon = datetime.now(UTC) + timedelta(days=1)
    await _add(Event(owner_id=await _person(), title="Anna's", dtstart=soon, timezone="UTC"))
    anna = (await rt.get("/api/hm/widgets", headers=_auth("rt-anna"))).json()
    assert hc.widgets_errors(anna) == [] and anna["cards"][-1]["data"]["rows"][0]["text"] == "Anna's"
    ben = await rt.get("/api/hm/widgets", headers=_auth("rt-ben"))
    assert ben.status_code == 200 and ben.json() == {"cards": []}
