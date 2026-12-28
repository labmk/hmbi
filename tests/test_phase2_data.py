"""Phase 2 of hmbi#8: WAL, migrations, in-app snapshot, /metrics, health."""

import sqlite3
import stat

import pytest

from hmbi import migrations, snapshot
from hmbi.config import settings
from hmbi.models import Base
from tests import hmc


def _schema(path):
    c = sqlite3.connect(path)
    tables = [r[0] for r in c.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    cols = {t: {r[1] for r in c.execute(f"PRAGMA table_info({t})")} for t in tables}
    idx = {r[0] for r in c.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'")}
    c.close()
    return cols, idx


# --- migrations ------------------------------------------------------------

def test_migrations_alone_build_the_models_schema(tmp_path):
    """A model change without a migration fails HERE, not on the live DB."""
    db = str(tmp_path / "fresh.db")
    migrations.migrate(db)
    cols, idx = _schema(db)
    want_cols = {t.name: {c.name for c in t.columns} for t in Base.metadata.sorted_tables}
    want_idx = {i.name for t in Base.metadata.sorted_tables for i in t.indexes}
    assert cols == want_cols
    assert want_idx <= idx


def test_fresh_db_is_latest_and_wal(tmp_path):
    db = str(tmp_path / "fresh.db")
    assert migrations.migrate(db) == 0
    c = sqlite3.connect(db)
    assert c.execute("PRAGMA user_version").fetchone()[0] == migrations.LATEST
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    c.close()
    assert not migrations.pending(db)


def test_newer_db_is_refused(tmp_path):
    db = str(tmp_path / "newer.db")
    c = sqlite3.connect(db)
    c.execute(f"PRAGMA user_version = {migrations.LATEST + 1}")
    c.close()
    with pytest.raises(RuntimeError, match="restore a snapshot"):
        migrations.migrate(db)


def test_failed_migration_rolls_back_whole_step(tmp_path, monkeypatch):
    db = str(tmp_path / "f.db")
    migrations.migrate(db)

    def broken(conn):
        conn.execute("CREATE TABLE half_done (id INTEGER)")
        raise ValueError("boom")

    monkeypatch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS + [broken])
    monkeypatch.setattr(migrations, "LATEST", migrations.LATEST + 1)
    with pytest.raises(ValueError):
        migrations.migrate(db)
    cols, _ = _schema(db)
    assert "half_done" not in cols
    c = sqlite3.connect(db)
    assert c.execute("PRAGMA user_version").fetchone()[0] == migrations.LATEST - 1
    c.close()


def test_live_engine_is_wal():
    c = sqlite3.connect(settings.database_url.split(":///", 1)[1])
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    c.close()


# --- snapshots -------------------------------------------------------------

@pytest.fixture
def backups(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "backup_dir", str(tmp_path / "backups"))
    return tmp_path / "backups"


def test_snapshot_is_consistent_private_and_readable(backups):
    s = snapshot.take_snapshot()
    p = backups / s["name"]
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    c = sqlite3.connect(p)
    assert c.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert c.execute("SELECT count(*) FROM users").fetchone()[0] >= 1
    c.close()
    assert not list(backups.glob("*.part"))


def test_prune_keeps_newest_and_tagged(backups):
    backups.mkdir()
    for d in range(1, 6):
        (backups / f"hmbi-2026090{d}-030000.db").write_bytes(b"x")
    # a recent pre-migration copy is not counted against `keep` (one older
    # than 30 days is pruned: tests/test_stage_b.py)
    from datetime import datetime, timedelta, timezone
    recent = f"hmbi-{(datetime.now(timezone.utc) - timedelta(days=2)).strftime(snapshot.STAMP)}-premigrate.db"
    (backups / recent).write_bytes(b"x")
    gone = snapshot.prune(keep=2)
    assert sorted(gone) == [f"hmbi-2026090{d}-030000.db" for d in (1, 2, 3)]
    left = {s["name"] for s in snapshot.list_snapshots()}
    assert recent in left
    assert len(left) == 3


@pytest.mark.parametrize("name", ["../hmbi.db", "hmbi.db", "hmbi-2026-x.db", "hmbi-20260901-030000.db/../x"])
def test_snapshot_path_refuses_other_names(backups, name):
    assert snapshot.snapshot_path(name) is None


async def test_the_apps_own_backup_routes_are_gone_and_hmcs_are_not(client, raw_client, backups):
    """HMC takes, lists and fetches the snapshots through `admin.backup` (api/admin/hmc/backup);
    the Administration page's own list, run-now, download and delete went in 2.04.0."""
    for method, path in (("get", "/api/admin/backups"), ("post", "/api/admin/backups"),
                         ("get", "/api/admin/backups/x.db"), ("delete", "/api/admin/backups/x.db")):
        assert (await getattr(client, method)(path)).status_code in (404, 405), path
    # a snapshot is still taken on HMC's request, with HMC's own token (2.05.0: only that)
    assert (await raw_client.get("/api/admin/hmc/backup")).status_code == 401
    assert (await client.post("/api/admin/hmc/backup", json={})).status_code == 403
    gov = {"Authorization": "Bearer " + hmc.token("hmc", None)}
    res = await raw_client.post("/api/admin/hmc/backup", json={}, headers=gov)
    assert res.status_code == 201, res.text


# --- metrics and health ----------------------------------------------------

async def test_metrics_for_a_private_caller(raw_client):
    res = await raw_client.get("/metrics")
    assert res.status_code == 200
    body = res.text
    assert f'hmbi_build_info{{version="{settings.version}"}} 1' in body
    assert f"hmbi_schema_version {migrations.LATEST}" in body
    assert "hmbi_users_total" in body and "hmbi_snapshot_age_seconds" in body


async def test_every_declared_series_is_exposed(raw_client):
    """Contract 1.10 §12 (HMC#62 part 5): HMC draws a panel per declared series, so a name the
    exposition lacks would be an empty panel."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vendor" / "hmkit" / "tools"))
    import hmcontract as hc
    obs = (await raw_client.get("/.well-known/hm-app.json")).json()["observability"]
    text = (await raw_client.get("/" + obs["metrics"])).text
    missing = [s["name"] for s in obs["series"] if not hc.series_seen(text, s["name"])]
    assert not missing and len({s["name"] for s in obs["series"]}) == len(obs["series"])


@pytest.mark.parametrize("headers", [
    {"X-Forwarded-For": "8.8.8.8"},
    {"X-Forwarded-For": "127.0.0.1, 8.8.8.8"},
    {"CF-Connecting-IP": "192.0.2.20"},
])
async def test_metrics_refuse_anything_public(raw_client, headers):
    assert (await raw_client.get("/metrics", headers=headers)).status_code == 404


async def test_metrics_token(raw_client, monkeypatch):
    h = {"X-Forwarded-For": "8.8.8.8"}
    monkeypatch.setattr(settings, "metrics_token", "s3cret")
    assert (await raw_client.get("/metrics", headers={**h, "Authorization": "Bearer nope"})).status_code == 404
    assert (await raw_client.get("/metrics", headers={**h, "Authorization": "Bearer s3cret"})).status_code == 200


async def test_health_is_503_when_the_db_is_gone(raw_client, monkeypatch):
    import hmbi.main as main

    async def dead():
        return False
    monkeypatch.setattr(main, "health_check", dead)
    assert (await raw_client.get("/api/health")).status_code == 503
