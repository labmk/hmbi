"""Search across events and tasks.

Split out of api/telegram.py (hmbi#8 phase 4), which had grown to hold
every route in the app."""

from fastapi import APIRouter, Depends
from typing import Optional
from datetime import timezone
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi.database import db_dependency
from hmbi.auth import get_current_user
from hmbi.models import User

router = APIRouter(prefix="/api", tags=["search"])


# Search API
@router.get("/search")
async def search(
    q: str,
    type: Optional[str] = "all",
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    """Full-text search across events and tasks."""
    from sqlalchemy import select, or_
    from hmbi.models import Event, Task

    query_terms = q.strip().split()
    if not query_terms:
        return []

    results = []

    # Search events
    if type in ("all", "events"):
        event_query = select(Event).where(Event.owner_id == user.id, Event.cancelled == False)
        # Build ILIKE conditions for each term
        for term in query_terms:
            like_term = f"%{term}%"
            event_query = event_query.where(
                or_(
                    Event.title.ilike(like_term),
                    Event.description.ilike(like_term),
                    Event.location.ilike(like_term),
                )
            )

        events = (await session.execute(event_query.order_by(Event.dtstart.desc()))).scalars().all()

        for e in events:
            results.append({
                "id": e.id,
                "type": "event",
                "title": e.title,
                "description": e.description,
                "location": e.location,
                "dtstart": e.dtstart.isoformat() if e.dtstart else None,
                "dtend": e.dtend.isoformat() if e.dtend else None,
                "timezone": e.timezone,
                "rrule": e.rrule,
                "all_day": e.all_day,
                "source_type": e.source_type.value,
                "confidence": e.confidence,
                "human_edited": e.human_edited,
            })

    # Search tasks
    if type in ("all", "tasks"):
        task_query = select(Task).where(Task.owner_id == user.id, Task.completed == False)
        for term in query_terms:
            like_term = f"%{term}%"
            task_query = task_query.where(
                or_(
                    Task.title.ilike(like_term),
                    Task.description.ilike(like_term),
                )
            )

        tasks = (await session.execute(task_query.order_by(Task.due_date.desc()))).scalars().all()

        for t in tasks:
            results.append({
                "id": t.id,
                "type": "task",
                "title": t.title,
                "description": t.description,
                "due_date": t.due_date.isoformat() if t.due_date else None,
                "rrule": t.rrule,
                "completed": t.completed,
                "source_type": t.source_type.value,
                "confidence": t.confidence,
                "human_edited": t.human_edited,
            })

    return results
