"""Contract 1.8 routing (hmkit contract/spec.md §11, HMC#10 Part E):
ingest, resolve (and its DELETE, HMC's undo), search and the events feed.

Tokens are minted with the vendored `hmtoken` against a throwaway key, as in
test_governed.py. Calendar files are used for ingest because they become
proposals without a model, so nothing here needs one.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import delete, select

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "vendor" / "hmkit" / "tools"))
import hmcontract as hc  # noqa: E402
import hmtoken  # noqa: E402

from hmbi.database import get_session  # noqa: E402
from hmbi.models import Document, FeedEvent, Proposal, SourceType, User  # noqa: E402

SEED = b"routing test seed, exactly 32 b!"
KID, AUD = "rt-key-1", "https://hmc.example"

ICS = (b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:rt-1@test\r\n"
       b"DTSTART:20301104T090000Z\r\nDTEND:20301104T100000Z\r\nSUMMARY:Parents evening\r\n"
       b"END:VEVENT\r\nEND:VCALENDAR\r\n")


def _mint(sub, level="user"):
    # A person carries their level for hmbi (spec §3, contract 2.0); the governor's token is HMC's own.
    return hmtoken.issue(SEED, KID, "hmc", AUD, sub, apps=None if sub == "hmc" else {"hmbi": level})


def _auth(sub):
    return {"Authorization": f"Bearer {_mint(sub)}"}


@pytest.fixture
async def rt(monkeypatch):
    """No cookie, no CSRF header: exactly what HMC sends. Two people."""
    import hmbi.auth as auth_mod
    jwks = {"keys": [hmtoken.jwk(KID, hmtoken.public_key(SEED))]}
    monkeypatch.setenv("HMBI_HMC_JWKS", json.dumps(jwks))
    monkeypatch.setenv("HMBI_HMC_AUD", AUD)
    importlib.reload(auth_mod)
    async with get_session() as s:
        for name in ("rt-anna", "rt-ben"):
            if not (await s.execute(select(User).where(User.hmc_sub == name))).scalar_one_or_none():
                s.add(User(username=name, hmc_sub=name, display_name=name, role="user"))
        await s.commit()
    try:
        from httpx import ASGITransport, AsyncClient
        from hmbi.main import app
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c
    finally:
        async with get_session() as s:
            await s.execute(delete(Document))
            await s.execute(delete(FeedEvent))
            await s.execute(delete(Proposal))
            await s.commit()
        monkeypatch.undo()
        importlib.reload(auth_mod)


async def _ingest(c, sub="rt-anna", body=ICS, name="school.ics", ctype="text/calendar", **data):
    return await c.post("/api/hm/ingest", headers=_auth(sub),
                        files={"file": (name, body, ctype)}, data=data)


async def test_document_declares_1_8_routing(raw_client):
    doc = (await raw_client.get("/.well-known/hm-app.json")).json()
    assert doc["contract"] == "2.36"
    assert doc["profile"] == ["birth_date"]
    assert hc.routing_doc_errors(doc) == []
    assert doc["ingest"]["hints"] == ["schedule"] and doc["entities"] == ["document", "event", "occurrence", "task"]
    assert "classify" not in doc  # HMbi embeds no pictures


async def test_every_route_refuses_a_stranger(rt):
    for method, path in (("POST", "ingest"), ("GET", "resolve?uri=hm://hmbi/document/1"),
                         ("DELETE", "resolve?uri=hm://hmbi/document/1"),
                         ("GET", "search?q=x"), ("GET", "events"), ("GET", "badge")):
        r = await rt.request(method, f"/api/hm/{path}")
        assert r.status_code == 401, (method, path, r.status_code)


async def test_ingest_stores_once_and_answers_a_repeat_as_duplicate(rt):
    r = await _ingest(rt, hint="schedule", sha256=hashlib.sha256(ICS).hexdigest())
    assert r.status_code == 201, r.text
    assert hc.ingest_errors(r.json(), "hmbi") == []
    uri = r.json()["from"]["uri"]
    again = await _ingest(rt)
    assert again.status_code == 200 and again.json() == {**r.json(), "duplicate": True}
    # Another person's identical bytes are their own document.
    other = await _ingest(rt, sub="rt-ben")
    assert other.status_code == 201 and other.json()["from"]["uri"] != uri
    async with get_session() as s:
        anna = (await s.execute(select(User).where(User.hmc_sub == "rt-anna"))).scalar_one()
        queued = (await s.execute(select(Proposal).where(Proposal.owner_id == anna.id))).scalars().all()
    assert [p.item["title"] for p in queued] == ["Parents evening"]


async def test_ingest_refusals(rt):
    r = await rt.post("/api/hm/ingest", headers={**_auth("rt-anna"), "Content-Type": "application/json"},
                      content=b"{}")
    assert r.status_code == 415
    assert (await _ingest(rt, hint="booking")).status_code == 400
    assert (await _ingest(rt, sha256="0" * 64)).status_code == 400
    assert (await _ingest(rt, body=b"PK\x03\x04zip", name="a.zip", ctype="application/zip")).status_code == 415
    r = await rt.post("/api/hm/ingest", headers=_auth("rt-anna"), data={"hint": "schedule"},
                      files={"other": ("x", b"x")})
    assert r.status_code == 400


async def test_octet_stream_is_typed_by_its_bytes(rt):
    r = await _ingest(rt, name="noname", ctype="application/octet-stream")
    assert r.status_code == 201
    r = await _ingest(rt, body=b"\x00\x01\x02\xff" * 10, name="blob", ctype="application/octet-stream")
    assert r.status_code == 415


async def _pending():
    async with get_session() as s:
        return len((await s.execute(select(Proposal).where(Proposal.status == "pending"))).scalars().all())


async def test_resolve_and_undo(rt):
    # Other tests on this xdist worker may leave proposals pending: compare, not assume none.
    before = await _pending()
    uri = (await _ingest(rt, filename="letter from school.ics")).json()["from"]["uri"]
    r = await rt.get("/api/hm/resolve", params={"uri": uri}, headers=_auth("rt-anna"))
    assert r.status_code == 200 and hc.resolve_errors(r.json(), "hmbi", ["document", "event", "occurrence", "task"]) == []
    assert r.json()["label"] == "letter from school.ics" and r.json()["url"] == "review"
    # Somebody else's is not found, never forbidden; a malformed or foreign uri is 400.
    assert (await rt.get("/api/hm/resolve", params={"uri": uri}, headers=_auth("rt-ben"))).status_code == 404
    assert (await rt.get("/api/hm/resolve", params={"uri": "hm://hmtrip/trip/1"},
                         headers=_auth("rt-anna"))).status_code == 400
    assert (await rt.get("/api/hm/resolve", params={"uri": "hm://hmbi/document/abc"},
                         headers=_auth("rt-anna"))).status_code == 404
    assert (await rt.delete("/api/hm/resolve", params={"uri": uri}, headers=_auth("rt-ben"))).status_code == 404
    r = await rt.delete("/api/hm/resolve", params={"uri": uri}, headers=_auth("rt-anna"))
    assert r.status_code == 204
    assert (await rt.delete("/api/hm/resolve", params={"uri": uri}, headers=_auth("rt-anna"))).status_code == 404
    assert await _pending() == before


async def test_a_calendar_entry_is_seen_but_not_removed(rt):
    from hmbi.models import Event
    from hmbi.timeutil import utcnow
    async with get_session() as s:
        anna = (await s.execute(select(User).where(User.hmc_sub == "rt-anna"))).scalar_one()
        e = Event(owner_id=anna.id, title="Dentist", dtstart=utcnow())
        s.add(e)
        await s.commit()
        eid = e.id
    try:
        uri = f"hm://hmbi/event/{eid}"
        r = await rt.get("/api/hm/resolve", params={"uri": uri}, headers=_auth("rt-anna"))
        assert r.status_code == 200 and r.json()["url"] == f"events/{eid}/edit"
        assert (await rt.delete("/api/hm/resolve", params={"uri": uri}, headers=_auth("rt-anna"))).status_code == 403
        r = await rt.get("/api/hm/search", params={"q": "dent"}, headers=_auth("rt-anna"))
        assert [x["from"]["uri"] for x in r.json()["rows"]] == [uri]
        r = await rt.get("/api/hm/search", params={"q": "dent"}, headers=_auth("rt-ben"))
        assert r.json() == {"rows": [], "partial": False}
    finally:
        async with get_session() as s:
            await s.execute(delete(Event).where(Event.id == eid))
            await s.commit()


async def test_search(rt):
    await _ingest(rt, filename="Timetable autumn.ics")
    r = await rt.get("/api/hm/search", params={"q": "timetable"}, headers=_auth("rt-anna"))
    assert r.status_code == 200 and hc.search_errors(r.json(), "hmbi") == []
    assert [x["from"]["label"] for x in r.json()["rows"]] == ["Timetable autumn.ics"]
    assert (await rt.get("/api/hm/search", params={"q": " "}, headers=_auth("rt-anna"))).status_code == 400


async def test_events_feed(rt, client):
    gov = {"Authorization": f"Bearer {_mint('hmc')}"}
    client.cookies.set("hm_access", _mint("test", "admin"))     # `rt` swapped the verifying key
    assert (await rt.get("/api/hm/events", headers=_auth("rt-anna"))).status_code == 403
    start = (await rt.get("/api/hm/events", headers=gov)).json()["cursor"]
    uri = (await _ingest(rt)).json()["from"]["uri"]
    # The person's own upload in HMbi's UI is an event too, `via: ui`.
    up = await client.post("/api/upload/document", files={"file": ("own.ics", ICS.replace(b"rt-1", b"rt-2"),
                                                                   "text/calendar")})
    assert up.status_code == 200
    await rt.delete("/api/hm/resolve", params={"uri": uri}, headers=_auth("rt-anna"))
    r = await rt.get("/api/hm/events", params={"after": start}, headers=gov)
    assert r.status_code == 200 and hc.events_errors(r.json(), "hmbi") == []
    got = [(e["type"], e["via"], e["person"]) for e in r.json()["events"]]
    assert got == [("added", "ingest", "rt-anna"), ("added", "ui", "test"), ("removed", "ingest", "rt-anna")]
    assert r.json()["events"][0]["sha256"] == hashlib.sha256(ICS).hexdigest()
    again = await rt.get("/api/hm/events", params={"after": r.json()["cursor"]}, headers=gov)
    assert again.json() == {"events": [], "cursor": r.json()["cursor"]}
    assert (await rt.get("/api/hm/events", params={"after": "999999"}, headers=gov)).status_code == 400
    assert (await rt.get("/api/hm/events", params={"after": "x"}, headers=gov)).status_code == 400


async def test_a_document_id_is_never_reused(rt):
    """§11: a uri is never reused. Undo the newest, upload again: a new id."""
    first = (await _ingest(rt)).json()["from"]["uri"]
    assert (await rt.delete("/api/hm/resolve", params={"uri": first}, headers=_auth("rt-anna"))).status_code == 204
    second = (await _ingest(rt, body=ICS.replace(b"rt-1", b"rt-9"))).json()["from"]["uri"]
    assert second != first


async def _queue(sub, n, status="pending"):
    async with get_session() as s:
        who = (await s.execute(select(User).where(User.hmc_sub == sub))).scalar_one()
        rows = [Proposal(owner_id=who.id, kind="task", status=status, item={"title": f"t{i}"},
                         provider="none", source_type=SourceType.UI) for i in range(n)]
        s.add_all(rows)
        await s.commit()
        return [r.id for r in rows], who.id


async def test_badge_is_the_review_queue_and_reading_it_marks_nothing(rt):
    # hmkit#398 (contract 1.51, spec.md §11 badge): what HMC puts on HMbi's tile.
    from hmbi.models import SourceConfig, SourceMessage
    doc = (await rt.get("/.well-known/hm-app.json")).json()
    assert doc["badge"] == "api/hm/badge" and hc.validate(doc) == []
    assert (await rt.get("/api/hm/badge")).status_code == 401
    empty = await rt.get("/api/hm/badge", headers=_auth("rt-anna"))
    assert empty.status_code == 200 and empty.json() == {"items": []}
    ids, anna = await _queue("rt-anna", 2)
    await _queue("rt-anna", 1, status="rejected")            # decided: not waiting
    await _queue("rt-ben", 1)                                # someone else's
    async with get_session() as s:
        sc = SourceConfig(owner_id=anna, source_type=SourceType.SOURCE, config_key="rt-badge",
                          display_name="Invented source", ai_enabled=False)
        s.add(sc)
        await s.flush()
        for mid, st in (("letter <7>@school", "review"), ("done-1", "applied")):
            s.add(SourceMessage(config_id=sc.id, message_id=mid, revision_order=1, revision_token="r1",
                                input_hash="0" * 64, payload={"parts": []}, status=st))
        await s.commit()
        cid = sc.id
    try:
        first = (await rt.get("/api/hm/badge", headers=_auth("rt-anna"))).json()
        assert hc.badge_errors(first) == []
        msg = "m:" + hashlib.sha256(f"{cid}/letter <7>@school".encode()).hexdigest()[:32]
        assert first["items"] == [f"p:{ids[0]}", f"p:{ids[1]}", msg]
        assert (await rt.get("/api/hm/badge", headers=_auth("rt-anna"))).json() == first
        count = (await rt.get("/api/proposals/count", headers=_auth("rt-anna"))).json()
        assert count["total"] == len(first["items"]) == 3   # the Review tab's number
        assert (await rt.get("/api/hm/badge", headers=_auth("rt-ben"))).json()["items"] != first["items"]
        r = await rt.post(f"/api/proposals/{ids[0]}/reject", headers=_auth("rt-anna"))
        assert r.status_code == 200, r.text                 # the normal action clears it
        assert (await rt.get("/api/hm/badge", headers=_auth("rt-anna"))).json()["items"] == [f"p:{ids[1]}", msg]
    finally:
        async with get_session() as s:
            await s.execute(delete(SourceConfig).where(SourceConfig.id == cid))
            await s.commit()


async def test_icon_path_moves_with_the_drawing(raw_client, monkeypatch):
    # hmkit 6.02.2 (spec.md §1 icon): HMC and the phone cache the icon by URL.
    import hmbi.main as m
    monkeypatch.setattr(m, "_icon_hash", lambda name: "0123abcdef")
    doc = (await raw_client.get("/.well-known/hm-app.json")).json()
    assert doc["icon"] == "icon-192.0123abcdef.png"
    monkeypatch.setattr(m, "_icon_hash", lambda name: None)
    assert (await raw_client.get("/.well-known/hm-app.json")).json()["icon"] == "icon-192.png"
