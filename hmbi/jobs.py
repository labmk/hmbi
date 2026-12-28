"""Ingest jobs: work from outside, as rows (hmkit blocks/architecture.md).

A Telegram update used to be handled inline in the poll loop: an extraction of
up to two minutes held the loop, went past the liveness window, the poller was
restarted, and the unconfirmed batch arrived again as duplicate proposals
(review 2026-09-23). Now the loop only turns updates into rows, and a worker
runs the rows. The dedupe key makes queueing idempotent; the status makes a
crash recoverable; the attempts make a failure visible instead of silent.

One worker per kind, in one process, so claiming needs no lock beyond the
conditional UPDATE, and a row left `running` by a crash can only be the
worker's own, which is why it is requeued at start.
"""

import asyncio
import logging
from datetime import timedelta
from typing import Awaitable, Callable

from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi.models import IngestJob
from hmbi.timeutil import utcnow

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3


async def enqueue(session: AsyncSession, kind: str, dedupe_key: str, payload: dict) -> bool:
    """Queue a job unless one with this key exists (caller commits). True if new."""
    res = await session.execute(
        insert(IngestJob).values(
            kind=kind, dedupe_key=dedupe_key[:255], payload=payload,
            status="pending", attempts=0, created_at=utcnow(),
        ).on_conflict_do_nothing(index_elements=["dedupe_key"])
    )
    return res.rowcount == 1


async def _claim(session: AsyncSession, kind: str) -> IngestJob | None:
    now = utcnow()
    job = (await session.execute(
        select(IngestJob).where(
            IngestJob.kind == kind, IngestJob.status == "pending",
            (IngestJob.not_before.is_(None)) | (IngestJob.not_before <= now),
        ).order_by(IngestJob.id).limit(1)
    )).scalar_one_or_none()
    if job is None:
        return None
    res = await session.execute(
        update(IngestJob).where(IngestJob.id == job.id, IngestJob.status == "pending")
        .values(status="running", attempts=IngestJob.attempts + 1)
    )
    await session.commit()
    if res.rowcount != 1:
        return None
    await session.refresh(job)
    return job


async def _finish(session: AsyncSession, job: IngestJob, error: str | None) -> None:
    job = await session.get(IngestJob, job.id)
    if error is None:
        job.status, job.last_error, job.finished_at = "done", None, utcnow()
    elif job.attempts >= MAX_ATTEMPTS:
        job.status, job.last_error, job.finished_at = "failed", error[:2000], utcnow()
        logger.error("job %s (%s) failed for good: %s", job.id, job.kind, error[:300])
    else:
        job.status, job.last_error = "pending", error[:2000]
        job.not_before = utcnow() + timedelta(minutes=2 ** job.attempts)
        logger.warning("job %s (%s) failed, retrying: %s", job.id, job.kind, error[:300])
    await session.commit()


async def requeue_running(session_factory, kind: str) -> None:
    async with session_factory() as session:
        await session.execute(
            update(IngestJob).where(IngestJob.kind == kind, IngestJob.status == "running")
            .values(status="pending"))
        await session.commit()


async def run_worker(kind: str, handler: Callable[[dict], Awaitable[None]],
                     stop: asyncio.Event, idle: float = 2.0) -> None:
    """Run jobs of `kind` until `stop` is set. `handler` gets the payload and
    raises to fail the attempt."""
    from hmbi.database import db_session_factory as factory

    await requeue_running(factory, kind)
    while not stop.is_set():
        try:
            async with factory() as session:
                job = await _claim(session, kind)
            if job is None:
                try:
                    await asyncio.wait_for(stop.wait(), idle)
                except asyncio.TimeoutError:
                    pass
                continue
            error = None
            try:
                await handler(job.payload)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.exception("job %s (%s) raised", job.id, kind)
                error = f"{type(e).__name__}: {e}"
            async with factory() as session:
                await _finish(session, job, error)
        except asyncio.CancelledError:
            break
        except Exception:
            logger.exception("%s worker loop error", kind)
            await asyncio.sleep(5)


async def prune(session: AsyncSession, keep_days: int = 30) -> None:
    """Housekeeping: finished jobs older than keep_days (caller commits)."""
    from sqlalchemy import delete
    cutoff = utcnow() - timedelta(days=keep_days)
    await session.execute(delete(IngestJob).where(
        IngestJob.status.in_(("done", "failed")), IngestJob.finished_at < cutoff))
