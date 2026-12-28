"""Information sources as plugins (hmbi#54, docs/architecture.md, "Sources").

A source is a directory here: `source.json`, its descriptor (`hmbi-source/1`),
and `__init__.py`, which fetches. What a source does not do is everything that
went wrong once in one source and must not go wrong again in the next:

- **Structured data speaks iCalendar to the runner.** `fetch` returns blobs
  or MixedResult; `hmbi.ical` reads the calendars, so zones, UIDs, changed occurrences and the
  provenance gate (a row a person edited is never overwritten) are read one
  way. A source that built rows itself would be a second parser, and the first
  one took a rework to get right (ical.py). MixedResult messages go through
  the shared, explicitly opted-in evidence/reconciliation path in source_ai.
- **A failed fetch changes nothing.** The error goes on the config row and is
  shown. An empty answer is exactly what "everything was deleted" looks like,
  so only a fetch that succeeded may delete (caldav.py, 1.1.0).
- **Deletion is scoped**: a row this config gave us (`source_ref` is
  `<id>:<config id>`) that the source no longer returns, although it has an
  occurrence inside the source's window, and that nobody edited.
- **Lands directly**, as iCal and CalDAV always have:
  a structured source is not a guess to review, and the gate above is what
  keeps it off a person's words. A source that `lands` in `review` proposes
  each item instead (`propose`) until the person switches its `automatic`
  setting on.
- **`adopt: lessons`** connects a source by itself for a person who has
  lessons, once HMC holds a home. Removing it leaves a row that says so, or it
  would be back within the minute.
- **Drop-ins require consent.** Administration reads descriptors from a
  second root under the data directory. Only its persisted opt-in allows
  the same loader to import their code and the runner to sync them.
"""

import asyncio
import importlib
import importlib.util
import hashlib
import json
import logging
import re
import sys
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Awaitable, Callable

from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi.models import Event, SourceConfig, SourceType, Task
from hmbi.sources.mixed import MixedResult, Message, Scope, normalize
from hmbi.timeutil import as_utc, utcnow

logger = logging.getLogger(__name__)

SCHEMA = "hmbi-source/1"
LANGS = ("en", "ru", "de")
INPUT_TYPES = ("string", "url", "secret", "bool")
REMOVED = "_removed"  # in the settings of an `adopt` source a person removed
TICK = 60  # seconds between scheduler passes; a source's own `every` decides


class SourceError(Exception):
    """A fetch that failed; the text is safe to show (no hosts, no ports)."""


class BadDescriptor(ValueError):
    pass


@dataclass
class Source:
    id: str
    name: dict
    description: dict
    every: int
    back: int
    forward: int
    lands: str  # direct, review
    source_type: SourceType
    config_key: str
    settings: list
    fetch: Callable[[SourceConfig, object, object], Awaitable[list[bytes] | MixedResult]]
    dropin: bool = False
    messages: bool = False
    adopt: str | None = None

    @property
    def ref_prefix(self) -> str:
        return self.id

    def public(self) -> dict:
        """The descriptor as the web draws it."""
        return {"id": self.id, "name": self.name, "description": self.description,
                "every": self.every, "settings": self.settings, "messages": self.messages,
                "lands": self.lands}


def _text(d, where: str) -> dict:
    if not isinstance(d, dict) or "en" not in d or set(d) - set(LANGS) \
            or not all(isinstance(v, str) and v for v in d.values()):
        raise BadDescriptor(f"{where}: an en/ru/de text with en")
    return d


def check(doc: dict, sid: str) -> dict:
    """Refuse a descriptor that the runner or the form could not use, by name."""
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise BadDescriptor(f"{sid}: schema is not {SCHEMA}")
    if doc.get("id") != sid:
        raise BadDescriptor(f"{sid}: id must be the directory name")
    allowed = {"schema", "id", "name", "description", "every", "window", "lands",
               "source_type", "config_key", "settings", "hosts", "messages", "adopt"}
    if set(doc) - allowed:
        raise BadDescriptor(f"{sid}: unknown keys {sorted(set(doc) - allowed)}")
    if not isinstance(doc.get("messages", False), bool):
        raise BadDescriptor(f"{sid}.messages: true or false")
    hosts = doc.get("hosts", [])
    if not isinstance(hosts, list) or not all(
            isinstance(h, str) and len(h) <= 253 and
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", h)
            for h in hosts):
        raise BadDescriptor(f"{sid}.hosts: a list of host names")
    if not isinstance(doc.get("config_key", sid), str) or not doc.get("config_key", sid):
        raise BadDescriptor(f"{sid}.config_key: nonempty text")
    _text(doc.get("name"), f"{sid}.name")
    _text(doc.get("description"), f"{sid}.description")
    every = doc.get("every")
    if not isinstance(every, int) or isinstance(every, bool) or every < 300:
        raise BadDescriptor(f"{sid}.every: whole seconds, at least 300")
    w = doc.get("window") or {}
    if set(w) - {"back", "forward"} or not all(isinstance(v, int) and 0 <= v <= 800 for v in w.values()):
        raise BadDescriptor(f"{sid}.window: back/forward days, 0-800")
    lands = doc.get("lands", "direct")
    if lands not in ("direct", "review"):
        raise BadDescriptor(f"{sid}.lands: direct or review")
    if lands == "review" and (doc.get("messages") or not any(
            isinstance(f, dict) and (f.get("key"), f.get("type")) == ("automatic", "bool")
            for f in doc.get("settings") or [])):
        raise BadDescriptor(f"{sid}.lands: review needs a bool setting `automatic`, and no messages")
    if doc.get("adopt", "lessons") != "lessons":
        raise BadDescriptor(f"{sid}.adopt: only lessons is built")
    if doc.get("source_type", "SOURCE") not in SourceType.__members__:
        raise BadDescriptor(f"{sid}.source_type: a SourceType member")
    keys = {"sync_enabled", "ai_enabled"}
    for f in doc.get("settings") or []:
        k = f.get("key") if isinstance(f, dict) else None
        if not isinstance(k, str) or not k.isidentifier() or k in keys:
            raise BadDescriptor(f"{sid}.settings: each needs a unique identifier key")
        keys.add(k)
        if set(f) - {"key", "type", "label", "help", "required", "default"}:
            raise BadDescriptor(f"{sid}.settings.{k}: unknown keys")
        if f.get("type") not in INPUT_TYPES:
            raise BadDescriptor(f"{sid}.settings.{k}.type: one of {', '.join(INPUT_TYPES)}")
        _text(f.get("label"), f"{sid}.settings.{k}.label")
        if "help" in f:
            _text(f["help"], f"{sid}.settings.{k}.help")
        if f["type"] == "secret" and "default" in f:
            raise BadDescriptor(f"{sid}.settings.{k}: a secret has no default")
    return doc


def _descriptor(path: Path) -> dict:
    sid = path.name
    try:
        doc = json.loads((path / "source.json").read_text())
    except (OSError, ValueError) as e:
        raise BadDescriptor(f"{sid}: source.json unreadable ({e.__class__.__name__})")
    check(doc, sid)
    return doc


def _load(path: Path, *, dropin: bool = False, doc: dict | None = None) -> Source:
    """One descriptor and loader for both roots. Caller gates foreign code."""
    sid = path.name
    doc = _descriptor(path) if doc is None else doc
    if dropin:
        if not dropins_allowed():
            raise BadDescriptor(f"{sid}: third-party sources are disabled")
        name = f"{__name__}._dropin_{hashlib.sha256(str(path.resolve()).encode()).hexdigest()}"
        # A package spec supports relative imports without adding the data
        # volume to sys.path or letting a drop-in shadow a built-in module.
        spec = importlib.util.spec_from_file_location(name, path / "__init__.py",
                                                    submodule_search_locations=[str(path)])
        if spec is None or spec.loader is None:
            raise BadDescriptor(f"{sid}: no module")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            for key in list(sys.modules):
                if key == name or key.startswith(name + "."):
                    del sys.modules[key]
            raise
    else:
        mod = importlib.import_module(f"{__name__}.{sid}")
    if not callable(getattr(mod, "fetch", None)):
        raise BadDescriptor(f"{sid}: the module has no fetch")
    w = doc.get("window") or {}
    return Source(id=sid, name=doc["name"], description=doc["description"],
                  every=doc["every"], back=w.get("back", 60), forward=w.get("forward", 400),
                  lands=doc.get("lands", "direct"), adopt=None if dropin else doc.get("adopt"),
                  source_type=SourceType[doc.get("source_type", "SOURCE")],
                  config_key=doc.get("config_key", sid), settings=doc.get("settings") or [],
                  fetch=mod.fetch, dropin=dropin, messages=doc.get("messages", False))


_registry: dict[str, Source] | None = None


def _builtins() -> dict[str, Source]:
    """Every built-in source, read once. A bad descriptor raises at start, so
    a release that ships one fails its tests rather than a person's sync."""
    global _registry
    if _registry is None:
        here = Path(__file__).parent
        _registry = {p.name: _load(p) for p in sorted(here.iterdir())
                     if p.is_dir() and (p / "source.json").exists()}
    return _registry


# Cached for the process lifetime, including failures: an invalid integration
# must not execute again on every request. Restart after replacing its code.
_dropins: dict[Path, Source | None] = {}
_fetches: set[asyncio.Task] = set()
_consent_epoch = 0


def dropin_root() -> Path | None:
    """`sources/` beside the SQLite file. Another database names no data
    directory, so it has no drop-ins rather than a guessed path."""
    from hmbi.config import settings
    from hmbi.database import _sqlite_path
    db = _sqlite_path(settings.database_url)
    return Path(db).parent / "sources" if db else None


def dropins_allowed() -> bool:
    from hmbi import policy
    return policy.get("source_dropins_allowed") is True


def _discover() -> tuple[list[tuple[Path, dict | None, str]], bool]:
    """Descriptor-only preflight; never imports, even while opted in."""
    root = dropin_root()
    try:
        paths = sorted(root.iterdir()) if root and root.exists() else []
    except OSError:
        return [], True
    builtins = _builtins()
    keys = {s.config_key for s in builtins.values()}
    found = []
    for path in paths:
        if not path.is_dir() or path.name.startswith(".") or path.name == "__pycache__":
            continue
        doc, state = None, "available"
        try:
            doc = _descriptor(path)
            if "hosts" not in doc:
                raise BadDescriptor(f"{path.name}: hosts must be declared")
            if path.name in builtins:
                state = "id_collision"
            elif doc.get("config_key", path.name) in keys:
                state = "config_collision"
            else:
                keys.add(doc.get("config_key", path.name))
        except (Exception, SystemExit):
            doc = None
            state = "invalid_descriptor"
        found.append((path, doc, state))
    return found, False


def dropin_inventory() -> dict:
    found, error = _discover()
    items = []
    for path, doc, state in found:
        if state == "available" and dropins_allowed() and path in _dropins:
            state = "loaded" if _dropins[path] else "load_error"
        items.append({"id": path.name, "name": (doc or {}).get("name", {}),
                      "hosts": (doc or {}).get("hosts", []), "status": state})
    return {"dropins": items, "root_error": error}


def registry() -> dict[str, Source]:
    """Built-ins plus valid drop-ins only while instance consent is on."""
    builtins = _builtins()
    if not dropins_allowed():
        return builtins
    active = dict(builtins)
    found, _ = _discover()
    for path, doc, state in found:
        if state != "available":
            continue
        if path not in _dropins:
            try:
                _dropins[path] = _load(path, dropin=True, doc=doc)
            except (Exception, SystemExit):
                # Do not echo foreign exceptions: they may contain credentials.
                logger.warning("drop-in %s could not be loaded", path.name)
                _dropins[path] = None
        if _dropins[path] is not None:
            active[path.name] = _dropins[path]
    return active


def stop_dropin_fetches() -> None:
    """Revoking consent also cancels any asynchronous fetch already running."""
    global _consent_epoch
    _consent_epoch += 1
    for task in tuple(_fetches):
        task.cancel()


def get(sid: str) -> Source | None:
    return registry().get(sid)


def for_config(sc: SourceConfig) -> Source | None:
    return next((s for s in registry().values() if s.config_key == sc.config_key), None)


async def config_of(session: AsyncSession, src: Source, owner_id: int) -> SourceConfig | None:
    return (await session.execute(select(SourceConfig).where(
        SourceConfig.owner_id == owner_id,
        SourceConfig.config_key == src.config_key))).scalar_one_or_none()


def ref(src: Source, sc: SourceConfig) -> str:
    return f"{src.ref_prefix}:{sc.id}"


async def tag(session: AsyncSession, src: Source, sc: SourceConfig) -> None:
    """Give everything this connection brought in its `concerns` (contract 2.1 household): the
    events and tasks, the proposals and the letters. Run after every write through it and when a
    person changes whom it concerns, so a row is never left with an older answer. Caller commits."""
    from hmbi.models import Proposal, SourceMessage
    r, who = ref(src, sc), sc.concerns
    for model in (Event, Task, Proposal):
        # updated_at kept: a tag is not an edit, and the source undo compares it (source_ai.snapshot).
        keep = {"updated_at": model.updated_at} if hasattr(model, "updated_at") else {}
        await session.execute(update(model).where(
            model.owner_id == sc.owner_id, model.source_type == src.source_type,
            model.source_ref == r).values(concerns=who, **keep))
    await session.execute(update(SourceMessage).where(
        SourceMessage.config_id == sc.id).values(concerns=who))


async def apply(session: AsyncSession, src: Source, sc: SourceConfig, blobs: list[bytes],
                start, end, *, complete: bool = True, complete_prefixes: tuple[str, ...] = (),
                refused: frozenset = frozenset()) -> dict:
    """Upsert what the source returned and delete what it no longer has.
    `refused` holds the `_said` of items a person rejected. Caller commits."""
    from hmbi.ical import BadCalendar, ImportResult, parse, upsert
    from hmbi.recurrence import occurrences
    r = ref(src, sc)
    result = ImportResult()
    for blob in blobs:
        try:
            items, skipped = parse(blob)
        except BadCalendar:
            result.skipped += 1
            continue
        result.skipped += skipped
        for item in items:
            if _said(item) in refused:
                continue
            await upsert(session, sc.owner_id, item, src.source_type, r, result)
    rows = (await session.execute(select(Event).where(
        Event.owner_id == sc.owner_id, Event.source_type == src.source_type,
        Event.source_ref == r, Event.source_origin == "structured"))).scalars().all()
    gone = []
    for e in rows if not result.skipped else ():
        if not complete and not (e.uid or "").startswith(complete_prefixes):
            continue
        if (e.uid, as_utc(e.recurrence_id)) in result.seen or e.human_edited:
            continue
        length = (as_utc(e.dtend) - as_utc(e.dtstart)) if e.dtend else timedelta(0)
        if occurrences(e.dtstart, e.timezone, e.rrule, start - length, end, e.exdates, e.rdates):
            gone.append(e.id)
    if gone:
        await session.execute(delete(Event).where(Event.id.in_(gone)))
    await tag(session, src, sc)
    return {"created": result.created, "updated": result.updated, "kept": result.kept,
            "deleted": len(gone), "skipped": result.skipped}


def _said(item) -> tuple:
    """What a person decided on: this item, under this name, on these dates."""
    from hmbi.ical import proposal_item
    p = proposal_item(item)
    return p["uid"], p["title"], p.get("dtstart"), p.get("dtend")


async def _proposals(session: AsyncSession, src: Source, sc: SourceConfig) -> list:
    from hmbi.models import Proposal
    return list((await session.execute(select(Proposal).where(
        Proposal.owner_id == sc.owner_id, Proposal.source_type == src.source_type,
        Proposal.source_ref == ref(src, sc)))).scalars())


def _was(p) -> tuple:
    """A proposal as `_said`: the source's words, not the ones a person edited on accepting."""
    raw = p.raw_payload or {}
    return raw.get("uid"), raw.get("title"), raw.get("dtstart"), raw.get("dtend")


async def propose(session: AsyncSession, src: Source, sc: SourceConfig, blobs: list[bytes]) -> dict:
    """Queue what the source returned on Review, each item once: a decided one is asked again only
    under other dates, and a waiting one the source changed or dropped changes or goes. Nothing
    already in the calendar is touched. Caller commits."""
    from hmbi.ical import BadCalendar, find_existing, parse, proposal_item
    from hmbi.ingest import save_extracted_item
    from hmbi.models import User
    owner = await session.get(User, sc.owner_id)
    held = await _proposals(session, src, sc)
    decided = {_was(p) for p in held if p.status != "pending"}
    waiting = {(p.raw_payload or {}).get("uid"): p for p in held if p.status == "pending"}
    created = updated = skipped = 0
    seen = set()
    for blob in blobs:
        try:
            items, bad = parse(blob)
        except BadCalendar:
            skipped += 1
            continue
        skipped += bad
        # Review lists the newest first: the next one to come is made last.
        for item in sorted(items, key=lambda i: str(i.fields.get("dtstart") or ""), reverse=True):
            if not item.uid or item.fields.get("cancelled") or _said(item) in decided:
                continue
            row = await find_existing(session, sc.owner_id, item.kind, item.uid, item.recurrence_id,
                                      src.source_type, ref(src, sc))
            if row is not None and (row.human_edited or (row.title, as_utc(row.dtstart), as_utc(row.dtend))
                                    == tuple(item.fields[k] for k in ("title", "dtstart", "dtend"))):
                continue
            seen.add(item.uid)
            old = waiting.get(item.uid)
            if old is not None and _was(old) == _said(item):
                continue
            if old is not None:
                await session.delete(old)
                updated += 1
            else:
                created += 1
            await save_extracted_item(session, owner, {**proposal_item(item), "provider": src.id},
                                      src.source_type, ref(src, sc))
    gone = [p for uid, p in waiting.items() if uid not in seen] if not skipped else []
    for p in gone:
        await session.delete(p)
    await session.flush()
    await tag(session, src, sc)
    return {"created": created, "updated": updated, "kept": 0, "deleted": len(gone), "skipped": skipped}


async def _settle(session: AsyncSession, src: Source, sc: SourceConfig) -> None:
    """Switched to automatic: what still waits on Review is in the calendar now."""
    for p in await _proposals(session, src, sc):
        if p.status == "pending":
            p.status, p.decided_at = "accepted", utcnow()
            p.event_id = await session.scalar(select(Event.id).where(
                Event.owner_id == sc.owner_id, Event.source_type == src.source_type,
                Event.source_ref == ref(src, sc), Event.uid == (p.raw_payload or {}).get("uid")))


async def sync(session: AsyncSession, sc: SourceConfig) -> dict:
    """One sync of one config; records the outcome on it and commits."""
    src = for_config(sc)
    if src is None:
        return {"ok": False, "error": "source unavailable"}
    sid, owner, stamp = sc.id, sc.owner_id, sc.created_at  # read before rollback expires the row
    now = utcnow()
    start, end = now - timedelta(days=src.back), now + timedelta(days=src.forward)
    epoch = _consent_epoch

    def revoked():
        return src.dropin and (not dropins_allowed() or epoch != _consent_epoch)

    async def fetch_dropin():
        try:
            return await src.fetch(sc, start, end)
        except SystemExit:
            # asyncio propagates SystemExit from a child task to the loop;
            # convert it inside the task so one bad integration stays isolated.
            raise SourceError("source fetch failed") from None

    try:
        if src.dropin:
            task = asyncio.create_task(fetch_dropin())
            _fetches.add(task)
            try:
                blobs = await task
            except asyncio.CancelledError:
                if revoked() and not asyncio.current_task().cancelling():
                    return {"ok": False, "error": "source unavailable"}
                raise
            finally:
                _fetches.discard(task)
        else:
            blobs = await src.fetch(sc, start, end)
        if revoked():
            return {"ok": False, "error": "source unavailable"}
        try:
            mixed = normalize(blobs, Scope(person_id=owner, source_id=src.id, config_id=sid))
        except ValueError:
            raise SourceError("invalid source result") from None
        # The fetch may outlive removal/reconfiguration. Never apply its old snapshot to a reused id.
        await session.commit()
        await session.execute(text("BEGIN IMMEDIATE"))
        sc = await session.get(SourceConfig, sid, populate_existing=True)
        if sc is None or sc.created_at != stamp or sc.owner_id != owner:
            raise SourceError("source configuration changed")
        if src.lands == "review" and not (sc.settings or {}).get("automatic"):
            summary = await propose(session, src, sc, mixed.calendars)
        else:
            refused = frozenset(_was(p) for p in await _proposals(session, src, sc)
                                if p.status == "rejected") if src.lands == "review" else frozenset()
            summary = await apply(session, src, sc, mixed.calendars, start, end,
                                  complete=mixed.calendar_complete,
                                  complete_prefixes=mixed.calendar_complete_prefixes, refused=refused)
            if src.lands == "review":
                await _settle(session, src, sc)
        if revoked():
            await session.rollback()
            return {"ok": False, "error": "source unavailable"}
    except (Exception, SystemExit) as e:
        if not src.dropin and not isinstance(e, SourceError):
            raise
        error = "source fetch failed" if src.dropin else str(e)
        await session.rollback()
        sc = await session.get(SourceConfig, sid)
        if sc is not None:
            sc.last_sync, sc.last_sync_status, sc.last_sync_error = now, "error", error
            await session.commit()
        logger.warning("%s sync for user %s failed: %s", src.id, owner, error)
        return {"ok": False, "error": error}
    sc.last_sync, sc.last_sync_status, sc.last_sync_error = now, "ok", None
    # Internal result metadata, outside editable descriptor settings. Persist on
    # success so availability survives page reloads without becoming an error.
    sc.settings = {**(sc.settings or {}), "_unavailable_modules": list(mixed.unavailable_modules),
                   "_module_errors": list(mixed.module_errors)}
    await session.commit()
    if mixed.messages:
        from hmbi import source_ai
        await source_ai.process(session, src, sid, mixed)
    logger.info("%s sync for user %s: %s", src.id, owner, summary)
    return {"ok": True, **summary, "unavailable_modules": list(mixed.unavailable_modules),
            "module_errors": list(mixed.module_errors)}


async def remove(session: AsyncSession, src: Source, sc: SourceConfig) -> None:
    """The config and the events it brought in. Events a person edited stay:
    they are that person's now. Caller commits."""
    await session.execute(delete(Event).where(
        Event.owner_id == sc.owner_id, Event.source_type == src.source_type,
        Event.source_ref == ref(src, sc), Event.human_edited.is_(False)))
    # Retained personal edits must not become members of a future reused config id.
    await session.execute(update(Event).where(
        Event.owner_id == sc.owner_id, Event.source_type == src.source_type,
        Event.source_ref == ref(src, sc), Event.human_edited.is_(True)).values(source_ref=None))
    await session.execute(delete(Task).where(
        Task.owner_id == sc.owner_id, Task.source_type == src.source_type,
        Task.source_ref == ref(src, sc), Task.human_edited.is_(False)))
    await session.execute(update(Task).where(
        Task.owner_id == sc.owner_id, Task.source_type == src.source_type,
        Task.source_ref == ref(src, sc), Task.human_edited.is_(True)).values(source_ref=None))
    if src.lands == "review":
        for p in await _proposals(session, src, sc):
            await session.delete(p)
    if src.adopt:
        sc.settings, sc.sync_enabled = {REMOVED: True}, False
        sc.last_sync = sc.last_sync_status = sc.last_sync_error = None
    else:
        await session.delete(sc)


async def adopt(session: AsyncSession) -> None:
    """Connect each `adopt` source for everybody with lessons who has no row for it. Commits."""
    import hmbi.runtime as runtime
    from hmbi import home
    from hmbi.models import User
    if home.region() is None:
        return
    for src in _builtins().values():
        if not src.adopt:
            continue
        people = (await session.execute(select(User).where(
            User.id.in_(select(Event.owner_id).where(Event.lesson.is_(True))),
            User.id.not_in(select(SourceConfig.owner_id).where(
                SourceConfig.config_key == src.config_key))))).scalars().all()
        for u in people:
            session.add(SourceConfig(
                owner_id=u.id, source_type=src.source_type, config_key=src.config_key,
                display_name=src.name["en"][:100], concerns=runtime.concerns(u.hmc_sub or u.username, None),
                settings={f["key"]: f["default"] for f in src.settings if "default" in f}))
        await session.commit()


def due(src: Source, sc: SourceConfig, now) -> bool:
    return sc.last_sync is None or now - as_utc(sc.last_sync) >= timedelta(seconds=src.every)


async def sync_due() -> None:
    """Every enabled config whose source's interval has passed since its last
    attempt. A failure counts as an attempt, so a broken source is retried on
    its interval and not every minute."""
    from hmbi.database import get_session
    by_key = {s.config_key: s for s in registry().values()}
    now = utcnow()
    async with get_session() as session:
        await adopt(session)
        rows = (await session.execute(select(SourceConfig).where(
            SourceConfig.config_key.in_(list(by_key)),
            SourceConfig.sync_enabled.is_(True)))).scalars().all()
        ids = [sc.id for sc in rows if due(by_key[sc.config_key], sc, now)]
    for sid in ids:
        try:
            async with get_session() as session:
                sc = await session.get(SourceConfig, sid)
                if sc is not None:
                    await sync(session, sc)
        except Exception:
            logger.exception("source sync of config %s raised", sid)


_task: asyncio.Task | None = None


async def _loop() -> None:
    await asyncio.sleep(60)  # let the app finish starting
    while True:
        await sync_due()
        await asyncio.sleep(TICK)


async def start_scheduler() -> None:
    global _task
    _builtins()  # Validate shipped sources at startup; drop-ins load lazily.
    if _task is None:
        _task = asyncio.create_task(_loop())


async def stop_scheduler() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
        _task = None
