"""Contract 1.13 views (vendor/hmkit/contract/spec.md §13, hmbi/api/views.py):
the document, each kind's list and its paging, the detail, the edit and the
delete, each as the person HMC calls as (no cookie, a Bearer token).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from hmbi.api import views
from hmbi.database import get_session
from hmbi.models import Document, Event, Task, User
from hmbi.timeutil import utcnow
from tests.test_routing import _auth, _ingest, hc, rt  # noqa: F401

APP_DOC = {"app": "hmbi", "entities": ["document", "event", "occurrence", "task"],
           "sync": {"url": "api/hm/sync", "kinds": ["occurrence", "event", "task", "document"],
                    "stage": "api/hm/stage"}}


def _entity(kind):
    return next(e for e in views.document()["entities"] if e["kind"] == kind)


async def _person(name="rt-anna"):
    async with get_session() as s:
        return (await s.execute(select(User).where(User.hmc_sub == name))).scalar_one().id


async def _add(*rows):
    async with get_session() as s:
        s.add_all(rows)
        await s.commit()
        return [r.id for r in rows]


async def _clear():
    async with get_session() as s:
        await s.execute(delete(Event))
        await s.execute(delete(Task))
        await s.commit()


def test_document_passes_hmkit():
    assert hc.views_errors(views.document(), APP_DOC) == []


async def test_declared_and_served(rt):  # noqa: F811
    app_doc = (await rt.get("/.well-known/hm-app.json")).json()
    assert app_doc["contract"] == "2.36" and app_doc["views"] == "api/hm/views"
    r = await rt.get("/api/hm/views", headers=_auth("rt-anna"))
    assert r.status_code == 200 and hc.views_errors(r.json(), app_doc) == []

    forms = {(entity["kind"], action["id"]): {field["key"]: field for field in action["form"]}
             for entity in r.json()["entities"] for action in entity.get("actions", []) if "form" in action}
    assert set(forms) == {("event", "new"), ("event", "edit"), ("task", "new"),
                          ("task", "edit"), ("document", "new")}
    for form in forms.values():
        for field in form.values():
            assert field["labels"]["en"] == field["label"]
            assert set(field["labels"]) == {"en", "de", "ru"}
            if "help" in field:
                assert field["helps"]["en"] == field["help"]
                assert set(field["helps"]) == {"en", "de", "ru"}

    event_repeat = forms["event", "new"]["repeat"]
    assert set(event_repeat["choices_texts"]) == set(event_repeat["choices"])
    assert event_repeat["choices_texts"]["biweekly"] == {
        "en": "Every two weeks", "de": "Alle zwei Wochen", "ru": "Каждые две недели",
    }
    assert forms["document", "new"]["file"]["labels"] == {"en": "File", "de": "Datei", "ru": "Файл"}


async def test_every_route_refuses_a_stranger(rt):  # noqa: F811
    for method, path in (("GET", "views"), ("GET", "items/event"), ("GET", "items/task/1"),
                         ("PATCH", "items/task/1"), ("DELETE", "items/document/1")):
        r = await rt.request(method, f"/api/hm/{path}")
        assert r.status_code == 401, (method, path, r.status_code)


async def test_events_page_by_start_and_stay_the_owners(rt):  # noqa: F811
    anna, ben = await _person(), await _person("rt-ben")
    t0 = utcnow().replace(microsecond=0)
    try:
        # Two start together: the keyset must still walk past both.
        ids = await _add(Event(owner_id=anna, title="A", dtstart=t0, timezone="Europe/Berlin"),
                         Event(owner_id=anna, title="B", dtstart=t0 + timedelta(days=1),
                               timezone="Europe/Berlin", location="School"),
                         Event(owner_id=anna, title="C", dtstart=t0, timezone="Europe/Berlin"),
                         Event(owner_id=ben, title="Ben's", dtstart=t0))
        seen, after = [], None
        while True:
            params = {"limit": "1"} | ({"after": after} if after else {})
            got = (await rt.get("/api/hm/items/event", params=params, headers=_auth("rt-anna"))).json()
            assert hc.page_errors(got, _entity("event")) == []
            seen += [i["id"] for i in got["items"]]
            after = got["next"]
            if not after:
                break
        assert seen == [str(ids[1]), str(ids[2]), str(ids[0])]
        one = (await rt.get(f"/api/hm/items/event/{ids[1]}", headers=_auth("rt-anna"))).json()
        assert one["location"] == "School" and one["start"].endswith(("+01:00", "+02:00"))
        assert (await rt.get(f"/api/hm/items/event/{ids[3]}", headers=_auth("rt-anna"))).status_code == 404
        r = await rt.get("/api/hm/items/event", params={"q": "schoo"}, headers=_auth("rt-anna"))
        assert [i["id"] for i in r.json()["items"]] == [str(ids[1])]
        assert (await rt.get("/api/hm/items/event", params={"after": "x"},
                             headers=_auth("rt-anna"))).status_code == 400
        assert (await rt.get("/api/hm/items/task", params={"limit": "-1"},
                             headers=_auth("rt-anna"))).status_code == 400
        assert (await rt.get("/api/hm/items/meme", headers=_auth("rt-anna"))).status_code == 404
    finally:
        await _clear()


async def test_edit_answers_the_fresh_item_and_keeps_the_time(rt):  # noqa: F811
    anna = await _person()
    start = utcnow().replace(microsecond=0) + timedelta(days=3)
    try:
        eid, tid = await _add(Event(owner_id=anna, title="Dentist", dtstart=start, timezone="Europe/Berlin"),
                              Task(owner_id=anna, title="Call", due_date=start))
        before = (await rt.get(f"/api/hm/items/event/{eid}", headers=_auth("rt-anna"))).json()
        r = await rt.patch(f"/api/hm/items/event/{eid}", json={"location": "Main St 1"},
                           headers=_auth("rt-anna"))
        assert r.status_code == 200, r.text
        assert r.json()["location"] == "Main St 1" and r.json()["start"] == before["start"]
        r = await rt.patch(f"/api/hm/items/task/{tid}", json={"completed": True, "title": "Call back"},
                           headers=_auth("rt-anna"))
        assert r.json()["completed"] is True and r.json()["title"] == "Call back"
        async with get_session() as s:
            t = await s.get(Task, tid)
            assert t.human_edited and t.completed_at is not None
        for body in ({"title": ""}, {"title": None}, {"dtstart": "2030-01-01"}, {"completed": "yes"}, {}):
            r = await rt.patch(f"/api/hm/items/task/{tid}", json=body, headers=_auth("rt-anna"))
            assert r.status_code == 400, (body, r.status_code)
        assert (await rt.patch(f"/api/hm/items/task/{tid}", json={"title": "x"},
                               headers=_auth("rt-ben"))).status_code == 404
    finally:
        await _clear()


async def test_delete_is_the_pages_rule(rt):  # noqa: F811
    anna = await _person()
    try:
        (tid,) = await _add(Task(owner_id=anna, title="Gone"))
        assert (await rt.delete(f"/api/hm/items/task/{tid}", headers=_auth("rt-ben"))).status_code == 404
        assert (await rt.delete(f"/api/hm/items/task/{tid}", headers=_auth("rt-anna"))).status_code == 204
        assert (await rt.get(f"/api/hm/items/task/{tid}", headers=_auth("rt-anna"))).status_code == 404
        did = (await _ingest(rt)).json()["from"]["uri"].rsplit("/", 1)[1]
        doc = (await rt.get(f"/api/hm/items/document/{did}", headers=_auth("rt-anna"))).json()
        assert doc["filename"] == "school.ics" and hc.views_errors(views.document(), APP_DOC) == []
        assert (await rt.patch(f"/api/hm/items/document/{did}", json={"title": "x"},
                               headers=_auth("rt-anna"))).status_code == 405
        assert (await rt.delete(f"/api/hm/items/document/{did}", headers=_auth("rt-anna"))).status_code == 204
        async with get_session() as s:
            assert await s.get(Document, int(did)) is None
    finally:
        await _clear()


async def test_a_document_detail_serves_its_original(rt):  # noqa: F811
    """hmbi#145: the detail declares the kept bytes as a §13 file, its owner reads them back
    unchanged, another person cannot, and undo takes the file with the row."""
    from hmbi import documents
    await _person()
    pdf = b"%PDF-1.4\n% invented\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
    png = (b"\x89PNG\r\n\x1a\n" + b"\x00" * 24)
    text = "Invented note\nline two \u00e4\n".encode()
    try:
        for name, body, ctype in (("note.txt", text, "text/plain"), ("kit.pdf", pdf, "application/pdf"),
                                  ("shot.png", png, "image/png")):
            r = await _ingest(rt, body=body, name=name, ctype=ctype)
            assert r.status_code in (200, 201), r.text
            did = r.json()["from"]["uri"].rsplit("/", 1)[1]
            doc = (await rt.get(f"/api/hm/items/document/{did}", headers=_auth("rt-anna"))).json()
            f = doc["original"]
            assert f == {"path": f"api/hm/items/document/{did}/original", "mime": ctype,
                         "name": name, "bytes": len(body)}
            got = await rt.get("/" + f["path"], headers=_auth("rt-anna"))
            assert got.status_code == 200 and got.content == body
            assert got.headers["content-type"].split(";")[0] == ctype
            assert got.headers["x-content-type-options"] == "nosniff"
            if ctype == "text/plain":   # not shown passively: a download in a sandbox
                assert got.headers["content-disposition"].startswith("attachment")
                assert got.headers["content-security-policy"] == "sandbox"
            else:   # PDF and pictures inline, and no sandbox: Chromium shows that PDF blank
                assert got.headers["content-disposition"].startswith("inline")
                assert "sandbox" not in got.headers.get("content-security-policy", "")
            assert (await rt.get("/" + f["path"], headers=_auth("rt-ben"))).status_code == 404
            async with get_session() as s:
                path = documents.original(await s.get(Document, int(did)))
            assert (await rt.delete(f"/api/hm/items/document/{did}", headers=_auth("rt-anna"))).status_code == 204
            assert not path.exists()
            assert (await rt.get("/" + f["path"], headers=_auth("rt-anna"))).status_code == 404
        # A row from before originals were kept declares none.
        r = await _ingest(rt)
        did = r.json()["from"]["uri"].rsplit("/", 1)[1]
        async with get_session() as s:
            documents.original(await s.get(Document, int(did))).unlink()
        doc = (await rt.get(f"/api/hm/items/document/{did}", headers=_auth("rt-anna"))).json()
        assert "original" not in doc and hc.views_errors(views.document(), APP_DOC) == []
    finally:
        await _clear()


# ---------------------------------------------------------------- the calendar
# custom:hmbi.calendar (hmobile#7): every occurrence, expanded on the server.

async def test_the_calendar_kind_is_declared_first_for_occurrences():
    ent = _entity("occurrence")
    assert ent["layouts"][0] == "custom:hmbi.calendar" and ent["list"]["histogram"] is True
    assert ent["list"]["range"] == {"end": "end", "days": 366}


async def test_a_weekly_rule_is_expanded_and_paged_by_month(rt):  # noqa: F811
    from datetime import UTC, datetime
    anna, ben = await _person(), await _person("rt-ben")
    t0 = datetime(2026, 9, 7, 7, 0, tzinfo=UTC)  # a Monday, 09:00 in Berlin
    try:
        weekly, once = await _add(
            Event(owner_id=anna, title="Swimming", dtstart=t0, timezone="Europe/Berlin",
                  dtend=t0 + timedelta(hours=1), rrule="FREQ=WEEKLY;COUNT=8"),
            Event(owner_id=anna, title="Dentist", dtstart=t0 + timedelta(days=2),
                  timezone="Europe/Berlin"))
        await _add(Event(owner_id=ben, title="Ben's", dtstart=t0))
        ent, h = _entity("occurrence"), _auth("rt-anna")
        hist = (await rt.get("/api/hm/occurrences", params={"histogram": "month"}, headers=h)).json()
        assert hc.histogram_errors(hist) == []
        assert hist["buckets"] == [{"key": "2026-10", "count": 4}, {"key": "2026-09", "count": 5}]
        sep = (await rt.get("/api/hm/occurrences", params={"until": "2026-09"}, headers=h)).json()
        assert hc.page_errors(sep, ent) == [] and len(sep["items"]) == 5
        assert sep["items"][-1]["start"] == "2026-09-07T09:00:00+02:00"
        assert sep["items"][-1]["end"] == "2026-09-07T10:00:00+02:00"
        # Paged one at a time, the walk visits all nine exactly once.
        seen, after = [], None
        while True:
            params = {"limit": "2"} | ({"after": after} if after else {})
            got = (await rt.get("/api/hm/occurrences", params=params, headers=h)).json()
            assert hc.page_errors(got, ent) == []
            seen += [i["id"] for i in got["items"]]
            if not (after := got["next"]):
                break
        assert len(seen) == len(set(seen)) == 9
        one = (await rt.get(f"/api/hm/occurrences/{seen[0]}", headers=h)).json()
        assert hc.item_errors(one, ent) == [] and one["event"] == f"hm://hmbi/event/{weekly}"
        hit = (await rt.get("/api/hm/occurrences", params={"q": "dent"}, headers=h)).json()
        assert [i["event"] for i in hit["items"]] == [f"hm://hmbi/event/{once}"]
        # Ben sees none of it; a date the rule does not produce is no occurrence.
        assert (await rt.get("/api/hm/occurrences", headers=_auth("rt-ben"))).json()["items"][0]["title"] == "Ben's"
        assert (await rt.get(f"/api/hm/occurrences/{seen[0]}", headers=_auth("rt-ben"))).status_code == 404
        assert (await rt.get(f"/api/hm/occurrences/{weekly}.{int(t0.timestamp()) + 60}",
                             headers=h)).status_code == 404
        for bad in ({"until": "2026-13"}, {"after": "x"}, {"histogram": "day"}, {"limit": "x"}):
            assert (await rt.get("/api/hm/occurrences", params=bad, headers=h)).status_code == 400, bad
        r = await rt.get("/api/hm/resolve", params={"uri": f"hm://hmbi/occurrence/{seen[0]}"}, headers=h)
        assert r.status_code == 200 and r.json()["url"] == f"events/{weekly}/edit"
        assert (await rt.get("/api/hm/occurrences")).status_code == 401
    finally:
        await _clear()


async def test_a_date_of_a_series_names_the_skipped_days(rt):  # noqa: F811
    # hmobile#511: the phone's page of one date said nothing was skipped, and offered to add a day.
    from datetime import UTC, datetime
    anna = await _person()
    t0 = datetime(2026, 9, 7, 7, 0, tzinfo=UTC)
    try:
        await _add(Event(owner_id=anna, title="Swimming", dtstart=t0, timezone="Europe/Berlin",
                         rrule="FREQ=WEEKLY;COUNT=3", exdates=["2026-09-14T07:00:00Z"]))
        ent, h = _entity("occurrence"), _auth("rt-anna")
        got = (await rt.get("/api/hm/occurrences", headers=h)).json()
        assert hc.page_errors(got, ent) == []
        assert [i["skipped"] for i in got["items"]] == ["2026-09-14"] * 2
        one = (await rt.get(f"/api/hm/occurrences/{got['items'][0]['id']}", headers=h)).json()
        assert hc.item_errors(one, ent) == [] and one["skipped"] == "2026-09-14"
    finally:
        await _clear()


async def test_new_event_and_new_task_are_the_pages_create(rt):  # noqa: F811
    # contract 1.16 (hmobile#85): entity actions, a POST to the list path, 201 and the new item.
    acts = {k: {a["id"]: a for a in _entity(k)["actions"]} for k in ("event", "task")}
    assert acts["event"]["new"]["path"] == "api/hm/items/event" and acts["event"]["new"]["method"] == "POST"
    # A document's New takes a staged file (contract 1.33 §13, tests/test_sync.py).
    assert [x["type"] for x in {a["id"]: a for a in _entity("document")["actions"]}["new"]["form"]] == ["file"]
    try:
        r = await rt.post("/api/hm/items/event", headers=_auth("rt-anna"),
                          json={"title": "Concert", "start": "2030-05-01T19:30:00+02:00", "location": "Hall"})
        assert r.status_code == 201, r.text
        ev = r.json()
        assert hc.item_errors(ev, _entity("event")) == []
        at = lambda v: datetime.fromisoformat(v)
        assert ev["title"] == "Concert" and at(ev["start"]) == at("2030-05-01T19:30:00+02:00")
        async with get_session() as s:
            row = await s.get(Event, int(ev["id"]))
            assert row.human_edited and row.timezone
        assert (await rt.get(f"/api/hm/items/event/{ev['id']}", headers=_auth("rt-ben"))).status_code == 404
        r = await rt.post("/api/hm/items/task", headers=_auth("rt-anna"),
                          json={"title": "Buy tickets", "due": "2030-04-20T09:00:00Z"})
        assert r.status_code == 201 and r.json()["completed"] is False, r.text
        for kind, body in (("event", {"title": "No start"}), ("event", {"title": "x", "start": "2030-05-01T19:30"}),
                           ("event", {"title": "x", "start": "soon"}), ("task", {"title": ""}),
                           ("task", {"title": "x", "completed": True}), ("event", {"start": "2030-05-01T19:30:00Z"})):
            r = await rt.post(f"/api/hm/items/{kind}", json=body, headers=_auth("rt-anna"))
            assert r.status_code == 400, (kind, body, r.status_code)
        assert (await rt.post("/api/hm/items/document", json={"title": "x"},
                              headers=_auth("rt-anna"))).status_code == 400   # New document takes `file` only
        assert (await rt.post("/api/hm/items/event", json={"title": "x"})).status_code == 401
        # the edit form takes the start now (datetime input, 1.16)
        r = await rt.patch(f"/api/hm/items/event/{ev['id']}", json={"start": "2030-05-02T20:00:00+02:00"},
                           headers=_auth("rt-anna"))
        assert r.status_code == 200 and at(r.json()["start"]) == at("2030-05-02T20:00:00+02:00"), r.text
        assert (await rt.patch(f"/api/hm/items/event/{ev['id']}", json={"start": None},
                               headers=_auth("rt-anna"))).status_code == 400
    finally:
        await _clear()


def test_home_is_the_calendar_and_theme_is_the_instance_theme(monkeypatch):
    # 1.16: the first entity is the web's home (hmobile#84); theme follows hm/theme (hmobile#86).
    assert views.document()["entities"][0]["kind"] == "occurrence"
    for t, want in (("tron", {"accent": "#ff543a"}), ("dark", {"scheme": "dark", "accent": "#ff543a"}),
                    ("light", {"scheme": "light", "accent": "#ff543a"}), ("auto", {"accent": "#ff543a"})):
        monkeypatch.setattr(views.runtime, "theme", lambda t=t: t)
        assert views.document()["theme"] == want, t
        assert hc.views_errors(views.document(), APP_DOC) == []


async def test_a_date_range_holds_what_is_still_running(rt):  # noqa: F811
    """hmbi#156: a month read and a day read both hold an event that began long before."""
    from datetime import UTC, datetime
    anna, ben = await _person(), await _person("rt-ben")
    at = lambda *a: datetime(*a, tzinfo=UTC)
    try:
        cure, night, typed, imported, swim = await _add(
            Event(owner_id=anna, title="Cure", dtstart=at(2026, 6, 1, 8), dtend=at(2026, 10, 14, 22),
                  timezone="Europe/Berlin"),                                   # ends 15 Oct 00:00 in Berlin
            Event(owner_id=anna, title="Night train", dtstart=at(2026, 10, 20, 20), dtend=at(2026, 10, 21, 5),
                  timezone="Europe/Berlin"),
            Event(owner_id=anna, title="Trip", all_day=True, dtstart=at(2026, 10, 23, 22),
                  dtend=at(2026, 10, 25, 23), timezone="Europe/Berlin"),       # 24 to 26 Oct, over the clock change
            Event(owner_id=anna, title="Fair", all_day=True, uid="fair@x", dtstart=at(2026, 10, 5, 22),
                  dtend=at(2026, 10, 7, 22), timezone="Europe/Berlin"),        # 6 and 7 Oct, DTEND the 8th
            Event(owner_id=anna, title="Swimming", dtstart=at(2026, 9, 7, 7), dtend=at(2026, 9, 7, 8),
                  timezone="Europe/Berlin", rrule="FREQ=WEEKLY"))
        ent, h = _entity("occurrence"), _auth("rt-anna")

        async def read(first, last, user=h, **k):
            r = await rt.get("/api/hm/occurrences", params={"from": first, "to": last, **k}, headers=user)
            assert r.status_code == 200, r.text
            assert hc.page_errors(r.json(), ent) == []
            return r.json()

        async def titles(first, last, **k):
            return [i["title"] for i in (await read(first, last, **k))["items"]]

        month = (await read("2026-10-01", "2026-10-31"))["items"]
        assert [i["title"] for i in month] == ["Cure", "Swimming", "Fair", "Swimming", "Swimming", "Night train",
                                               "Trip", "Swimming"]
        day = (await read("2026-10-14", "2026-10-14"))["items"]
        assert [i["id"] for i in day] == [month[0]["id"]] and day[0]["event"] == f"hm://hmbi/event/{cure}"
        assert await titles("2026-10-15", "2026-10-15") == []                  # its end is exclusive
        assert await titles("2026-10-21", "2026-10-21") == ["Night train"]
        assert await titles("2026-10-26", "2026-10-26") == ["Trip", "Swimming"]
        assert await titles("2026-10-27", "2026-10-27") == []
        assert await titles("2026-10-07", "2026-10-07") == ["Cure", "Fair"]
        assert await titles("2026-10-08", "2026-10-08") == ["Cure"]
        ends = {i["title"]: i["end"] for i in month}
        assert ends["Trip"] == "2026-10-26T23:59:59+01:00" and ends["Fair"] == "2026-10-07T23:59:59+02:00"
        assert await titles("2026-10-01", "2026-10-31", q="swim") == ["Swimming"] * 4
        assert await titles("2026-01-01", "2026-12-31", limit="200", q="cure") == ["Cure"]
        # paged by one, every item once and in the same order
        seen, after = [], None
        while True:
            got = await read("2026-10-01", "2026-10-31", limit="1", **({"after": after} if after else {}))
            seen += [i["id"] for i in got["items"]]
            if not (after := got["next"]):
                break
        assert seen == [i["id"] for i in month]
        assert (await read("2026-10-01", "2026-10-31", user=_auth("rt-ben")))["items"] == []
        for bad in ({"from": "2026-10-01"}, {"to": "2026-10-01"}, {"from": "x", "to": "2026-10-01"},
                    {"from": "2026-10-02", "to": "2026-10-01"}, {"from": "2026-02-30", "to": "2026-03-01"},
                    {"from": "2026-01-01", "to": "2027-01-02"}, {"from": "2026-10-01", "to": "2026-10-01", "until": "2026-10"},
                    {"from": "0001-01-01", "to": "0001-01-02"}):
            assert (await rt.get("/api/hm/occurrences", params=bad, headers=h)).status_code == 400, bad
    finally:
        await _clear()


async def test_an_event_turns_all_day_and_back(rt):  # noqa: F811
    """hmbi#163: the flag alone changes; an all-day event's end is its last day, typed or imported."""
    from datetime import UTC, datetime
    from hmbi.ical import event_to_ical
    anna, h = await _person(), _auth("rt-anna")
    at = lambda *a: datetime(*a, tzinfo=UTC)
    try:
        fair, camp, late = await _add(
            Event(owner_id=anna, title="Fair", dtstart=at(2030, 5, 6, 8), dtend=at(2030, 5, 6, 10),
                  timezone="Europe/Berlin"),
            Event(owner_id=anna, title="Camp", uid="camp@x", dtstart=at(2030, 5, 6, 7), dtend=at(2030, 5, 8, 15),
                  timezone="Europe/Berlin"),
            Event(owner_id=anna, title="Party", dtstart=at(2030, 5, 6, 18), dtend=at(2030, 5, 6, 22),
                  timezone="Europe/Berlin"))                                    # to midnight in Berlin

        async def patch(eid, status=200, **body):
            r = await rt.patch(f"/api/hm/items/event/{eid}", json=body, headers=h)
            assert r.status_code == status, r.text
            if status == 200:
                assert hc.item_errors(r.json(), _entity("event")) == []
            return r.json()

        async def file_days(eid):
            async with get_session() as s:
                v = event_to_ical(await s.get(Event, eid))
            return v["dtstart"].dt.isoformat(), v["dtend"].dt.isoformat()

        got = await patch(fair, all_day=True)
        assert (got["all_day"], got["start"], got["end"]) == (True, "2030-05-06T10:00:00+02:00",
                                                              "2030-05-06T23:59:59+02:00")
        assert await file_days(fair) == ("2030-05-06", "2030-05-07")
        got = await patch(fair, all_day=False)
        assert got["end"] == "2030-05-06T12:00:00+02:00"
        assert (await patch(late, all_day=True))["end"] == "2030-05-06T23:59:59+02:00"

        # The end is a day, whatever its time; what was read can be sent back.
        got = await patch(camp, all_day=True)
        assert got["end"] == "2030-05-08T23:59:59+02:00" and await file_days(camp) == ("2030-05-06", "2030-05-09")
        assert (await patch(camp, end=got["end"]))["end"] == got["end"]
        for eid in (fair, camp):
            got = await patch(eid, all_day=True, start="2030-05-06T00:00:00+02:00", end="2030-05-07T00:00:00+02:00")
            assert got["end"] == "2030-05-07T23:59:59+02:00" and await file_days(eid) == ("2030-05-06", "2030-05-08")
            await patch(eid, 400, end="2030-05-05T12:00:00+02:00")
            assert (await patch(eid, end=None))["end"] is None
        # Only the start moves: the length stays; an end at the start is no end (hmbi#174).
        moved = (await rt.post("/api/hm/items/event", headers=h, json={
            "title": "Moved", "start": "2030-05-06T10:00:00+02:00", "end": "2030-05-06T11:30:00+02:00"})).json()
        got = await patch(int(moved["id"]), start="2030-05-08T15:00:00+02:00")
        assert [datetime.fromisoformat(got[k]).astimezone(timezone.utc).isoformat() for k in ("start", "end")] == [
            "2030-05-08T13:00:00+00:00", "2030-05-08T14:30:00+00:00"]
        assert (await patch(int(moved["id"]), end=got["start"]))["end"] is None
        await patch(fair, 400, all_day=None)
        await patch(fair, 400, all_day="yes")
        r = await rt.post("/api/hm/items/event", headers=h, json={
            "title": "Trip", "all_day": True, "start": "2030-06-01T00:00:00Z", "end": "2030-06-02T00:00:00Z"})
        assert r.status_code == 201 and r.json()["end"].startswith("2030-06-02T23:59:59"), r.text
    finally:
        await _clear()


async def test_a_series_changes_and_stops_repeating(rt):  # noqa: F811
    """hmbi#163: the whole series, the web's choices; a rule nobody touched stays as it is."""
    from datetime import UTC, datetime
    anna, h = await _person(), _auth("rt-anna")
    at = lambda *a: datetime(*a, tzinfo=UTC)
    try:
        swim, club, old = await _add(
            Event(owner_id=anna, title="Swimming", dtstart=at(2030, 3, 18, 16), dtend=at(2030, 3, 18, 17),
                  timezone="Europe/Berlin", rrule="FREQ=WEEKLY", exdates=["2030-04-08T15:00:00+00:00"]),
            Event(owner_id=anna, title="Club", dtstart=at(2030, 3, 18, 16), timezone="Europe/Berlin",
                  rrule="FREQ=WEEKLY;BYDAY=MO;UNTIL=20300415T160000Z"),
            Event(owner_id=anna, title="Old", dtstart=at(2030, 3, 18, 16), timezone="Europe/Berlin", rrule="WEEKLY"))

        async def patch(eid, status=200, **body):
            r = await rt.patch(f"/api/hm/items/event/{eid}", json=body, headers=h)
            assert r.status_code == status, r.text
            return r.json()

        async def row(eid):
            async with get_session() as s:
                return await s.get(Event, eid)

        # A start moved over the clock change takes its skipped date along.
        got = await patch(swim, start="2030-03-19T18:30:00+01:00", end="2030-03-19T19:30:00+01:00")
        assert got["repeat"] == "weekly" and got["rule"] is None and got["repeats"] is True
        assert (await row(swim)).exdates == ["2030-04-09T16:30:00+00:00"]
        assert (await patch(swim, repeat="biweekly", rule="left over"))["repeat"] == "biweekly"
        assert (await row(swim)).rrule == "FREQ=WEEKLY;INTERVAL=2"
        got = await patch(swim, repeat="never")
        assert got["repeats"] is False and got["repeat"] == "never"
        assert ((await row(swim)).rrule, (await row(swim)).exdates) == (None, None)
        assert (await patch(swim, rule="FREQ=WEEKLY;BYDAY=TU,TH"))["repeat"] == "custom"

        got = await patch(club, title="Chess", repeat="custom")
        assert got["rule"] == "FREQ=WEEKLY;BYDAY=MO;UNTIL=20300415T160000Z"
        for body in ({"repeat": "custom", "rule": None}, {"rule": "FREQ=SECONDLY"}, {"repeat": None},
                     {"repeat": "hourly"}, {"repeat": "custom", "rule": "soon"}):
            await patch(club, 400, **body)
        assert (await row(club)).rrule == got["rule"]
        assert (await patch(old, location="Hall"))["rule"] == "WEEKLY"
        await patch(swim, repeat="daily")
        await patch(swim, 400, repeat="custom")
        r = await rt.post("/api/hm/items/event", headers=h, json={
            "title": "Choir", "start": "2030-06-01T18:00:00+02:00", "repeat": "monthly"})
        assert r.status_code == 201 and r.json()["repeat"] == "monthly", r.text
        # One change in the carried log for the series, and a stale draft is refused.
        first = await rt.patch(f"/api/hm/items/event/{club}", json={"repeat": "yearly"}, headers=h)
        stale = await rt.patch(f"/api/hm/items/event/{club}", json={"repeat": "never"},
                               headers=h | {"If-Match": '"1"'})
        assert first.headers["etag"] and stale.status_code == 412 and stale.json()["current"]["repeat"] == "yearly"
    finally:
        await _clear()


async def test_skipped_days_and_a_task_that_repeats(rt):  # noqa: F811
    """3.24.0: a day in a line, matched at the series' own time; a task has the event's repeat, and
    done moves it to its next date until the last one."""
    from datetime import UTC
    anna, h = await _person(), _auth("rt-anna")
    try:
        swim, = await _add(Event(owner_id=anna, title="Swimming", dtstart=datetime(2030, 3, 18, 16, tzinfo=UTC),
                                 dtend=datetime(2030, 3, 18, 17, tzinfo=UTC), timezone="Europe/Berlin", rrule="FREQ=WEEKLY",
                                 exdates=["2030-03-25T16:00:00+00:00", "2030-04-01T09:00:00+00:00"]))

        async def call(kind, eid, status=200, **body):
            r = await rt.patch(f"/api/hm/items/{kind}/{eid}", json=body, headers=h)
            assert r.status_code == status, r.text
            return r.json()

        async def row(model, eid):
            async with get_session() as s:
                return await s.get(model, eid)

        async def shown():
            r = await rt.get("/api/occurrences?from=2030-03-18&to=2030-04-30", headers=h)
            return sorted(x["start_local"][5:16] for x in r.json())

        got = (await rt.get(f"/api/hm/items/event/{swim}", headers=h)).json()
        assert got["skipped"] == "2030-03-25\n2030-04-01T11:00:00"
        # Over the clock change a day still means the series' 17:00, and an odd stored time is kept.
        got = await call("event", swim, skipped="2030-04-01, 2030-04-08\n2030-03-25")
        assert got["skipped"] == "2030-03-25\n2030-04-01T11:00:00\n2030-04-08"
        assert "2030-04-08T15:00:00+00:00" in (await row(Event, swim)).exdates
        assert await shown() == ["03-18T17:00", "04-01T17:00", "04-15T17:00", "04-22T17:00", "04-29T17:00"]
        got = await call("event", swim, start="2030-03-18T18:00:00+01:00")
        assert got["skipped"] == "2030-03-25\n2030-04-01T12:00:00\n2030-04-08"
        await call("event", swim, 400, skipped="next week")
        assert (await call("event", swim, skipped=None))["skipped"] is None

        r = await rt.get("/api/hm/occurrences?until=2030-04", headers=h)
        assert {(x["repeats"], x["repeat"]) for x in r.json()["items"]} == {(True, "weekly")}

        # The page's form: a day alone skips that day.
        body = {"title": "Swimming", "dtstart": "2030-03-18T18:00", "timezone": "Europe/Berlin", "rrule": "FREQ=WEEKLY", "exdates": ["2030-04-08"]}
        page = (await rt.put(f"/api/events/{swim}", json=body, headers=h)).json()
        assert page["exdates"] == ["2030-04-08T16:00:00+00:00"] and page["skipped"] == ["2030-04-08"]

        r = await rt.post("/api/hm/items/task", headers=h, json={
            "title": "Water the plants", "due": "2030-01-04T14:00:00+01:00", "repeat": "weekly"})
        assert r.status_code == 201, r.text
        task = await call("task", r.json()["id"], skipped="2030-01-11")
        assert (task["repeat"], task["repeats"], task["skipped"]) == ("weekly", True, "2030-01-11")
        done = await call("task", task["id"], completed=True)
        assert (done["completed"], done["due"], done["skipped"]) == (False, "2030-01-18T13:00:00+00:00", None)
        assert (await call("task", task["id"], title="Water them"))["due"] == done["due"]
        # A rule counted to its end finishes; so does one that no longer repeats.
        await call("task", task["id"], repeat="custom", rule="FREQ=WEEKLY;COUNT=2")
        again = await call("task", task["id"], completed=True)
        assert (again["completed"], again["due"][:10], again["rule"]) == (False, "2030-01-25", "FREQ=WEEKLY;COUNT=1")
        assert (await call("task", task["id"], completed=True))["completed"] is True
        await call("task", task["id"], completed=False, repeat="never")
        assert (await call("task", task["id"], completed=True))["completed"] is True

        # One missed for weeks is ticked once, and its next date is ahead.
        old = datetime.now(UTC).replace(microsecond=0) - timedelta(days=30, hours=1)
        late, = await _add(Task(owner_id=anna, title="Bins", due_date=old, rrule="FREQ=WEEKLY"))
        ticked = (await rt.post(f"/api/tasks/{late}/toggle", headers=h)).json()
        ahead = datetime.fromisoformat(ticked["due_date"]) - datetime.now(UTC)
        assert ticked["completed"] is False and timedelta(0) < ahead < timedelta(days=8)
    finally:
        await _clear()
