"""Information sources as plugins (hmbi#54, docs/architecture.md, "Sources")."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from hmbi import sources
from hmbi.database import get_session
from hmbi.models import Event, SourceConfig, SourceType
from hmbi.netguard import Fetched
from tests.test_stage_b import _soon, cal, vevent

HERE = Path(sources.__file__).parent


def test_every_built_in_descriptor_loads():
    reg = sources.registry()
    assert {"caldav", "ics_feed"} <= set(reg)
    for sid, src in reg.items():
        sources.check(json.loads((HERE / sid / "source.json").read_text()), sid)
        assert callable(src.fetch)
    # CalDAV keeps its rows: no existing event changes source_type or ref
    assert reg["caldav"].source_type is SourceType.CALDAV and reg["caldav"].config_key == "posteo_caldav"
    assert reg["ics_feed"].source_type is SourceType.SOURCE


@pytest.mark.parametrize("bad,why", [
    ({"schema": "x"}, "schema"),
    ({"id": "other"}, "directory name"),
    ({"every": 10}, "at least 300"),
    ({"lands": "review"}, "review needs a bool setting"),
    ({"lands": "inbox"}, "direct or review"),
    ({"source_type": "NOPE"}, "SourceType"),
    ({"settings": [{"key": "k", "type": "file", "label": {"en": "K"}}]}, "type"),
    ({"settings": [{"key": "p", "type": "secret", "default": "x", "label": {"en": "P"}}]}, "no default"),
    ({"name": {"ru": "только"}}, "with en"),
    ({"surprise": 1}, "unknown keys"),
])
def test_a_bad_descriptor_is_refused_by_name(bad, why):
    doc = json.loads((HERE / "ics_feed" / "source.json").read_text())
    doc.update(bad)
    with pytest.raises(sources.BadDescriptor, match=why):
        sources.check(doc, "ics_feed")


@pytest.fixture
def public_dns(monkeypatch):
    import hmbi.netguard as ng

    async def _public(host, port):
        return "185.67.36.1"
    monkeypatch.setattr(ng, "_resolve_public", _public)  # no DNS in the test


async def test_the_form_is_the_descriptor(client, public_dns):
    got = (await client.get("/api/sources")).json()["sources"]
    feed = next(s for s in got if s["source"]["id"] == "ics_feed")
    assert feed["configured"] is False and feed["source"]["settings"][0]["key"] == "url"
    assert (await client.put("/api/sources/ics_feed/config", json={})).status_code == 422
    assert (await client.put("/api/sources/ics_feed/config",
                             json={"url": "http://example.org/a.ics"})).status_code == 422
    assert (await client.put("/api/sources/ics_feed/config",
                             json={"url": "https://x.org/a.ics", "extra": 1})).status_code == 422
    r = await client.put("/api/sources/ics_feed/config", json={"url": "webcal://school.example/holidays.ics"})
    assert r.status_code == 200, r.text
    assert r.json()["values"]["url"] == "https://school.example/holidays.ics"
    assert (await client.put("/api/sources/nope/config", json={})).status_code == 404


async def test_a_secret_is_sealed_and_never_sent_back(client, public_dns):
    r = await client.put("/api/sources/caldav/config", json={"username": "u@posteo.de", "password": "sekrit"})
    assert r.status_code == 200, r.text
    assert "sekrit" not in r.text and r.json()["values"]["password_set"] is True
    assert r.json()["values"]["url"] == "https://posteo.de:8443/"  # the descriptor's default
    # resave without the password keeps it; "" is refused, it is required
    assert (await client.put("/api/sources/caldav/config", json={"username": "u2"})).status_code == 200
    assert (await client.put("/api/sources/caldav/config", json={"password": ""})).status_code == 422
    async with get_session() as s:
        sc = (await s.execute(select(SourceConfig).where(SourceConfig.config_key == "posteo_caldav"))).scalars().one()
        assert sc.settings["password"].startswith("sealed:v1:") and sc.settings["username"] == "u2"
    # the same row the CalDAV page reads
    assert (await client.get("/api/caldav/config")).json()["username"] == "u2"


def _mine():
    return select(Event).where(Event.source_type == SourceType.SOURCE)


async def test_a_feed_syncs_deletes_what_it_dropped_and_keeps_a_person_s_edit(client, public_dns, monkeypatch):
    from hmbi.sources import ics_feed
    served = [vevent("keep", _soon(3)), vevent("gone", _soon(4)), vevent("edited", _soon(5))]

    async def fake(method, url, **kw):
        assert url == "https://school.example/h.ics" and kw["https_only"]
        return Fetched(url, "text/calendar", cal(*served), 200)
    monkeypatch.setattr(ics_feed, "request_public", fake)
    assert (await client.put("/api/sources/ics_feed/config",
                             json={"url": "https://school.example/h.ics"})).status_code == 200
    r = (await client.post("/api/sources/ics_feed/sync")).json()
    assert r["ok"] and r["created"] == 3, r
    async with get_session() as s:
        e = (await s.execute(select(Event).where(Event.uid == "edited"))).scalar_one()
        assert e.source_type is SourceType.SOURCE and e.source_ref.startswith("ics_feed:")
        e.human_edited, e.title = True, "by hand"
        await s.commit()
    served[1:] = []
    r = (await client.post("/api/sources/ics_feed/sync")).json()
    assert r["deleted"] == 1, r
    async with get_session() as s:
        assert sorted(e.uid for e in (await s.execute(_mine())).scalars()) == ["edited", "keep"]

    async def down(method, url, **kw):
        return Fetched(url, "text/html", b"<html>maintenance</html>", 503)
    monkeypatch.setattr(ics_feed, "request_public", down)
    r = (await client.post("/api/sources/ics_feed/sync")).json()
    assert r == {"ok": False, "error": "the feed answered HTTP 503"}
    async with get_session() as s:
        assert len((await s.execute(_mine())).scalars().all()) == 2  # nothing moved

    # removing the feed takes its events, not the one a person edited
    assert (await client.delete("/api/sources/ics_feed/config")).status_code == 200
    async with get_session() as s:
        assert [e.uid for e in (await s.execute(_mine())).scalars()] == ["edited"]


async def test_the_scheduler_honours_each_source_s_interval():
    from datetime import timedelta
    from hmbi.timeutil import utcnow
    src = sources.get("ics_feed")
    sc = SourceConfig(last_sync=None)
    now = utcnow()
    assert sources.due(src, sc, now)
    sc.last_sync = now - timedelta(seconds=src.every - 5)
    assert not sources.due(src, sc, now)
    sc.last_sync = now - timedelta(seconds=src.every)
    assert sources.due(src, sc, now)


async def test_a_connection_asks_whom_it_concerns_and_tags_what_it_brings(client, public_dns, monkeypatch):
    """Contract 2.1 household: a parent's login names the
    children it covers; the owner when nobody is chosen; a handle HMC does not hold is dropped;
    a change re-tags what the connection already brought in."""
    from hmbi import runtime
    from hmbi.sources import ics_feed

    async def fake(method, url, **kw):
        return Fetched(url, "text/calendar", cal(vevent("term", _soon(3))), 200)
    monkeypatch.setattr(ics_feed, "request_public", fake)
    runtime.use({}, household=[{"handle": "test", "display": "Tess", "sign_in": True},
                               {"handle": "kid", "display": "Kim", "sign_in": False}])
    try:
        got = (await client.get("/api/sources/household")).json()
        assert got["me"] == "test" and {"handle": "kid", "display": "Kim", "sign_in": False} in got["household"]
        r = await client.put("/api/sources/ics_feed/config",
                             json={"url": "https://school.example/h.ics", "concerns": ["kid", "ghost"]})
        assert r.status_code == 200 and r.json()["concerns"] == ["kid"]
        assert (await client.post("/api/sources/ics_feed/sync")).json()["ok"]
        async with get_session() as s:
            assert (await s.execute(_term())).scalar_one().concerns == ["kid"]
        r = await client.put("/api/sources/ics_feed/config", json={"url": "https://school.example/h.ics"})
        assert r.json()["concerns"] == ["kid"]  # absent keeps the answer
        r = await client.put("/api/sources/ics_feed/config",
                             json={"url": "https://school.example/h.ics", "concerns": []})
        assert r.json()["concerns"] == ["test"]  # nobody chosen: the owner
        async with get_session() as s:
            assert (await s.execute(_term())).scalar_one().concerns == ["test"]
        assert (await client.put("/api/sources/ics_feed/config",
                                 json={"url": "https://school.example/h.ics", "concerns": "kid"})).status_code == 422
    finally:
        runtime.use({})
        await client.delete("/api/sources/ics_feed/config")


def _term():
    return select(Event).where(Event.uid == "term")
