"""Operator-only probe: reads stored credentials, never applies a snapshot.

Letter reads may be visible to the school as read; confirmation is never sent.
Run inside the application container with its normal environment:
    python -m hmbi.sources.schulmanager.diagnose --user 1
"""

import argparse
import asyncio
import json
import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy.engine import make_url

from hmbi.config import settings
from . import FetchError, fetch


def stored_config(user):
    # Avoid the normal session factory: it commits and sets WAL pragmas.
    # mode=ro refuses to create a missing database and prohibits SQL writes.
    url = make_url(settings.database_url)
    if url.drivername not in ("sqlite", "sqlite+aiosqlite") or not url.database or url.database == ":memory:":
        raise ValueError("unsupported database")
    uri = Path(url.database).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.execute("PRAGMA query_only=ON")
        row = connection.execute(
            "SELECT id, owner_id, settings FROM source_configs WHERE owner_id=? AND config_key=?",
            (user, "schulmanager")).fetchone()
    if row is None:
        raise ValueError("configuration unavailable")
    return SimpleNamespace(id=row[0], owner_id=row[1], settings=json.loads(row[2]))


def emit(record):
    print(json.dumps(record, sort_keys=True), flush=True)


async def diagnose(user):
    try:
        config = stored_config(user)
    except Exception:
        emit({"stage": "config", "event": "failure", "reason": "stored-config-unavailable"})
        return 2
    now = datetime.now(timezone.utc)
    notes = {}

    def observe(record):
        if record.get("event") == "module-available" and record.get("note"):
            notes[record["module"]] = record["note"]
        emit(record)

    try:
        # Identical read/parse path to sync; no runner, apply, AI, status write,
        # migration, explicit letter confirmation or attachment download is invoked.
        result = await fetch(config, now - timedelta(days=7), now + timedelta(days=28), diagnostic=observe)
    except FetchError:
        return 1  # fetch already emitted the safe stage/status/shape failure
    emit({"stage": "snapshot", "event": "success",
          "available_modules": [name for name in ("timetable", "exams", "homework", "letters")
                                if name not in result.unavailable_modules + result.module_errors],
          "unavailable_modules": list(result.unavailable_modules),
          "module_errors": list(result.module_errors), "module_notes": notes})
    return 0


def main():
    # The CLI has one output surface: value-free JSON records. In particular,
    # prevent HTTP/SQL debug logging or an unseal error from adding other output.
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(description="Redacted Schulmanager reader diagnostic (may mark letters read)")
    parser.add_argument("--user", type=int, required=True, help="HMbi owner ID")
    args = parser.parse_args()
    try:
        return asyncio.run(diagnose(args.user))
    except Exception:
        emit({"stage": "diagnose", "event": "failure", "reason": "internal-error"})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
