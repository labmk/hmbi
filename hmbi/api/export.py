"""PNG export of a calendar view.

Split out of api/telegram.py (hmbi#8 phase 4), which had grown to hold
every route in the app."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi.auth import display_user, get_current_user
from hmbi.database import db_dependency
from hmbi.export import DAY_SPANS, PALETTES, VIEWS
from hmbi.models import User

router = APIRouter(prefix="/api", tags=["export"])


# Export API
class ExportRequest(BaseModel):
    view: str = "calendar"
    width: int = 1920
    height: int = 1080


async def export_user(
    request: Request,
    key: str | None = Query(None, max_length=128),
    session: AsyncSession = Depends(db_dependency),
) -> User:
    """A display key when one is given, else HMC's token.

    A key that fails is a 401, never a fall-through to the cookie: the
    caller chose this credential (hmbi#101)."""
    if key is not None:
        return await display_user(request, session, key)
    return await get_current_user(request, session)


def _checked(view, palette, days, inset, width, height):
    """What the picture and its info both validate, so a query that draws also
    answers: the view and palette resolved, `days` and `inset` refused with a 422."""
    from hmbi.export import clamp_size, parse_inset

    if view not in VIEWS:
        view = "calendar"
    if palette not in PALETTES:
        palette = "dark"
    if days is not None and days not in DAY_SPANS:
        raise HTTPException(422, "days is 1, 3, 5 or 7")
    try:
        border = parse_inset(inset, *clamp_size(width, height))
    except ValueError as e:
        raise HTTPException(422, str(e))
    return view, palette, border


@router.get("/export/png")
async def export_png(
    view: str = "calendar",
    width: int = Query(1920, ge=320, le=3840),
    height: int = Query(1080, ge=240, le=2160),
    tz: str | None = Query(None, max_length=64),  # the viewer's zone, from the browser
    palette: str = Query("dark", max_length=8),
    lang: str | None = Query(None, max_length=8),  # the display's language, else the owner's
    inset: str | None = Query(None, max_length=32),  # px border for a frame's mat: T | V,H | T,R,B,L
    days: int | None = Query(None),  # view=days: 1, 3, 5 or 7 days; 5 when missing
    user: User = Depends(export_user),
):
    """Export a wall dashboard view as PNG. `view=workweek` is Mon-Fri in
    columns, `days` a span of 1, 3, 5 or 7 days, `month` and `year` the whole
    month or year; a size taller than wide draws the portrait form.
    `palette=bwr` is pure black, white and red for an e-paper tag."""
    from hmbi.export import export_png

    view, palette, border = _checked(view, palette, days, inset, width, height)

    try:
        png_bytes = await export_png(view, width, height, user.id, tz, palette, lang, border, days)
        from fastapi.responses import Response
        return Response(content=png_bytes, media_type="image/png")
    except Exception:
        # The detail (resvg's stderr, paths) goes to the log, not the client.
        logging.getLogger(__name__).exception("PNG export failed")
        raise HTTPException(500, "Export failed")


@router.get("/export/png/info")
async def export_png_info(
    view: str = "calendar",
    width: int = Query(1920, ge=320, le=3840),
    height: int = Query(1080, ge=240, le=2160),
    tz: str | None = Query(None, max_length=64),
    palette: str = Query("dark", max_length=8),
    lang: str | None = Query(None, max_length=8),
    inset: str | None = Query(None, max_length=32),
    days: int | None = Query(None),
    user: User = Depends(export_user),
):
    """Whether `/export/png` with the same query would draw something new:
    a digest of what it would draw, no rendering. A display fetches this
    and refreshes only when the digest moved (hmaut#10); same query, same
    key, same refusals as the picture."""
    from hmbi.export import export_info

    view, palette, border = _checked(view, palette, days, inset, width, height)
    try:
        return await export_info(view, width, height, user.id, tz, palette, lang, border, days)
    except Exception:
        logging.getLogger(__name__).exception("Export info failed")
        raise HTTPException(500, "Export failed")


@router.get("/export/closings.ics")
async def export_closings_ics(
    user: User = Depends(export_user),
    session: AsyncSession = Depends(db_dependency),
):
    """The person's school closings as a calendar to subscribe to, with a display key."""
    from hmbi.ical import export_closings

    return Response(await export_closings(session, user.id), media_type="text/calendar",
                    headers={"Cache-Control": "no-store"})


@router.get("/export/png/base64")
async def export_png_base64(
    view: str = "calendar",
    width: int = Query(1920, ge=320, le=3840),
    height: int = Query(1080, ge=240, le=2160),
    tz: str | None = Query(None, max_length=64),  # the viewer's zone, from the browser
    user: User = Depends(get_current_user),
):
    """Export a wall dashboard view as base64 PNG."""
    from hmbi.export import export_png_base64

    if view not in VIEWS:
        view = "calendar"

    try:
        b64 = await export_png_base64(view, width, height, user.id, tz)
        return {"base64": b64, "format": "png"}
    except Exception:
        # The detail (resvg's stderr, paths) goes to the log, not the client.
        logging.getLogger(__name__).exception("PNG export failed")
        raise HTTPException(500, "Export failed")


# Upload endpoints moved to api/review.py: an upload now queues proposals.
