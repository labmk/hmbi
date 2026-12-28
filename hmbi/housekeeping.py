"""Hourly pruning of the tables that grow by themselves.

Finished jobs and old reminder sends pile up. None
of that is history anyone reads, and a table that only grows is one that is
eventually the reason the backup is slow (hmkit blocks/maintenance.md).
"""

import asyncio
import logging
from typing import Optional

logger = logging.getLogger(__name__)

_task: Optional[asyncio.Task] = None


async def run_once() -> None:
    from hmbi import documents, jobs, reminder, stage
    from hmbi.database import db_session_factory

    async with db_session_factory() as session:
        await jobs.prune(session)
        await reminder.prune(session)
        await documents.prune(session)
        await stage.sweep(session)
        await session.commit()


async def _loop(interval: int) -> None:
    while True:
        try:
            await run_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("housekeeping failed")
        await asyncio.sleep(interval)


async def start(interval: int = 3600) -> None:
    global _task
    if _task is None:
        _task = asyncio.create_task(_loop(interval))


async def stop() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
        _task = None
