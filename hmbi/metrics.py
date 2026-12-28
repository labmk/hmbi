"""What Prometheus can see, declared once (hmkit blocks/observability.md).

Dotted names are the OpenTelemetry form; `/metrics` renders the same list with
underscores, so a later OTLP exporter reads this list instead of a copy.
stdlib string building only, no client library.

Backup age IS here, unlike hmtrip: hmbi takes its own snapshot (snapshot.py),
so a stale one is this app's failure to report, not a second copy of restic's.
"""

import hmac
import ipaddress
import os

from sqlalchemy import text
from starlette.requests import Request

from hmbi.config import settings

METRICS: list[tuple[str, str, str]] = [
    ("hmbi.users.total", "gauge", "Accounts"),
    ("hmbi.events.total", "gauge", "Calendar events"),
    ("hmbi.tasks.total", "gauge", "Tasks, done included"),
    ("hmbi.tasks.open", "gauge", "Tasks not yet done"),
    ("hmbi.reminders.enabled", "gauge", "Enabled reminders"),
    ("hmbi.schema.version", "gauge", "Database schema version (PRAGMA user_version)"),
    ("hmbi.db.bytes", "gauge", "Size of the SQLite file plus its WAL"),
    ("hmbi.snapshot.count", "gauge", "Snapshots on disk"),
    ("hmbi.snapshot.age.seconds", "gauge",
     "Age of the newest snapshot; -1 when there is none"),
    ("hmbi.snapshot.failed.total", "counter", "Snapshot failures since start"),
    ("hmbi.reminder.tick.age.seconds", "gauge",
     "Seconds since the reminder engine last finished a pass; -1 before the first"),
]


def prom_name(dotted: str) -> str:
    return dotted.replace(".", "_")


def _label(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


async def collect(session) -> dict[str, float]:
    from hmbi import snapshot
    from hmbi.database import _sqlite_path
    from hmbi.reminder import tick_age_seconds

    async def one(sql: str) -> float:
        return (await session.execute(text(sql))).scalar() or 0

    v = {
        "hmbi.users.total": await one("SELECT count(*) FROM users"),
        "hmbi.events.total": await one("SELECT count(*) FROM events"),
        "hmbi.tasks.total": await one("SELECT count(*) FROM tasks"),
        "hmbi.tasks.open": await one("SELECT count(*) FROM tasks WHERE NOT completed"),
        "hmbi.reminders.enabled": await one("SELECT count(*) FROM reminders WHERE enabled"),
        "hmbi.schema.version": await one("PRAGMA user_version"),
    }
    db = _sqlite_path(settings.database_url)
    v["hmbi.db.bytes"] = sum(
        os.path.getsize(p) for p in (db, f"{db}-wal") if db and os.path.exists(p))
    snaps = snapshot.list_snapshots()
    age = snapshot.newest_age_seconds()
    v["hmbi.snapshot.count"] = len(snaps)
    v["hmbi.snapshot.age.seconds"] = round(age) if age is not None else -1
    v["hmbi.snapshot.failed.total"] = snapshot.state["failures"]
    tick = tick_age_seconds()
    v["hmbi.reminder.tick.age.seconds"] = round(tick) if tick is not None else -1
    return v


def render(values: dict[str, float]) -> str:
    out = ["# HELP hmbi_build_info The running build, as a label",
           "# TYPE hmbi_build_info gauge",
           f'hmbi_build_info{{version="{_label(settings.version)}"}} 1']
    for dotted, kind, help_ in METRICS:
        name = prom_name(dotted)
        out += [f"# HELP {name} {help_}", f"# TYPE {name} {kind}",
                f"{name} {values.get(dotted, 0)}"]
    return "\n".join(out) + "\n"


def is_lan(request: Request) -> bool:
    """True when every address the request carries is private and no tunnel
    is in the path.

    Reads EVERY address the request carries, never the leftmost
    X-Forwarded-For: a client can prepend its own entries, it cannot remove the
    real one a proxy appends (hmkit blocks/security.md, X-Forwarded-For is
    evidence, never authorisation). uvicorn has already replaced
    request.client with the forwarded address for a trusted proxy; the raw
    headers are read as well, so both views must be private. is_global, not
    is_private: the latter is false for reserved ranges and would admit them.
    CF-Connecting-IP means the request came through a tunnel, which is WAN.
    Shared by /metrics and the display key (hmbi#101).
    """
    seen = [request.client.host if request.client else ""]
    seen.append(request.headers.get("cf-connecting-ip", ""))
    seen += request.headers.get("x-forwarded-for", "").split(",")
    if request.headers.get("cf-connecting-ip"):
        return False
    for raw in seen:
        try:
            if ipaddress.ip_address(raw.strip()).is_global:
                return False
        except ValueError:
            continue
    return True


def allowed(request: Request) -> bool:
    """A private caller (`is_lan`), or a bearer token when one is configured."""
    if is_lan(request):
        return True
    token = settings.metrics_token
    header = request.headers.get("authorization", "")
    given = header[7:] if header.lower().startswith("bearer ") else ""
    return bool(token) and bool(given) and hmac.compare_digest(given, token)
