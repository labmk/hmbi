"""admin.backup, contract 1.3 (hmkit contract/spec.md §8, hmbi/api/backup.py)
and the snapshot rules of hmkit blocks/backup.md (hmbi/snapshot.py)."""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys

import pytest

from hmbi import snapshot
from hmbi.config import settings
from tests import hmc

URL = "/api/admin/hmc/backup"
JSON = {"Content-Type": "application/json"}


def gov() -> dict:
    return {"Authorization": "Bearer " + hmc.token("hmc", None)}


@pytest.fixture
def backups(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "backup_dir", str(tmp_path / "backups"))
    monkeypatch.setattr(settings, "backup_keep", 3)
    return tmp_path / "backups"


# --- the document ------------------------------------------------------------

@pytest.mark.asyncio
async def test_document_declares_backup_and_storage(raw_client):
    d = (await raw_client.get("/.well-known/hm-app.json")).json()
    assert d["contract"] == "2.29"
    assert d["admin"]["backup"] == "api/admin/hmc/backup"
    assert d["storage"] == {"data": "/data/hmbi/data", "snapshots": "/data/hmbi/data/backups"}


# --- who may call it ---------------------------------------------------------

@pytest.mark.asyncio
async def test_governor_lists_takes_and_downloads(raw_client, backups):
    client = raw_client
    client.headers.update(gov())
    r = await client.post(URL, json={})
    assert r.status_code == 201, r.text
    e = r.json()
    assert e["trigger"] == "hmc" and e["bytes"] > 0 and isinstance(e["created"], int)
    assert (backups / e["id"]).is_file()
    body = (await client.get(URL)).json()
    assert body["keep"] == 3 and body["snapshots"][0] == e
    r = await client.get(f"{URL}/{e['id']}")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/octet-stream"
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.content[:16] == b"SQLite format 3\x00"
    r = await client.get(f"{URL}/nope.db")
    assert r.status_code == 404 and "error" in r.json()


@pytest.mark.asyncio
async def test_unauthenticated_and_wrong_content_type_refused(raw_client, client, backups):
    r = await raw_client.get(URL)
    assert r.status_code == 401 and r.json() == {"error": "sign in required"}
    r = await raw_client.post(URL, content=b"{}", headers={"Content-Type": "text/plain", **gov()})
    assert r.status_code == 415 and "error" in r.json()
    assert not backups.exists() or not snapshot.list_snapshots()


@pytest.mark.asyncio
async def test_the_governor_takes_the_backup_and_a_stranger_does_not(raw_client, backups):
    gov = {"Authorization": "Bearer " + hmc.token("hmc", None)}
    r = await raw_client.post(URL, json={}, headers=gov)
    assert r.status_code == 201, r.text
    assert r.json()["trigger"] == "hmc"
    assert (await raw_client.get(URL, headers=gov)).json()["snapshots"][0]["trigger"] == "hmc"
    # a person with no hmbi entry is not let in by the governor rule; a user and an admin neither
    # (2.05.0: an app with a menu keeps no admin-only route outside it, contract 2.0)
    nobody = {"Authorization": "Bearer " + hmc.token("nobody-here", None)}
    assert (await raw_client.get(URL, headers=nobody)).status_code == 403
    plain = {"Authorization": "Bearer " + hmc.token("plain-backup", "user")}
    assert (await raw_client.get(URL, headers=plain)).status_code == 403
    admin = {"Authorization": "Bearer " + hmc.token("admin-backup", "admin")}
    assert (await raw_client.get(URL, headers=admin)).status_code == 403


@pytest.mark.asyncio
async def test_second_snapshot_while_one_runs_is_409(raw_client, backups):
    client = raw_client
    client.headers.update(gov())
    import fcntl
    backups.mkdir(parents=True)
    fd = os.open(backups / snapshot.LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        r = await client.post(URL, json={})
        assert r.status_code == 409 and "error" in r.json()
    finally:
        os.close(fd)
    assert (await client.post(URL, json={})).status_code == 201


# --- names, order, retention -------------------------------------------------

def test_same_second_names_are_unique_listed_and_never_reused(backups, monkeypatch):
    from datetime import datetime as real

    class Frozen(real):
        @classmethod
        def now(cls, tz=None):
            return real(2026, 10, 9, 12, 0, 0, tzinfo=tz)

    monkeypatch.setattr(snapshot, "datetime", Frozen)
    monkeypatch.setattr(settings, "backup_keep", 2)
    names = [snapshot.take_snapshot(t)["name"] for t in ("hmc", "admin", "cli")]
    assert names == ["hmbi-20261009-120000-hmc.db", "hmbi-20261009-120000-2-admin.db",
                     "hmbi-20261009-120000-3-cli.db"]
    # keep 2: the first was pruned after the third succeeded
    listed = [s["name"] for s in snapshot.list_snapshots()]
    assert listed == names[:0:-1]
    # the freed -1 is not reused: the next is one past the highest
    assert snapshot.take_snapshot("admin")["name"] == "hmbi-20261009-120000-4-admin.db"
    assert snapshot.list_snapshots()[0]["name"].endswith("-4-admin.db")


def test_migration_snapshot_is_outside_keep(backups, monkeypatch):
    monkeypatch.setattr(settings, "backup_keep", 1)
    m = snapshot.take_snapshot("migration")["name"]
    for _ in range(3):
        snapshot.take_snapshot("admin")
    triggers = sorted(s["trigger"] for s in snapshot.list_snapshots())
    assert triggers == ["admin", "migration"]
    assert snapshot.snapshot_path(m) is not None


def test_legacy_names_map_to_triggers(backups):
    backups.mkdir(parents=True)
    (backups / "hmbi-20260901-010000.db").write_bytes(b"x")
    (backups / "hmbi-20260902-010000-premigrate.db").write_bytes(b"x")
    by = {s["name"]: s["trigger"] for s in snapshot.list_snapshots()}
    assert by == {"hmbi-20260901-010000.db": "cli", "hmbi-20260902-010000-premigrate.db": "migration"}


def test_snapshot_is_fsynced_and_leaves_no_part(backups):
    s = snapshot.take_snapshot("admin")
    assert not [p for p in backups.iterdir() if p.name.endswith(".part")]
    c = sqlite3.connect(f"file:{backups / s['name']}?mode=ro&immutable=1", uri=True)
    try:
        assert c.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    finally:
        c.close()


# --- the CLI -----------------------------------------------------------------

def test_cli_snapshot(backups):
    env = {**os.environ, "BACKUP_DIR": str(backups), "DATABASE_URL": settings.database_url}
    r = subprocess.run([sys.executable, "-m", "hmbi.snapshot", "snapshot"], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    name = r.stdout.strip()
    assert name.endswith("-cli.db") and (backups / name).is_file()
    r = subprocess.run([sys.executable, "-m", "hmbi.snapshot"], env=env, capture_output=True, text=True)
    assert r.returncode == 2


def test_cli_refuses_without_a_database(tmp_path):
    env = {**os.environ, "BACKUP_DIR": str(tmp_path / "b"),
           "DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path / 'missing.db'}"}
    r = subprocess.run([sys.executable, "-m", "hmbi.snapshot", "snapshot"], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "no SQLite database" in r.stderr
