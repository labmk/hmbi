"""The news carrier hm-news/1 through `ingest` (contract 2.6, hmkit spec.md §11): filed as an event
keyed on the topic, the newest `published` wins, an invalid carrier is refused and nothing stored.
The fixture is invented; no model is involved (the carrier is not read, only filed)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from hmbi import news
from hmbi.database import get_session
from hmbi.models import Event
from tests.test_routing import _auth, hc, rt  # noqa: F401  (rt is the routing fixture)

CARRIER = json.loads((Path(__file__).parent / "fixtures" / "news_topic.json").read_text())
TOPIC = CARRIER["topic"]


@pytest.fixture
async def nw(rt):  # noqa: F811
    yield rt
    async with get_session() as s:
        await s.execute(delete(Event).where(Event.source_ref == news.SOURCE_REF))
        await s.commit()


async def _send(c, doc, sub="rt-anna", ctype=news.TYPE):
    body = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
    return await c.post("/api/hm/ingest", headers=_auth(sub), files={"file": ("topic.json", body, ctype)})


async def _stored():
    async with get_session() as s:
        return (await s.execute(select(Event).where(Event.source_ref == news.SOURCE_REF)
                                .order_by(Event.id))).scalars().all()


async def test_news_ingest_files_the_topic_as_an_event(nw):
    doc = (await nw.get("/.well-known/hm-app.json")).json()
    assert news.TYPE in doc["ingest"]["accepts"] and hc.routing_doc_errors(doc) == []
    r = await _send(nw, CARRIER)
    assert r.status_code == 201, r.text
    assert hc.ingest_errors(r.json(), "hmbi") == [] and r.json()["duplicate"] is False
    (row,) = await _stored()
    assert r.json()["from"]["uri"] == f"hm://hmbi/event/{row.id}"
    assert row.title == CARRIER["headline"] and row.location == "Testville"
    assert int(row.dtstart.timestamp()) == CARRIER["published"]
    assert row.source_event_key == TOPIC and row.extracted_by is None
    for s in CARRIER["sources"]:
        assert s["url"] in row.description
    assert news.MACHINE_NOTE in row.description
    assert row.raw_payload["sources"] == CARRIER["sources"]
    # A person, not the topic, sees it through resolve; the undo removes only this event.
    got = await nw.get("/api/hm/resolve", params={"uri": r.json()["from"]["uri"]}, headers=_auth("rt-anna"))
    assert got.status_code == 200
    gone = await nw.delete("/api/hm/resolve", params={"uri": r.json()["from"]["uri"]}, headers=_auth("rt-anna"))
    assert gone.status_code == 204 and await _stored() == []


async def test_news_ingest_keeps_the_newest_published_per_topic(nw):
    first = await _send(nw, CARRIER)
    # The same or an older digest is a no-op, answered as a duplicate.
    for published in (CARRIER["published"], CARRIER["published"] - 60):
        again = await _send(nw, {**CARRIER, "published": published, "headline": "Older headline"})
        assert again.status_code == 200 and again.json() == {**first.json(), "duplicate": True}
    assert [r.title for r in await _stored()] == [CARRIER["headline"]]
    # A newer digest replaces the record in place.
    newer = {**CARRIER, "published": CARRIER["published"] + 3600, "headline": "Festival extended",
             "machine_written": False, "sources": CARRIER["sources"][:1]}
    r = await _send(nw, newer)
    assert r.status_code == 201 and r.json()["from"]["uri"] == first.json()["from"]["uri"]
    (row,) = await _stored()
    assert row.title == "Festival extended" and int(row.dtstart.timestamp()) == newer["published"]
    assert news.MACHINE_NOTE not in row.description and "programme" not in row.description
    # Another topic, and another person's same topic, are their own events.
    await _send(nw, {**CARRIER, "topic": "hm://hmnews/topic/9002"})
    await _send(nw, CARRIER, sub="rt-ben")
    assert len(await _stored()) == 3


async def test_news_ingest_refuses_an_invalid_carrier_and_stores_nothing(nw):
    broken = [{**CARRIER, "schema": "hm-news/2"},
              {k: v for k, v in CARRIER.items() if k != "sources"},
              {**CARRIER, "sources": [{"title": "x", "url": "ftp://example.org/a", "feed": "f"}]},
              {**CARRIER, "headline": "h" * 201},
              {**CARRIER, "published": "1796900000"}]
    for doc in broken:
        assert hc.news_errors(doc), doc
        assert news.errors(doc), doc  # the shipped copy of the rules refuses it too
        r = await _send(nw, doc)
        assert r.status_code == 400, (r.status_code, r.text)
    assert (await _send(nw, b"not json")).status_code == 400
    assert (await _send(nw, b"x" * (news.MAX_BYTES + 1))).status_code == 413
    assert await _stored() == []


def test_news_ingest_rules_agree_with_the_contract_validator():
    assert hc.news_errors(CARRIER) == [] and news.errors(CARRIER) == []
    for doc in ({**CARRIER, "kind": "Bad"}, {**CARRIER, "who": ["a"] * 6}, {**CARRIER, "where": ""},
                {**CARRIER, "language": "eng"}, {**CARRIER, "topic": "x"}, []):
        assert bool(news.errors(doc)) == bool(hc.news_errors(doc)), doc
