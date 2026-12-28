"""iCal import/export API routes."""

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Response
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi.auth import get_current_user
from hmbi.database import db_dependency
from hmbi.ical import MAX_ICS_BYTES, BadCalendar, export_user_calendar, import_calendar
from hmbi.models import SourceType, User
from hmbi.upload import read_capped

router = APIRouter(prefix="/api/ical", tags=["ical"])


@router.post("/import")
async def import_ical(
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(db_dependency),
):
    """Import an .ics straight into the calendar.

    The one channel that skips Review: the person picked the file here, in
    Settings, for exactly this. Items are matched by UID, so importing the
    same file again updates instead of doubling, and a row a person edited is
    left alone. Capped at 5 MB, read in chunks.
    """
    content = await read_capped(file, MAX_ICS_BYTES)
    try:
        r = await import_calendar(session, content, user.id, SourceType.ICAL, file.filename)
    except BadCalendar as e:
        raise HTTPException(422, str(e))
    await session.commit()
    return {"created": r.created, "updated": r.updated, "kept": r.kept, "skipped": r.skipped}


@router.get("/export")
async def export_ical(
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    """The person's events and open tasks as one .ics file."""
    return Response(
        await export_user_calendar(session, user.id),
        media_type="text/calendar",
        headers={"Content-Disposition": 'attachment; filename="hmbi-calendar.ics"'},
    )
