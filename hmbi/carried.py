"""The carried copy (contract §16, 2.25): a phone keeps the person's calendar, events, tasks and
documents and works without a connection (refs labmk/hmkit#645).

**One revision log** (`SyncLog`), a row per item, `<kind>/<id>`, the uri drawn when it is
answered because the app's name is the install's (`documents.app()`). Each row carries its owner:
everything in HMbi is one person's, so a walk reads only that person's rows and `scope` never
changes.

- **Events, tasks, documents**: SQLite triggers (`TRIGGERS`) on the columns `views.item` reads,
  each only when a value really changed. CalDAV, the review queue, the bot, the folder and the
  web all move the log without remembering to.
- **Occurrences** are an event's RRULE expanded, so no trigger can write them. A walk's first
  page brings them up to date first (`materialise`): an event whose log row moved past its mark,
  or every event once the horizon month moved, has its occurrences in `[now - WINDOW_DAYS,
  horizon]` compared with the live rows; new and changed take a rev, gone ones a tombstone.
  Older rows are left alone: the client drops them by the declared `window`.
- **A restore** puts the file back with the app stopped, so nothing here is told of it. A cursor this
  database never handed out (`SyncCursor`) is 410, and every start moves the counter to the clock, so
  a rev is never used again for something else.
- **Resources**: a document's original, never optional (§16: documents are never left behind).
"""
from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime, timedelta
from typing import Optional

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi import documents, lessons
from hmbi.models import Document, Event, OccurrenceMark, SyncCursor, SyncLog, Task, User

KINDS = ["occurrence", "event", "task", "document"]
WINDOW_DAYS = 365
SYNC_MAX = 500
SLICE = timedelta(days=180)


def declaration() -> dict:
    """hm-app.json `sync` (hmbi/main.py)."""
    return {"url": "api/hm/sync", "kinds": KINDS, "stage": "api/hm/stage",
            "window": {"occurrence": WINDOW_DAYS}}


# ---------------------------------------------------------------- the triggers

COLUMNS = {
    "events": ("owner_id", "title", "description", "location", "dtstart", "dtend", "timezone",
               "rrule", "exdates", "rdates", "all_day", "cancelled", "lesson",
               "closing"),
    "tasks": ("owner_id", "title", "description", "due_date", "completed", "rrule", "exdates"),
    "documents": ("owner_id", "sha256", "filename", "content_type", "size", "created_at"),
}
KIND = {"events": "event", "tasks": "task", "documents": "document"}


def _bump(kind: str, row: str, deleted: int) -> str:
    return (f"INSERT OR REPLACE INTO sync_log (uri, owner_id, deleted, at) VALUES "
            f"('{kind}/' || {row}.id, {row}.owner_id, {deleted}, CURRENT_TIMESTAMP);")


def _triggers() -> dict[str, str]:
    out = {}
    for table, cols in COLUMNS.items():
        kind = KIND[table]
        out[f"sync_{table}_ai"] = f"AFTER INSERT ON {table} BEGIN {_bump(kind, 'NEW', 0)} END"
        out[f"sync_{table}_au"] = (f"AFTER UPDATE OF {', '.join(cols)} ON {table} WHEN "
                                   + " OR ".join(f"OLD.{c} IS NOT NEW.{c}" for c in cols)
                                   + f" BEGIN {_bump(kind, 'NEW', 0)} END")
        out[f"sync_{table}_ad"] = f"AFTER DELETE ON {table} BEGIN {_bump(kind, 'OLD', 1)} END"
    return out


TRIGGERS = _triggers()


async def install(conn) -> int:
    """(Re)create the triggers, then give every item made before them its first row. At every
    start (hmbi/database.py init_db); the caller commits. Answers the rows added. The counter moves
    to the clock first, in milliseconds: it falls behind the clock again before the next start."""
    now = {"now": int(time.time() * 1000)}
    lifted = await conn.execute(text("UPDATE sqlite_sequence SET seq = MAX(seq, :now) WHERE name = 'sync_log'"), now)
    if not lifted.rowcount:
        await conn.execute(text("INSERT INTO sqlite_sequence (name, seq) VALUES ('sync_log', :now)"), now)
    for name, body in TRIGGERS.items():
        await conn.execute(text(f"DROP TRIGGER IF EXISTS {name}"))
        await conn.execute(text(f"CREATE TRIGGER {name} {body}"))
    added = 0
    for table, kind in KIND.items():
        r = await conn.execute(text(
            f"INSERT INTO sync_log (uri, owner_id, deleted, at) SELECT '{kind}/' || id, owner_id, 0, "
            f"CURRENT_TIMESTAMP FROM {table} WHERE NOT EXISTS "
            f"(SELECT 1 FROM sync_log WHERE uri = '{kind}/' || {table}.id) ORDER BY id"))
        added += r.rowcount or 0
    return added


# ---------------------------------------------------------------- occurrences

async def _put(session: AsyncSession, uri: str, owner_id: int, deleted: bool) -> None:
    await session.execute(text(
        "INSERT OR REPLACE INTO sync_log (uri, owner_id, deleted, at) VALUES (:u, :o, :d, CURRENT_TIMESTAMP)"),
        {"u": uri, "o": owner_id, "d": int(deleted)})


async def materialise(session: AsyncSession, user: User) -> None:
    """Bring this person's occurrences in the log up to date (module docstring). Commits."""
    from hmbi.api.calendar import _after_month, _horizon
    horizon = _horizon()
    lo = datetime.now(UTC) - timedelta(days=WINDOW_DAYS)
    lo_ts = int(lo.timestamp())
    hi = _after_month(horizon)
    events = {e.id: e for e in (await session.execute(
        select(Event).where(Event.owner_id == user.id))).scalars()}
    revs = {int(u.split("/", 1)[1]): r for u, r in (await session.execute(
        select(SyncLog.uri, SyncLog.rev).where(SyncLog.owner_id == user.id,
                                               SyncLog.uri.startswith("event/")))).all()}
    marks = {m.event_id: m for m in (await session.execute(
        select(OccurrenceMark).where(OccurrenceMark.owner_id == user.id))).scalars()}
    # A closing moved is a new key for every lesson: its occurrences go, return or end elsewhere.
    closed = lessons.spans(events.values())
    school = hashlib.sha256(f"{horizon}|{lessons.digest(closed)}".encode()).hexdigest()[:7]
    keys = {i: school if e.lesson else horizon for i, e in events.items()}
    todo = [i for i in events
            if i not in marks or (marks[i].rev, marks[i].horizon) != (revs.get(i), keys[i])]
    gone = [i for i in marks if i not in events]
    if not todo and not gone:
        return
    live: dict[int, set[str]] = {}
    for (uri,) in (await session.execute(select(SyncLog.uri).where(
            SyncLog.owner_id == user.id, SyncLog.uri.startswith("occurrence/"),
            SyncLog.deleted.is_(False)))).all():
        occ_id = uri.split("/", 1)[1]
        live.setdefault(int(occ_id.split(".", 1)[0]), set()).add(occ_id)
    for i in gone:
        for occ_id in live.get(i, ()):
            await _put(session, f"occurrence/{occ_id}", user.id, True)
        await session.delete(marks[i])
    for i in todo:
        e = events[i]
        want = set() if e.cancelled else _starts(e, lo, hi, closed)
        have = live.get(i, set())
        changed = i in marks and (marks[i].rev != revs.get(i) or (e.lesson and marks[i].horizon != keys[i]))
        for occ_id in have - want:
            if int(occ_id.split(".", 1)[1]) >= lo_ts:
                await _put(session, f"occurrence/{occ_id}", user.id, True)
        for occ_id in sorted(want - have if not changed else want):
            await _put(session, f"occurrence/{occ_id}", user.id, False)
        if i in marks:
            marks[i].rev, marks[i].horizon = revs.get(i, 0), keys[i]
        else:
            session.add(OccurrenceMark(event_id=i, owner_id=user.id, rev=revs.get(i, 0), horizon=keys[i]))
    await session.commit()


def _starts(e: Event, lo: datetime, hi: datetime, closed: list) -> set[str]:
    """The event's occurrence ids in [lo, hi), a slice at a time: one expansion stops at
    recurrence.MAX_OCCURRENCES, and a daily rule over two years is past it."""
    from hmbi.api.calendar import _expand
    out, at = set(), lo
    while at < hi:
        nxt = min(hi, at + SLICE)
        out |= {f"{e.id}.{int(o.timestamp())}" for o, _ in _expand([e], at, nxt, closed)}
        at = nxt
    return out


# ---------------------------------------------------------------- the walk

def scope(user: User) -> str:
    """§16 scope: what a person may see is their own rows, always, so it never changes."""
    return hashlib.sha256(f"own|{user.id}".encode()).hexdigest()[:32]


def resources(doc: Document) -> list[dict]:
    if not documents.original(doc).is_file():
        return []   # a row from before originals were kept (views.item declares none)
    from hmbi.api.views import ITEMS, _mime
    return [{"path": f"{ITEMS}/document/{doc.id}/original", "sha256": doc.sha256, "bytes": doc.size,
             "mime": _mime(doc), "optional": False}]


async def _items(session: AsyncSession, rows: list[SyncLog]) -> dict[str, dict]:
    """`<kind>/<id>` -> (item, resources) for every live row whose item still exists."""
    from hmbi.api.calendar import _occurrence
    from hmbi.api.views import item
    ids: dict[str, set[int]] = {}
    for r in rows:
        kind, _, rest = r.uri.partition("/")
        ids.setdefault(kind, set()).add(int(rest.split(".", 1)[0]))
    found: dict[str, dict] = {}
    for kind, model in (("event", Event), ("task", Task), ("document", Document)):
        want = ids.get(kind, set()) | (ids.get("occurrence", set()) if kind == "event" else set())
        if want:
            found[kind] = {x.id: x for x in (await session.execute(
                select(model).where(model.id.in_(want)))).scalars()}
    closed = await lessons.closings(session, rows[0].owner_id) if ids.get("occurrence") else []
    out = {}
    for r in rows:
        kind, _, rest = r.uri.partition("/")
        if kind == "occurrence":
            eid, _, ts = rest.partition(".")
            e = found.get("event", {}).get(int(eid))
            at = datetime.fromtimestamp(int(ts), UTC)
            shown = e and lessons.fit(at, e, closed)
            if shown is not None:
                out[r.uri] = (_occurrence(at, shown), [])
            continue
        row = found.get(kind, {}).get(int(rest))
        if row is not None:
            out[r.uri] = (item(kind, row), resources(row) if kind == "document" else [])
    return out


def _num(v: Optional[str], name: str) -> Optional[int]:
    if v is None:
        return None
    if not v.isdigit():
        raise ValueError(f"malformed {name}")
    return int(v)


async def walk(session: AsyncSession, user: User, since: Optional[str], after: Optional[str],
               limit: str) -> tuple[int, dict]:
    """(status, body) of `GET <sync>` (§16). The cursor carries the walk's `as_of`, the last rev
    read and `since`. Tombstones are kept for good, so only a cursor never handed out (a
    restore) is 410. A page may hold fewer changes than `limit`: a row whose item went between
    the log and the read is left to the next walk, which sees its tombstone."""
    try:
        n = _num(limit, "limit")
        if not 1 <= n <= SYNC_MAX:
            raise ValueError(f"limit: 1 to {SYNC_MAX}")
        if after is not None:
            parts = after.split(".")
            if len(parts) != 3 or not all(p.isdigit() for p in parts[:2]) or not (parts[2] == "" or parts[2].isdigit()):
                raise ValueError("malformed after")
            as_of, last, since_n = int(parts[0]), int(parts[1]), (int(parts[2]) if parts[2] else None)
        else:
            since_n, last = _num(since, "since"), 0
    except ValueError as e:
        return 400, {"error": str(e)}
    if after is None:
        await materialise(session, user)
        as_of = None
    for c in (as_of, since_n):
        if c and await session.get(SyncCursor, c) is None:
            return 410, {"error": "a cursor this log never handed out: walk a snapshot"}
    if as_of is None:
        as_of = (await session.execute(select(func.max(SyncLog.rev)))).scalar() or 0
        await session.execute(text("INSERT OR IGNORE INTO sync_cursors (as_of) VALUES (:a)"), {"a": as_of})
        await session.commit()
    query = select(SyncLog).where(SyncLog.owner_id == user.id, SyncLog.rev <= as_of,
                                  SyncLog.rev > max(last, since_n or 0))
    if since_n is None:
        query = query.where(SyncLog.deleted.is_(False))
    rows = list((await session.execute(query.order_by(SyncLog.rev).limit(n + 1))).scalars())
    more, rows = len(rows) > n, rows[:n]
    items = await _items(session, [r for r in rows if not r.deleted])
    changes = []
    for r in rows:
        kind, _, rest = r.uri.partition("/")
        uri = documents.hm_uri(kind, rest)
        if r.deleted:
            changes.append({"uri": uri, "rev": r.rev, "deleted": True})
        elif r.uri in items:
            body, res = items[r.uri]
            changes.append({"uri": uri, "rev": r.rev, "item": body, "resources": res})
    return 200, {"as_of": as_of, "scope": scope(user),
                 "next": f"{as_of}.{rows[-1].rev}.{'' if since_n is None else since_n}" if more else None,
                 "changes": changes}


# ---------------------------------------------------------------- the write headers

async def rev(session: AsyncSession, kind: str, item_id) -> Optional[int]:
    return (await session.execute(select(SyncLog.rev).where(SyncLog.uri == f"{kind}/{item_id}"))).scalar()


def if_match(header: Optional[str]) -> Optional[str]:
    """The rev a draft was made from, or None without the header; ValueError if malformed."""
    if header is None:
        return None
    want = header.strip()
    if not (len(want) > 2 and want[0] == want[-1] == '"' and want[1:-1].isdigit()):
        raise ValueError('If-Match: a quoted revision, "<rev>"')
    return want[1:-1]


async def tombstone(session: AsyncSession, user: User, kind: str, item_id: str) -> Optional[dict]:
    """§16 410's tombstone for an item of this person's deleted since the draft was read."""
    row = (await session.execute(select(SyncLog).where(
        SyncLog.uri == f"{kind}/{item_id}", SyncLog.owner_id == user.id,
        SyncLog.deleted.is_(True)))).scalar_one_or_none()
    if row is None:
        return None
    return {"uri": documents.hm_uri(kind, item_id), "rev": row.rev, "deleted": True}


def _json(body: dict, status: int, headers: Optional[dict] = None):
    from fastapi.responses import JSONResponse
    return JSONResponse(body, status_code=status, headers=headers)


async def precheck(session: AsyncSession, request, user: User, kind: str, item_id: str):
    """Before the access check of an edit or a delete: 400 for a malformed `If-Match`, 410 with
    the tombstone for an item of this person's deleted since the draft was read; else None."""
    try:
        want = if_match(request.headers.get("if-match"))
    except ValueError as e:
        return _json({"error": str(e)}, 400)
    if want is None or kind not in KINDS:
        return None
    gone = await tombstone(session, user, kind, item_id)
    return None if gone is None else _json({"error": "deleted since it was read", "tombstone": gone}, 410)


async def stale(session: AsyncSession, request, kind: str, row, item):
    """After access: 412 with the current item for a draft made from another rev; else None."""
    want = if_match(request.headers.get("if-match"))
    if want is None:
        return None
    now = await rev(session, kind, row.id)
    if str(now) == want:
        return None
    return _json({"error": "changed since it was read", "rev": now, "current": item(kind, row)},
                 412, {"ETag": f'"{now}"'})


async def tagged(session: AsyncSession, kind: str, item_id: int, body: dict, created: bool = False):
    """A single-item action's answer with §16's `ETag`, and a create's `Location`."""
    headers = {"ETag": f'"{await rev(session, kind, item_id)}"'}
    if created:
        headers["Location"] = documents.hm_uri(kind, item_id)
    return _json(body, 201 if created else 200, headers)
