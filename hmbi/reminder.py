"""Reminder engine: compute what is due, record it in the ledger, send it.

Rewritten in 1.0.0. The 0.5.x engine never fired a direct reminder (its
trigger function returned None), evaluated rules every minute on a per-rule
RRULE that any user could set to SECONDLY, ignored the rule's offset, reused
a rule id as a reminder id, compared naive and aware datetimes, and marked a
reminder sent when Telegram had refused it (review 2026-09-23).

The model now:

- A **direct reminder** belongs to one event or task and has an offset.
- A **rule** matches the owner's events and/or tasks (type, title substring,
  source) and has an offset.
- The **fire time** is occurrence + offset. An event's occurrences come from
  its RRULE, expanded in its own zone (hmbi/recurrence.py). A task has one
  occurrence, its due date.
- Each tick looks back CATCH_UP: everything whose fire time fell in
  (now - CATCH_UP, now] and whose occurrence is not over yet is written to
  `reminder_sends` under a unique key, then every pending row is sent. A key
  that exists is skipped, so a tick can run as often as it likes, and a pod
  that was down for less than CATCH_UP catches up when it comes back.
- A failed send is retried with backoff up to MAX_ATTEMPTS, with the error
  kept on the row, and counted in /metrics.

Only the web container runs this (the poller never starts it), so nothing is
sent twice from two processes.
"""

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi import lessons
from hmbi.models import Event, Reminder, ReminderRule, ReminderSend, Task, User
from hmbi.timeutil import as_utc, to_local, utcnow

logger = logging.getLogger(__name__)

CATCH_UP = timedelta(hours=6)
# An event that started less than this long ago is still worth a reminder
# ("starts now", sent a minute late); one that started earlier is not.
GRACE = timedelta(minutes=30)
MAX_OFFSET = timedelta(days=90)
MAX_ATTEMPTS = 5
CHANNELS = ("telegram", "in_view")

_DURATION = re.compile(
    r"^(?P<sign>[+-])?P(?:(?P<w>\d{1,3})W)?(?:(?P<d>\d{1,3})D)?"
    r"(?:T(?:(?P<h>\d{1,4})H)?(?:(?P<m>\d{1,6})M)?)?$")


class BadOffset(ValueError):
    pass


def parse_offset(value: str) -> timedelta:
    """Strict ISO 8601 duration: [+-]P[nW][nD][T[nH][nM]], within 90 days.
    Negative is before the item, positive after. "PT0M" is at the start."""
    m = _DURATION.match((value or "").strip().upper())
    if not m or value.strip().upper() in ("P", "-P", "+P", "PT", "-PT", "+PT") \
            or value.strip().upper().endswith("T"):
        raise BadOffset("offset must look like -P1D, -PT2H or PT0M")
    delta = timedelta(weeks=int(m["w"] or 0), days=int(m["d"] or 0),
                      hours=int(m["h"] or 0), minutes=int(m["m"] or 0))
    if abs(delta) > MAX_OFFSET:
        raise BadOffset("offset must be within 90 days")
    return -delta if m["sign"] == "-" else delta


def check_channel(channel: str) -> str:
    if channel not in CHANNELS:
        raise ValueError("channel must be telegram or in_view")
    return channel


def describe_offset(delta: timedelta) -> str:
    mins = int(abs(delta).total_seconds() // 60)
    if mins == 0:
        return "now"
    d, rem = divmod(mins, 1440)
    h, m = divmod(rem, 60)
    parts = [f"{d}d" if d else "", f"{h}h" if h else "", f"{m}m" if m else ""]
    return " ".join(p for p in parts if p) + (" before" if delta < timedelta(0) else " after")


@dataclass
class Due:
    key: str
    owner_id: int
    channel: str
    title: str
    message: str
    occurrence_at: datetime
    fire_at: datetime
    reminder_id: Optional[int] = None
    rule_id: Optional[int] = None
    event_id: Optional[int] = None
    task_id: Optional[int] = None


def _message(template: Optional[str], title: str, when: datetime, tz: str | None) -> str:
    local = to_local(when, tz).strftime("%a %d.%m %H:%M")
    if template:
        return template.replace("{title}", title).replace("{when}", local)[:1000]
    return f"Reminder: {title}, {local}"


def _event_fires(ev: Event, offset: timedelta, lo: datetime, hi: datetime, closed: list) -> list[tuple[datetime, datetime]]:
    """(occurrence, fire) pairs of an event whose fire time is in (lo, hi]."""
    occ = lessons.expand(ev, lo - offset, hi - offset + timedelta(seconds=1), closed)
    return [(o, o + offset) for o, _ in occ if lo < o + offset <= hi]


def _task_fires(t: Task, offset: timedelta, lo: datetime, hi: datetime) -> list[tuple[datetime, datetime]]:
    if t.due_date is None:
        return []
    due = as_utc(t.due_date)
    return [(due, due + offset)] if lo < due + offset <= hi else []


async def _user_tz(session: AsyncSession, cache: dict, owner_id: int) -> str:
    if owner_id not in cache:
        from hmbi.config import settings
        cache[owner_id] = settings.tz
    return cache[owner_id]


async def compute_due(session: AsyncSession, lo: datetime, hi: datetime,
                      owner_id: Optional[int] = None) -> list[Due]:
    """Every reminder whose fire time is in (lo, hi], for one owner or all.
    Pure computation: nothing is written."""
    now = utcnow()
    out: list[Due] = []
    tzs: dict = {}

    def alive(occ: datetime) -> bool:
        return occ > min(now, hi) - GRACE

    spans: dict[int, list] = {}

    async def closed(ev: Event) -> list:
        if not ev.lesson:
            return []
        if ev.owner_id not in spans:
            spans[ev.owner_id] = await lessons.closings(session, ev.owner_id)
        return spans[ev.owner_id]

    # Direct reminders
    q = select(Reminder).where(Reminder.enabled.is_(True))
    if owner_id is not None:
        q = q.where(Reminder.owner_id == owner_id)
    for rem in (await session.execute(q)).scalars():
        try:
            offset = parse_offset(rem.offset)
        except BadOffset:
            continue
        if rem.event_id:
            ev = await session.get(Event, rem.event_id)
            if ev is None or ev.cancelled:
                continue
            pairs, title, tz = _event_fires(ev, offset, lo, hi, await closed(ev)), ev.title, ev.timezone
        else:
            t = await session.get(Task, rem.task_id)
            if t is None or t.completed:
                continue
            pairs, title, tz = _task_fires(t, offset, lo, hi), t.title, await _user_tz(session, tzs, t.owner_id)
        for occ, fire in pairs:
            if not alive(occ):
                continue
            out.append(Due(
                key=f"rem:{rem.id}:{occ.isoformat()}", owner_id=rem.owner_id, channel=rem.channel,
                title=title, message=_message(rem.message_template, title, occ, tz),
                occurrence_at=occ, fire_at=fire, reminder_id=rem.id,
                event_id=rem.event_id, task_id=rem.task_id))

    # Rules
    q = select(ReminderRule).where(ReminderRule.enabled.is_(True))
    if owner_id is not None:
        q = q.where(ReminderRule.owner_id == owner_id)
    for rule in (await session.execute(q)).scalars():
        try:
            offset = parse_offset(rule.offset)
        except BadOffset:
            continue
        crit = rule.match_criteria or {}
        kind = crit.get("type") or "both"
        needle = (crit.get("title_contains") or "").strip()
        if kind in ("event", "both"):
            eq = select(Event).where(
                Event.owner_id == rule.owner_id, Event.cancelled.is_(False),
                or_(Event.rrule.isnot(None),
                    Event.dtstart.between(lo - offset - timedelta(days=1), hi - offset + timedelta(days=1))))
            if needle:
                eq = eq.where(Event.title.ilike(f"%{needle}%"))
            if crit.get("source_type"):
                eq = eq.where(Event.source_type == crit["source_type"])
            for ev in (await session.execute(eq)).scalars():
                for occ, fire in _event_fires(ev, offset, lo, hi, await closed(ev)):
                    if alive(occ):
                        out.append(Due(
                            key=f"rule:{rule.id}:e{ev.id}:{occ.isoformat()}", owner_id=rule.owner_id,
                            channel=rule.channel, title=ev.title,
                            message=_message(rule.message_template, ev.title, occ, ev.timezone),
                            occurrence_at=occ, fire_at=fire, rule_id=rule.id, event_id=ev.id))
        if kind in ("task", "both"):
            tq = select(Task).where(
                Task.owner_id == rule.owner_id, Task.completed.is_(False),
                Task.due_date.between(lo - offset, hi - offset))
            if needle:
                tq = tq.where(Task.title.ilike(f"%{needle}%"))
            for t in (await session.execute(tq)).scalars():
                for occ, fire in _task_fires(t, offset, lo, hi):
                    if alive(occ):
                        tz = await _user_tz(session, tzs, t.owner_id)
                        out.append(Due(
                            key=f"rule:{rule.id}:t{t.id}:{occ.isoformat()}", owner_id=rule.owner_id,
                            channel=rule.channel, title=t.title,
                            message=_message(rule.message_template, t.title, occ, tz),
                            occurrence_at=occ, fire_at=fire, rule_id=rule.id, task_id=t.id))
    return out


async def record_due(session: AsyncSession, now: datetime) -> int:
    """Write every reminder due in the catch-up window to the ledger. Returns
    how many were new."""
    new = 0
    for d in await compute_due(session, now - CATCH_UP, now):
        res = await session.execute(insert(ReminderSend).values(
            owner_id=d.owner_id, dedupe_key=d.key[:120], reminder_id=d.reminder_id,
            rule_id=d.rule_id, event_id=d.event_id, task_id=d.task_id, channel=d.channel,
            title=d.title[:500], message=d.message, occurrence_at=d.occurrence_at,
            fire_at=d.fire_at, status="pending", attempts=0, created_at=now,
        ).on_conflict_do_nothing(index_elements=["dedupe_key"]))
        new += res.rowcount or 0
    await session.commit()
    return new


async def _deliver(session: AsyncSession, send: ReminderSend) -> None:
    if send.channel == "in_view":
        return  # shown by the app from the ledger (/api/reminders/due)
    if send.channel == "telegram":
        user = await session.get(User, send.owner_id)
        from hmbi.telegram import chats_concerning, send_reminder
        chats = await chats_concerning(session, user) if user else []
        if not chats:
            raise RuntimeError("no approved Telegram chat concerns this account")
        failed = None
        for chat in chats:          # every chat that names this person; one refusing does not hold back the rest
            try:
                await send_reminder(chat, send.message)
            except Exception as e:
                failed = failed or e
        if failed:
            raise failed
        return
    raise RuntimeError(f"channel {send.channel} is not available")


async def deliver_pending(session: AsyncSession, now: datetime) -> None:
    rows = (await session.execute(
        select(ReminderSend).where(
            ReminderSend.status == "pending",
            or_(ReminderSend.next_try_at.is_(None), ReminderSend.next_try_at <= now),
        ).order_by(ReminderSend.fire_at).limit(100)
    )).scalars().all()
    for send in rows:
        send.attempts += 1
        try:
            await _deliver(session, send)
        except Exception as e:
            send.last_error = f"{type(e).__name__}: {e}"[:500]
            if send.attempts >= MAX_ATTEMPTS:
                send.status = "failed"
                logger.error("reminder send %s failed for good: %s", send.id, send.last_error)
            else:
                send.next_try_at = now + timedelta(minutes=2 ** send.attempts)
                logger.warning("reminder send %s failed, retrying: %s", send.id, send.last_error)
        else:
            send.status, send.sent_at, send.last_error = "sent", now, None
            if send.rule_id:
                rule = await session.get(ReminderRule, send.rule_id)
                if rule:
                    rule.last_triggered = now
                    rule.trigger_count = (rule.trigger_count or 0) + 1
            elif send.reminder_id:
                rem = await session.get(Reminder, send.reminder_id)
                if rem:
                    rem.last_triggered = now
        await session.commit()


async def tick(now: Optional[datetime] = None) -> None:
    from hmbi.database import db_session_factory
    now = now or utcnow()
    async with db_session_factory() as session:
        await record_due(session, now)
        await deliver_pending(session, now)


async def prune(session: AsyncSession, keep_days: int = 90) -> None:
    """Housekeeping: ledger rows older than keep_days (caller commits)."""
    from sqlalchemy import delete
    await session.execute(delete(ReminderSend).where(
        ReminderSend.fire_at < utcnow() - timedelta(days=keep_days)))


# ---- the loop ------------------------------------------------------------------

_task: Optional[asyncio.Task] = None
# Monotonic time of the last pass that finished, for /metrics. A wedged or
# crashing loop shows as a growing age; monotonic, so a clock step does not
# report a loop stuck since before boot (hmkit blocks/observability.md).
_last_tick: Optional[float] = None


def tick_age_seconds() -> Optional[float]:
    return None if _last_tick is None else time.monotonic() - _last_tick


async def _loop(interval: int) -> None:
    global _last_tick
    while True:
        try:
            await tick()
            _last_tick = time.monotonic()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("reminder tick failed")
        await asyncio.sleep(interval)


async def start_reminder_engine(check_interval: int = 60):
    global _task
    if _task is None:
        _task = asyncio.create_task(_loop(check_interval))
        logger.info("Reminder engine started")


async def stop_reminder_engine():
    global _task
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
        _task = None
