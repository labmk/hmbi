"""The carried copy (contract 2.25 §16, hmbi/carried.py, hmbi/stage.py, hmbi/api/sync.py): the
walk and its paging, the occurrences' window, the tombstones, the write headers and the staged
files, each as a phone sends them (a Bearer token, no cookie)."""
from __future__ import annotations

import hashlib
import time
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text

from hmbi import carried, documents
from hmbi.database import get_session
from hmbi.models import Document, Event, IngestJob, Proposal, SyncLog, User
from tests.test_routing import _auth, rt  # noqa: F401

ICS = (b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:sync-1@test\r\n"
       b"DTSTART:20300301T090000Z\r\nDTEND:20300301T100000Z\r\nSUMMARY:Parents' evening\r\n"
       b"END:VEVENT\r\nEND:VCALENDAR\r\n")


async def _person(sub: str) -> int:
    async with get_session() as s:
        u = (await s.execute(select(User).where(User.hmc_sub == sub))).scalar_one_or_none()
        if u is None:
            u = User(username=sub, hmc_sub=sub, display_name=sub, role="user")
            s.add(u)
            await s.commit()
        return u.id


async def _walk(rt, sub, since=None, limit=2):  # noqa: F811
    """Every page of one walk: (as_of, changes)."""
    params, out, as_of = {"limit": str(limit)}, [], None
    if since is not None:
        params["since"] = str(since)
    while True:
        r = await rt.get("/api/hm/sync", params=params, headers=_auth(sub))
        assert r.status_code == 200, r.text
        body = r.json()
        assert as_of in (None, body["as_of"])
        as_of = body["as_of"]
        out += body["changes"]
        if body["next"] is None:
            return as_of, out
        params = {"after": body["next"], "limit": str(limit)}


async def test_declared(rt):  # noqa: F811
    doc = (await rt.get("/.well-known/hm-app.json")).json()
    assert doc["contract"] == "2.36" and doc["sync"] == carried.declaration()
    assert doc["sync"]["window"] == {"occurrence": carried.WINDOW_DAYS}
    assert (await rt.get("/api/hm/sync")).status_code == 401


async def test_snapshot_changes_and_tombstones(rt):  # noqa: F811
    me = await _person("sy-cara")
    await _person("sy-dan")
    h = _auth("sy-cara")
    soon = (datetime.now(UTC) + timedelta(days=30)).replace(microsecond=0).isoformat()
    r = await rt.post("/api/hm/items/event", headers=h, json={"title": "Dentist", "start": soon})
    ev = r.json()["id"]
    task = (await rt.post("/api/hm/items/task", headers=h, json={"title": "Forms"})).json()["id"]
    async with get_session() as s:
        user = await s.get(User, me)
        doc, _ = await documents.record(s, user, "letter.ics", ICS, "text/calendar", "ui")
        await s.commit()
    app = documents.app()
    as_of, changes = await _walk(rt, "sy-cara")
    got = {c["uri"]: c for c in changes}
    assert {f"hm://{app}/event/{ev}", f"hm://{app}/task/{task}", f"hm://{app}/document/{doc.id}"} <= set(got)
    occ = [u for u in got if u.startswith(f"hm://{app}/occurrence/{ev}.")]
    assert len(occ) == 1 and got[occ[0]]["item"]["event"] == f"hm://{app}/event/{ev}"
    res = got[f"hm://{app}/document/{doc.id}"]["resources"]
    assert res == [{"path": f"api/hm/items/document/{doc.id}/original", "sha256": hashlib.sha256(ICS).hexdigest(),
                    "bytes": len(ICS), "mime": "text/calendar", "optional": False}]
    assert (await _walk(rt, "sy-dan"))[1] == []   # another person's items never reach them

    # An edit is one change; a delete is a tombstone for the event and its occurrence.
    assert (await rt.patch(f"/api/hm/items/task/{task}", headers=h, json={"completed": True})).status_code == 200
    assert (await rt.delete(f"/api/hm/items/event/{ev}", headers=h)).status_code == 204
    as_of2, since = await _walk(rt, "sy-cara", since=as_of)
    assert as_of2 > as_of
    assert {c["uri"] for c in since if not c.get("deleted")} == {f"hm://{app}/task/{task}"}
    assert {c["uri"] for c in since if c.get("deleted")} == {f"hm://{app}/event/{ev}", occ[0]}
    assert (await _walk(rt, "sy-cara", since=as_of2))[1] == []

    # a cursor this database never handed out is from a time a restore undid, ahead of the log or not
    for lost in (as_of2 + 1000, as_of2 - 1):
        assert (await rt.get("/api/hm/sync", params={"since": str(lost)}, headers=h)).status_code == 410
    assert (await rt.get("/api/hm/sync", params={"after": f"{as_of2 - 1}.0."}, headers=h)).status_code == 410
    for bad in ({"since": "abc"}, {"after": "x"}, {"limit": "0"}, {"limit": "501"}):
        assert (await rt.get("/api/hm/sync", params=bad, headers=h)).status_code == 400, bad


async def test_occurrences_are_the_window_and_follow_their_event(rt):  # noqa: F811
    me = await _person("sy-erin")
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(days=800)
    async with get_session() as s:
        e = Event(owner_id=me, title="Swimming", dtstart=start, dtend=start + timedelta(hours=1),
                  timezone="UTC", rrule="FREQ=WEEKLY")
        s.add(e)
        await s.commit()
        eid = e.id
    as_of, changes = await _walk(rt, "sy-erin", limit=500)
    occ = sorted(int(c["uri"].rsplit(".", 1)[1]) for c in changes if "/occurrence/" in c["uri"])
    floor = datetime.now(UTC) - timedelta(days=carried.WINDOW_DAYS)
    assert 100 <= len(occ) <= 112 and datetime.fromtimestamp(occ[0], UTC) >= floor - timedelta(days=1)

    # A date taken out is one tombstone; a new title moves every occurrence the window holds.
    dropped = occ[-3]
    async with get_session() as s:
        e = await s.get(Event, eid)
        e.exdates = [datetime.fromtimestamp(dropped, UTC).isoformat()]
        await s.commit()
    as_of2, since = await _walk(rt, "sy-erin", since=as_of, limit=500)
    gone = [c for c in since if c.get("deleted")]
    assert [c["uri"].rsplit(".", 1)[1] for c in gone] == [str(dropped)]
    async with get_session() as s:
        (await s.get(Event, eid)).title = "Swimming lesson"
        await s.commit()
    _, since = await _walk(rt, "sy-erin", since=as_of2, limit=500)
    moved = [c for c in since if "/occurrence/" in c["uri"]]
    assert len(moved) == len(occ) - 1 and all(c["item"]["title"] == "Swimming lesson" for c in moved)


async def test_if_match_etag_and_location(rt):  # noqa: F811
    await _person("sy-finn")
    await _person("sy-gail")
    h = _auth("sy-finn")
    r = await rt.post("/api/hm/items/task", headers=h, json={"title": "Pack"})
    tid = r.json()["id"]
    assert r.headers["location"] == f"hm://{documents.app()}/task/{tid}"
    first = r.headers["etag"]
    r = await rt.patch(f"/api/hm/items/task/{tid}", headers={**h, "If-Match": first}, json={"title": "Pack bags"})
    assert r.status_code == 200 and r.headers["etag"] != first
    r = await rt.patch(f"/api/hm/items/task/{tid}", headers={**h, "If-Match": first}, json={"title": "Lost"})
    assert r.status_code == 412 and r.json()["current"]["title"] == "Pack bags"
    assert f'"{r.json()["rev"]}"' == r.headers["etag"]
    assert (await rt.patch(f"/api/hm/items/task/{tid}", headers={**h, "If-Match": "7"},
                           json={"title": "x"})).status_code == 400
    r = await rt.delete(f"/api/hm/items/task/{tid}", headers={**h, "If-Match": r.headers["etag"]})
    assert r.status_code == 204 and r.headers["etag"]
    r = await rt.patch(f"/api/hm/items/task/{tid}", headers={**h, "If-Match": '"1"'}, json={"title": "x"})
    assert r.status_code == 410 and r.json()["tombstone"]["deleted"] is True
    r = await rt.patch(f"/api/hm/items/task/{tid}", headers={**_auth("sy-gail"), "If-Match": '"1"'},
                       json={"title": "x"})
    assert r.status_code == 404   # someone else's item stays unknown, deleted or not


async def test_a_repeated_operation_runs_once(rt):  # noqa: F811
    me = await _person("sy-hana")
    key = {"Idempotency-Key": str(uuid.uuid4())}
    h = {**_auth("sy-hana"), **key}
    a = await rt.post("/api/hm/items/task", headers=h, json={"title": "Once"})
    b = await rt.post("/api/hm/items/task", headers=_auth("sy-hana") | key, json={"title": "Once"})
    assert a.status_code == b.status_code == 201 and a.json() == b.json()
    assert a.headers["location"] == b.headers["location"] and a.headers["etag"] == b.headers["etag"]
    async with get_session() as s:
        from hmbi.models import Task
        assert len((await s.execute(select(Task).where(Task.owner_id == me, Task.title == "Once"))).all()) == 1
    r = await rt.post("/api/hm/items/task", headers=_auth("sy-hana") | key, json={"title": "Other"})
    assert r.status_code == 409


async def test_a_staged_file_becomes_one_document(rt):  # noqa: F811
    me = await _person("sy-ivo")
    h = _auth("sy-ivo")
    sid, sha = str(uuid.uuid4()), hashlib.sha256(ICS).hexdigest()
    put = lambda data, digest: rt.put(f"/api/hm/stage/{sid}", headers=h, data={"sha256": digest},  # noqa: E731
                                      files={"file": ("school.ics", data, "text/calendar")})
    r = await put(ICS, sha)
    assert r.status_code == 201 and r.json()["attached"] is None and r.json()["bytes"] == len(ICS)
    assert (await put(ICS, sha)).status_code == 200
    assert (await put(b"other", hashlib.sha256(b"other").hexdigest())).status_code == 409
    assert (await put(ICS, "0" * 64)).status_code == 400
    assert (await rt.get(f"/api/hm/stage/{sid}", headers=h)).status_code == 200
    assert (await rt.get(f"/api/hm/stage/{sid}", headers=_auth("rt-ben"))).status_code == 404
    assert (await rt.put(f"/api/hm/stage/{sid}", headers=h, json={})).status_code == 415

    assert (await rt.post("/api/hm/items/document", headers=h, json={"file": str(uuid.uuid4())})).status_code == 400
    r = await rt.post("/api/hm/items/document", headers=h, json={"file": sid})
    assert r.status_code == 201, r.text
    did = r.json()["id"]
    assert r.headers["location"] == f"hm://{documents.app()}/document/{did}" and r.headers["etag"]
    stage = (await rt.get(f"/api/hm/stage/{sid}", headers=h)).json()
    assert stage["attached"] == r.headers["location"]
    assert (await rt.post("/api/hm/items/document", headers=h, json={"file": sid})).status_code == 409
    assert (await rt.delete(f"/api/hm/stage/{sid}", headers=h)).status_code == 409

    # The reading is a job: an .ics needs no model, so its event lands in review.
    from hmbi.api.sync import run_document_job
    async with get_session() as s:
        job = (await s.execute(select(IngestJob).where(IngestJob.dedupe_key == f"stage:{me}:{sid}"))).scalar_one()
        assert (await s.get(Document, int(did))).owner_id == me
    await run_document_job(job.payload)
    async with get_session() as s:
        assert (await s.execute(select(Proposal).where(Proposal.owner_id == me))).scalars().first() is not None

    other = str(uuid.uuid4())
    await rt.put(f"/api/hm/stage/{other}", headers=h, data={"sha256": hashlib.sha256(b"x").hexdigest()},
                 files={"file": ("x.bin", b"x", "application/octet-stream")})
    assert (await rt.post("/api/hm/items/document", headers=h, json={"file": other})).status_code == 400
    assert (await rt.delete(f"/api/hm/stage/{other}", headers=h)).status_code == 204
    assert (await rt.get(f"/api/hm/stage/{other}", headers=h)).status_code == 404


async def test_every_item_has_its_log_row_after_a_start():
    """`carried.install` gives a row to every item made before the triggers, once."""
    from hmbi.database import engine
    async with engine.begin() as conn:
        await carried.install(conn)
        before = int(time.time() * 1000)
        assert await carried.install(conn) == 0
        seq = (await conn.execute(text("SELECT seq FROM sqlite_sequence WHERE name = 'sync_log'"))).scalar()
        assert seq >= before   # no rev of a time a restore undid is used again
    async with get_session() as s:
        logged = {u for (u,) in (await s.execute(select(SyncLog.uri))).all()}
        events = {f"event/{i}" for (i,) in (await s.execute(select(Event.id))).all()}
    assert events <= logged


async def test_an_id_is_used_once(rt):  # noqa: F811
    """A deleted event's id under somebody else would take its tombstone and fail their walk."""
    first, second = await _person("sy-first"), await _person("sy-second")
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(days=1)

    async def add(owner: int, title: str) -> int:
        async with get_session() as s:
            e = Event(owner_id=owner, title=title, dtstart=start, dtend=start + timedelta(hours=1), timezone="UTC")
            s.add(e)
            await s.commit()
            return e.id
    eid = await add(first, "Dentist")
    as_of, _ = await _walk(rt, "sy-first")
    async with get_session() as s:
        await s.delete(await s.get(Event, eid))
        await s.commit()
    assert await add(second, "Choir") > eid
    _, theirs = await _walk(rt, "sy-second")
    assert any("/occurrence/" in c["uri"] for c in theirs)
    _, since = await _walk(rt, "sy-first", since=as_of)
    assert any(c.get("deleted") and c["uri"].endswith(f"/event/{eid}") for c in since)


def test_the_id_migration_keeps_rows_and_starts_above_the_log(tmp_path, monkeypatch):
    import sqlite3

    from hmbi import migrations
    path = str(tmp_path / "old.db")
    every = migrations.MIGRATIONS
    monkeypatch.setattr(migrations, "MIGRATIONS", every[:19])
    monkeypatch.setattr(migrations, "LATEST", 19)
    migrations.migrate(path)
    db = sqlite3.connect(path)

    def row(table: str, **values) -> None:
        """One row with every other required column filled by its type."""
        for _, name, kind, required, default, pk in db.execute(f"PRAGMA table_info({table})").fetchall():
            if required and default is None and not pk and name not in values:
                values[name] = 0 if kind in ("INTEGER", "BOOLEAN") else "2026-01-01 00:00:00"
        db.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                   tuple(values.values()))
    row("users", id=1)
    row("events", id=4, owner_id=1, title="Dentist", lesson=1)
    row("tasks", id=2, owner_id=1, title="Pack")
    row("reminders", id=3, owner_id=1, event_id=4)
    row("sync_log", uri="event/9", owner_id=1, deleted=1)
    row("occurrence_marks", event_id=9, owner_id=1)
    db.commit()
    before = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index' ORDER BY name")]
    db.close()
    monkeypatch.setattr(migrations, "MIGRATIONS", every)
    monkeypatch.setattr(migrations, "LATEST", len(every))
    migrations.migrate(path)
    db = sqlite3.connect(path)
    assert db.execute("SELECT id, title, lesson FROM events").fetchall() == [(4, "Dentist", 1)]
    assert db.execute("SELECT id, title FROM tasks").fetchall() == [(2, "Pack")]
    assert db.execute("SELECT event_id FROM reminders").fetchall() == [(4,)]
    assert db.execute("SELECT count(*) FROM occurrence_marks").fetchone() == (0,)
    assert dict(db.execute("SELECT name, seq FROM sqlite_sequence WHERE name IN ('events', 'tasks')")) == \
        {"events": 9, "tasks": 2}
    assert [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index' ORDER BY name")] == before
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
