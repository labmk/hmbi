"""CalDAV account per person: configure, sync now, remove."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

import hmbi.runtime as runtime
from hmbi import caldav
from hmbi.auth import get_current_user
from hmbi.database import db_dependency
from hmbi.models import SourceConfig, SourceType, User
from hmbi.netguard import BlockedURL, check_public_https
from hmbi.seal import seal

router = APIRouter(prefix="/api/caldav", tags=["caldav"])


class CalDAVConfigRequest(BaseModel):
    url: Optional[str] = None
    username: Optional[str] = None
    # None leaves the stored password as it is; "" is refused (remove the
    # account instead), so a form that never shows the password can resave.
    password: Optional[str] = None
    calendar_name: Optional[str] = None
    sync_enabled: bool = True
    # Contract 2.1: the household handles this calendar is about; None keeps what is stored
    # (the owner for a new account).
    concerns: Optional[list[str]] = None


def _view(sc: SourceConfig | None) -> dict:
    if sc is None:
        return {"configured": False, "url": caldav.DEFAULT_URL, "sync_enabled": False}
    st = sc.settings or {}
    return {
        "configured": True,
        "url": st.get("url") or caldav.DEFAULT_URL,
        "username": st.get("username"),
        "password_set": bool(st.get("password")),  # sealed at rest, never sent back
        "calendar_name": st.get("calendar_name"),
        "sync_enabled": sc.sync_enabled,
        "concerns": sc.concerns or [],
        "last_sync": sc.last_sync.isoformat() if sc.last_sync else None,
        "last_sync_status": sc.last_sync_status,
        "last_sync_error": sc.last_sync_error,
    }


@router.get("/config")
async def get_config(
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    return _view(await caldav.get_config(session, user.id))


@router.put("/config")
async def put_config(
    req: CalDAVConfigRequest,
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    url = (req.url or caldav.DEFAULT_URL).strip()
    try:
        await check_public_https(url)
    except BlockedURL as e:
        raise HTTPException(422, str(e))
    sc = await caldav.get_config(session, user.id)
    st = dict(sc.settings or {}) if sc else {}
    if req.username is not None:
        st["username"] = req.username.strip()[:255]
    if req.password == "":
        raise HTTPException(422, "password is empty")
    if req.password is not None:
        st["password"] = seal(req.password)
    if not st.get("username") or not st.get("password"):
        raise HTTPException(422, "username and password are required")
    st["url"] = url
    st["calendar_name"] = (req.calendar_name or "").strip()[:200] or None
    if sc is None:
        sc = SourceConfig(owner_id=user.id, source_type=SourceType.CALDAV,
                          config_key=caldav.CONFIG_KEY, display_name="CalDAV")
        session.add(sc)
    sc.settings = st
    sc.sync_enabled = req.sync_enabled
    sc.concerns = runtime.concerns(user.hmc_sub or user.username,
                                   req.concerns if req.concerns is not None else sc.concerns)
    await session.flush()
    from hmbi import sources
    await sources.tag(session, sources.get("caldav"), sc)
    await session.commit()
    return _view(sc)


@router.delete("/config")
async def delete_config(
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    """Remove the account and the events it brought in. Events a person
    edited stay: they are that person's now."""
    sc = await caldav.get_config(session, user.id)
    if sc is None:
        raise HTTPException(404, "no CalDAV account")
    from hmbi import sources
    await sources.remove(session, sources.get("caldav"), sc)
    await session.commit()
    return {"ok": True}


@router.post("/sync")
async def sync_now(
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    sc = await caldav.get_config(session, user.id)
    if sc is None:
        raise HTTPException(404, "no CalDAV account")
    return await caldav.sync(session, sc)
