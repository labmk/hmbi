"""WAN publication pass, route inventory (hmkit blocks/security.md, hmbi#18).

Every route the app serves is called with NO session, as a tunnel caller, and each must refuse,
unless it is on PUBLIC with the reason it may answer anyone. Walks the
generated schema, not a sample, so a route added later is covered the day it
lands: that is the only form of this check that does not rot.
"""
import re

import pytest

from hmbi.main import app, fastapi_app

# path template -> why it may answer without a session
PUBLIC = {
    "/api/health": "blackbox probe, says ok/degraded only",
    "/api/healthz": "liveness",
    "/api/ping": "connection light, empty body, capped",
    "/api/version": "the version is readable signed out (hmkit guardrails §8b)",
    "/sw.js": "the service worker, no data",
    "/offline": "the offline page, no data",
    "/{full_path}": "the SPA shell; every API call it makes is gated",
    # /offline.js and /.well-known/hm-app.json are `include_in_schema=False`
    # (like /manifest.webmanifest and the root icon routes above them), so
    # `_routes()` never sees them — they are intentionally unauthenticated,
    # verified directly by mount-check/contract-check instead of here.
}
# A tunnel request carries CF-Connecting-IP with a GLOBAL address. Not a
# documentation range: is_global is false for those, so a test using one
# passes whether the gate works or not (hmkit blocks/security.md).
WAN = {"CF-Connecting-IP": "1.1.1.1", "X-Forwarded-For": "1.1.1.1"}
REFUSED = {401, 403, 404, 405, 409, 422, 429}


def _routes():
    for path, ops in fastapi_app.openapi()["paths"].items():
        for method in ops:
            yield method.upper(), path


def _fill(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


@pytest.mark.parametrize("method,path", sorted(_routes()))
async def test_every_route_refuses_without_a_session(raw_client, method, path):
    r = await raw_client.request(method, _fill(path), json={} if method != "GET" else None,
                                 headers={"X-Requested-With": "hmbi", **WAN})
    if path in PUBLIC:
        return
    assert r.status_code in REFUSED, f"{method} {path} answered {r.status_code} with no session"


def test_public_list_has_no_stale_entries():
    have = {p for _, p in _routes()}
    assert set(PUBLIC) <= have, set(PUBLIC) - have


# --- authorisation, not just authentication ----------------------------------

async def test_one_account_cannot_reach_anothers_items(client):
    """Account B guesses account A's ids: every answer is 404, never 403
    (existence is information) and never the item."""
    from tests.conftest import client_as
    ev = (await client.post("/api/events", json={"title": "A only", "dtstart": "2026-10-01T10:00:00"})).json()
    tk = (await client.post("/api/tasks", json={"title": "A task"})).json()
    rm = await client.post("/api/reminders", json={"event_id": ev["id"], "offset": "-PT1H", "channel": "in_view"})
    b = client_as("b-wan", "user")
    probes = [
        ("GET", f"/api/events/{ev['id']}"), ("PUT", f"/api/events/{ev['id']}"),
        ("DELETE", f"/api/events/{ev['id']}"),
        ("GET", f"/api/tasks/{tk['id']}"), ("PUT", f"/api/tasks/{tk['id']}"),
        ("DELETE", f"/api/tasks/{tk['id']}"), ("POST", f"/api/tasks/{tk['id']}/toggle"),
        ("POST", "/api/reminders"),
    ]
    if rm.status_code in (200, 201):
        probes.append(("DELETE", f"/api/reminders/{rm.json()['id']}"))
    for method, path in probes:
        body = ({"event_id": ev["id"], "offset": "-PT1H", "channel": "in_view"} if path == "/api/reminders"
                else {"title": "B was here", "dtstart": "2026-10-01T10:00:00"} if "/events/" in path
                else {"title": "B was here"})
        r = await b.request(method, path, json=body if method in ("PUT", "POST") else None)
        assert r.status_code == 404, f"{method} {path} as B: {r.status_code}"
    assert all(e["id"] != ev["id"] for e in (await b.get("/api/events")).json())
    assert all(t["id"] != tk["id"] for t in (await b.get("/api/tasks")).json())
    assert (await client.get(f"/api/events/{ev['id']}")).json()["title"] == "A only"


async def test_one_account_cannot_reach_anothers_proposals_or_rules(client):
    """The two kinds the first cross-account pass left out (docs/operations.md, "Publication").
    hmbi sits behind HMC's tunnel, so this line is a WAN prerequisite."""
    from sqlalchemy import select
    from hmbi.database import get_session
    from hmbi.models import Proposal, SourceType, User
    from tests.conftest import client_as
    me = (await client.get("/api/auth/me")).json()
    async with get_session() as s:
        a = (await s.execute(select(User).where(User.email == me["email"]))).scalar_one()
        p = Proposal(owner_id=a.id, kind="event", status="pending",
                     item={"title": "A only", "dtstart": "2026-10-01T18:00"},
                     provider="ollama", source_type=SourceType.UI)
        s.add(p)
        await s.commit()
        pid = p.id
    rule = await client.post("/api/reminder-rules", json={
        "name": "A rule", "offset": "-PT1H", "channel": "in_view"})
    assert rule.status_code == 201, rule.text
    rid = rule.json()["id"]
    b = client_as("b-rules", "user")
    for method, path, body in (
            ("POST", f"/api/proposals/{pid}/accept", {}), ("POST", f"/api/proposals/{pid}/reject", None),
            ("PATCH", f"/api/reminder-rules/{rid}", {"name": "B was here"}),
            ("DELETE", f"/api/reminder-rules/{rid}", None)):
        r = await b.request(method, path, json=body)
        assert r.status_code == 404, f"{method} {path} as B: {r.status_code}"
    assert all(x["id"] != pid for x in (await b.get("/api/proposals")).json())
    assert (await b.get("/api/proposals/count")).json() == {"pending": 0, "messages": 0, "total": 0}
    assert all(x["id"] != rid for x in (await b.get("/api/reminder-rules")).json())
    assert any(x["id"] == pid for x in (await client.get("/api/proposals")).json())
