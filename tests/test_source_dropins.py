"""Third-party sources require an opt-in, set in HMC, before any foreign code runs."""
import asyncio
import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from hmbi import policy, sources
from hmbi.config import settings
from hmbi.database import get_session
from hmbi.models import Event, SourceConfig
from tests.conftest import hold_policy, reset_policy
from tests.test_stage_b import _soon, cal, vevent


@pytest.fixture
async def dropin_dir(tmp_path, monkeypatch):
    # Follow the real data-dir convention, without opening another database.
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path}/hmbi.db")
    monkeypatch.setattr(sources, "_dropins", {})
    reset_policy()
    yield tmp_path / "sources"
    async with get_session() as session:
        await session.execute(delete(Event).where(Event.source_ref.like("synthetic%")))
        await session.execute(delete(SourceConfig).where(SourceConfig.config_key.like("synthetic%")))
    for name in list(sys.modules):
        if name.startswith("hmbi.sources._dropin_"):
            del sys.modules[name]


async def revoke():
    """HMC turns drop-ins off: its next copy reaches the app's change hook (hmbi/main.py
    `_changed`), which stops the fetches already running."""
    from hmbi.main import _changed
    hold_policy(source_dropins_allowed=False)
    await _changed({"source_dropins_allowed": True}, {"source_dropins_allowed": False})


def write_dropin(root, sid="synthetic", *, patch=None, code=None):
    path = root / sid
    path.mkdir(parents=True)
    doc = {"schema": sources.SCHEMA, "id": sid, "name": {"en": "Synthetic calendar"},
           "description": {"en": "Synthetic test data"}, "every": 300,
           "hosts": ["calendar.example.org"], "settings": []}
    doc.update(patch or {})
    (path / "source.json").write_text(json.dumps(doc))
    marker = path / "imported"
    blob = cal(vevent("synthetic-event", _soon(3)))
    (path / "payload.py").write_text(f"BLOB = {blob!r}\n")
    if code is None:
        code = (f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
                "from .payload import BLOB\n"
                "async def fetch(config, start, end):\n    return [BLOB]\n")
    (path / "__init__.py").write_text(code)
    return path, marker


def source_ids(response):
    assert response.status_code == 200, response.text
    return {row["source"]["id"] for row in response.json()["sources"]}


async def test_off_never_imports_and_admin_inventory_reads_only_descriptors(client, dropin_dir):
    path, marker = write_dropin(dropin_dir)
    assert sources.dropin_root() == dropin_dir
    assert not policy.get("source_dropins_allowed")
    assert "synthetic" not in source_ids(await client.get("/api/sources"))
    for method, route in [("put", "/config"), ("post", "/sync"), ("delete", "/config")]:
        res = await getattr(client, method)("/api/sources/synthetic" + route,
                                            **({"json": {}} if method == "put" else {}))
        assert res.status_code == 404
    inventory = sources.dropin_inventory()
    assert inventory == {"root_error": False, "dropins": [{
        "id": "synthetic", "name": {"en": "Synthetic calendar"},
        "hosts": ["calendar.example.org"], "status": "available"}]}
    assert not marker.exists()


async def test_enable_persists_lists_and_scheduler_syncs_then_disable_preserves_data(client, raw_client, dropin_dir, monkeypatch):
    # Other suite tests may retain enabled built-in configurations. This
    # scheduler check fetches only the synthetic integration, never a network.
    original_due = sources.due
    monkeypatch.setattr(sources, "due", lambda src, sc, now:
                        src.id == "synthetic" and original_due(src, sc, now))
    path, marker = write_dropin(dropin_dir)
    hold_policy(source_dropins_allowed=True)
    assert policy.get("source_dropins_allowed") is True
    # Inventory never imports even while enabled.
    sources.dropin_inventory()
    assert not marker.exists()
    assert "synthetic" in source_ids(await client.get("/api/sources"))
    assert marker.exists()
    assert (await client.put("/api/sources/synthetic/config", json={})).status_code == 200
    await sources.sync_due()
    async with get_session() as session:
        sc = (await session.execute(select(SourceConfig).where(SourceConfig.config_key == "synthetic"))).scalar_one()
        assert sc.last_sync_status == "ok"
        config_id = sc.id
        event = (await session.execute(select(Event).where(Event.source_ref == f"synthetic:{sc.id}"))).scalar_one()
        assert event.uid == "synthetic-event"
    inventory = sources.dropin_inventory()["dropins"]
    assert inventory[0]["status"] == "loaded"
    assert (await raw_client.get("/api/version")).json()["source_dropins_allowed"] is True

    await revoke()
    marker.unlink()
    assert "synthetic" not in source_ids(await client.get("/api/sources"))
    assert (await client.post("/api/sources/synthetic/sync")).status_code == 404
    async with get_session() as session:
        sc = await session.get(SourceConfig, config_id)
        sc.last_sync = None  # due, but disabled globally
        await session.commit()
        assert not (await sources.sync(session, sc))["ok"]
    await sources.sync_due()
    async with get_session() as session:
        assert (await session.get(SourceConfig, config_id)).last_sync is None
        assert (await session.execute(select(Event).where(Event.source_ref == f"synthetic:{config_id}"))).scalar_one()
    assert not marker.exists()
    assert (await raw_client.get("/api/version")).json()["source_dropins_allowed"] is False
    hold_policy(source_dropins_allowed=True)
    got = (await client.get("/api/sources")).json()["sources"]
    assert next(s for s in got if s["source"]["id"] == "synthetic")["configured"]
    assert (await client.post("/api/sources/synthetic/sync")).json()["ok"]


@pytest.mark.parametrize("sid,patch,status", [
    ("ics_feed", {}, "id_collision"),
    ("synthetic", {"config_key": "posteo_caldav"}, "config_collision"),
])
async def test_collisions_rejected_before_import(client, dropin_dir, sid, patch, status):
    original = sources.get("ics_feed")
    path, marker = write_dropin(dropin_dir, sid, patch=patch)
    hold_policy(source_dropins_allowed=True)
    assert sources.get("ics_feed") is original
    assert sources.dropin_inventory()["dropins"][0]["status"] == status
    assert set(sources.registry()) == {"caldav", "ics_feed", "school_holidays", "schulmanager"}
    assert not marker.exists()


@pytest.mark.parametrize("broken", ["json", "hosts", "import", "syntax", "fetch", "exit"])
async def test_broken_dropin_isolated_from_builtins_and_valid_dropins(client, dropin_dir, broken):
    path, marker = write_dropin(dropin_dir, "synthetic_broken")
    write_dropin(dropin_dir, "synthetic_good")
    if broken == "json":
        (path / "source.json").write_text("{broken")
    elif broken == "hosts":
        doc = json.loads((path / "source.json").read_text())
        del doc["hosts"]
        (path / "source.json").write_text(json.dumps(doc))
    else:
        (path / "__init__.py").write_text({
            "import": "raise RuntimeError('synthetic failure')",
            "syntax": "def fetch( broken syntax",
            "fetch": "fetch = None",
            "exit": "raise SystemExit('synthetic exit')",
        }[broken])
    hold_policy(source_dropins_allowed=True)
    await sources.start_scheduler()  # the startup path must tolerate broken foreign code
    try:
        assert source_ids(await client.get("/api/sources")) == {"caldav", "ics_feed", "school_holidays", "schulmanager", "synthetic_good"}
    finally:
        await sources.stop_scheduler()
    inventory = sources.dropin_inventory()["dropins"]
    bad = next(i for i in inventory if i["id"] == "synthetic_broken")
    assert bad["status"] == ("invalid_descriptor" if broken in {"json", "hosts"} else "load_error")
    assert not marker.exists()


async def test_disable_cancels_inflight_fetch_without_applying_events(client, dropin_dir):
    write_dropin(dropin_dir)
    hold_policy(source_dropins_allowed=True)
    await client.put("/api/sources/synthetic/config", json={})
    src = sources.get("synthetic")
    started, cancelled = asyncio.Event(), asyncio.Event()
    async def wait_for_revocation(config, start, end):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
    src.fetch = wait_for_revocation
    pending = asyncio.create_task(client.post("/api/sources/synthetic/sync"))
    await asyncio.wait_for(started.wait(), 3)
    await revoke()
    res = await asyncio.wait_for(pending, 3)
    assert res.json()["ok"] is False and cancelled.is_set()
    async with get_session() as session:
        assert not (await session.execute(select(Event).where(Event.source_ref.like("synthetic:%")))).scalars().all()


async def test_dropin_runtime_failure_is_reported_without_exposing_exception(client, dropin_dir):
    write_dropin(dropin_dir, code="async def fetch(config, start, end):\n    raise RuntimeError('private-url')\n")
    hold_policy(source_dropins_allowed=True)
    await client.put("/api/sources/synthetic/config", json={})
    res = await client.post("/api/sources/synthetic/sync")
    assert res.status_code == 200 and res.json() == {"ok": False, "error": "source fetch failed"}
    assert "private-url" not in (await client.get("/api/sources")).text


async def test_the_inventory_is_the_governors_and_nothing_writes_the_policy(client, raw_client, dropin_dir):
    """The inventory is the app's menu node `dropins` (contract 2.0, hmbi/api/menu.py)."""
    from tests import hmc
    from tests.conftest import client_as
    write_dropin(dropin_dir)
    assert (await raw_client.get("/api/menu/dropins")).status_code == 401
    reader = client_as("dropin-reader", "user")
    for who in (client, reader):
        assert (await who.get("/api/menu/dropins")).status_code == 403
    gov = {"Authorization": "Bearer " + hmc.token("hmc", None)}
    items = (await raw_client.get("/api/menu/dropins", headers=gov)).json()["items"]
    assert items == [{"id": "synthetic", "title": "Synthetic calendar",
                      "facts": {"status": "available", "hosts": "calendar.example.org"}}]
    # Set in HMC: no route here turns the opt-in on, whoever asks.
    for who in (client, reader):
        for path in ("/api/admin/policy", "/api/menu/dropins"):
            assert (await who.put(path, json={"source_dropins_allowed": True})).status_code in (403, 404, 405)
    assert (await raw_client.get("/api/version")).json()["source_dropins_allowed"] is False
