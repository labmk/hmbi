"""Tests for new API endpoints: settings language, caldav config, task toggle, upload, PNG export."""

import pytest


@pytest.mark.asyncio
async def test_get_language_defaults_en(client):
    res = await client.get("/api/settings/language")
    assert res.status_code == 200
    data = res.json()
    assert data["language"] == "en"
    assert "ru" in data["supported"]
    assert "de" in data["supported"]


@pytest.mark.asyncio
async def test_set_language(client):
    res = await client.put("/api/settings/language", json={"language": "de"})
    assert res.status_code == 200
    assert res.json()["language"] == "de"

    res = await client.get("/api/settings/language")
    assert res.json()["language"] == "de"


@pytest.mark.asyncio
async def test_set_language_invalid(client):
    res = await client.put("/api/settings/language", json={"language": "xx"})
    assert res.status_code == 400


@pytest.mark.asyncio
async def test_caldav_config_default_unconfigured(client):
    res = await client.get("/api/caldav/config")
    assert res.status_code == 200
    data = res.json()
    assert data["configured"] is False


@pytest.mark.asyncio
async def test_caldav_config_roundtrip(client, monkeypatch):
    import hmbi.netguard as ng

    async def _public(host, port):
        return "185.67.36.1"
    monkeypatch.setattr(ng, "_resolve_public", _public)  # no DNS in the test
    res = await client.put("/api/caldav/config", json={
        "username": "clientest@posteo.de",
        "password": "sekrit",
        "url": "https://dav.posteo.de/calendars/",
        "sync_enabled": True,
    })
    assert res.status_code == 200

    res = await client.get("/api/caldav/config")
    assert res.status_code == 200
    data = res.json()
    assert data["configured"] is True
    assert "sekrit" not in str(data)  # password never returned
    assert data["password_set"] is True
    assert data["username"] == "clientest@posteo.de"  # the person's own, shown whole
    from sqlalchemy import select
    from hmbi.database import get_session
    from hmbi.models import SourceConfig
    async with get_session() as s:
        sc = (await s.execute(select(SourceConfig))).scalars().first()
        assert sc.settings["password"].startswith("sealed:v1:")  # sealed at rest


@pytest.mark.asyncio
async def test_caldav_needs_username_and_password(client, monkeypatch):
    import hmbi.netguard as ng

    async def _public(host, port):
        return "185.67.36.1"
    monkeypatch.setattr(ng, "_resolve_public", _public)  # no DNS in the test
    await client.delete("/api/caldav/config")
    res = await client.put("/api/caldav/config", json={"username": "x@posteo.de"})
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_caldav_sync_without_config(client):
    await client.delete("/api/caldav/config")
    res = await client.post("/api/caldav/sync")
    assert res.status_code == 404


@pytest.mark.asyncio
async def test_task_toggle(client):
    # Create a task first
    res = await client.post("/api/tasks", json={
        "title": "Toggle me",
        "due_date": "2026-10-05T10:00:00+00:00",
    })
    assert res.status_code == 201
    task_id = res.json()["id"]

    res = await client.post(f"/api/tasks/{task_id}/toggle")
    assert res.status_code == 200
    assert res.json()["completed"] is True

    # Settled: out of the open list, first in the completed one.
    assert task_id not in [t["id"] for t in (await client.get("/api/tasks")).json()]
    done = (await client.get("/api/tasks?completed=true")).json()
    assert done[0]["id"] == task_id and all(t["completed"] for t in done)

    res = await client.post(f"/api/tasks/{task_id}/toggle")
    assert res.json()["completed"] is False


@pytest.mark.asyncio
async def test_task_toggle_missing(client):
    res = await client.post("/api/tasks/999999/toggle")
    assert res.status_code == 404


@pytest.mark.asyncio
async def test_event_update(client):
    res = await client.post("/api/events", json={
        "title": "Original",
        "dtstart": "2026-10-05T10:00:00+00:00",
    })
    assert res.status_code == 201
    event_id = res.json()["id"]

    res = await client.put(f"/api/events/{event_id}", json={
        "title": "Corrected",
        "dtstart": "2026-10-06T11:00:00+00:00",
        "location": "Kitchen",
    })
    assert res.status_code == 200
    assert res.json()["title"] == "Corrected"

    res = await client.get("/api/events")
    updated = next(e for e in res.json() if e["id"] == event_id)
    assert updated["title"] == "Corrected"
    assert updated["location"] == "Kitchen"
    assert updated["human_edited"] is True


@pytest.mark.asyncio
async def test_event_update_missing(client):
    res = await client.put("/api/events/999999", json={
        "title": "Nope",
        "dtstart": "2026-10-05T10:00:00+00:00",
    })
    assert res.status_code == 404


@pytest.mark.asyncio
async def test_task_update(client):
    res = await client.post("/api/tasks", json={"title": "Original task"})
    assert res.status_code == 201
    task_id = res.json()["id"]

    res = await client.put(f"/api/tasks/{task_id}", json={
        "title": "Corrected task",
        "due_date": "2026-10-07T09:00:00+00:00",
    })
    assert res.status_code == 200
    assert res.json()["title"] == "Corrected task"

    res = await client.get("/api/tasks")
    updated = next(t for t in res.json() if t["id"] == task_id)
    assert updated["title"] == "Corrected task"
    assert updated["human_edited"] is True


@pytest.mark.asyncio
async def test_task_update_missing(client):
    res = await client.put("/api/tasks/999999", json={"title": "Nope"})
    assert res.status_code == 404


@pytest.mark.asyncio
async def test_upload_document(client):
    res = await client.post(
        "/api/upload/document",
        files={"file": ("schedule.txt", b"Remind me: exam on 2026-10-01", "text/plain")},
    )
    assert res.status_code == 200
    data = res.json()
    assert "results" in data


@pytest.mark.asyncio
async def test_upload_bad_type(client):
    res = await client.post(
        "/api/upload/document",
        files={"file": ("evil.exe", b"MZ", "application/x-msdownload")},
    )
    assert res.status_code == 400


@pytest.mark.asyncio
async def test_export_png_base64_endpoint(client):
    res = await client.get("/api/export/png/base64?view=calendar")
    assert res.status_code == 200
    data = res.json()
    assert data["format"] == "png"

