"""Who is signed in: the one route a page asks.

Sign-in, sign-out and every credential are HMC's (hmbi#109, contract 2.0); hmbi only reads
the person from HMC's token (hmbi/auth.py)."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

import hmbi.runtime as runtime
from hmbi import mount
from hmbi.auth import NO_ACCESS, display_env_name, get_current_user
from hmbi.database import db_dependency
from hmbi.models import User

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _public_user(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "display_name": user.display_name,
        "role": user.role,
        "language": user.language,
    }


REGRANT = "hm_regrant"


def _refused(request: Request) -> JSONResponse:
    """A valid token without hmbi: sign in once more, then 403 (hmkit governance.md, hmkit#540).

    The `apps` claim is as old as `hm_access` (15 min), so a grant made in HMC after it was minted
    is not in it. The page cannot drop an HttpOnly cookie or tell a stale grant from a real
    refusal, so this answer does both: it deletes `hm_access`, sets the one-shot `hm_regrant`
    marker and says `regrant`, and the router sends the browser through `/_hmc/login`, which
    mints a token with the current grants. Refused again with the marker present is the real
    403, which clears the marker, so it never loops. A bearer call keeps the plain 403."""
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    bearer = request.headers.get("authorization", "")[:7].lower() == "bearer "
    if not bearer and REGRANT not in request.cookies:
        resp = JSONResponse({"detail": NO_ACCESS, "regrant": True}, status_code=403)
        resp.set_cookie(REGRANT, "1", max_age=60, path=mount.url("/"), httponly=True, secure=secure,
                        samesite="lax")
        resp.delete_cookie("hm_access", path="/", secure=secure, httponly=True, samesite="lax")
        return resp
    resp = JSONResponse({"detail": NO_ACCESS}, status_code=403)
    resp.delete_cookie(REGRANT, path=mount.url("/"), secure=secure, httponly=True, samesite="lax")
    return resp


@router.get("/me")
async def me(request: Request, session: AsyncSession = Depends(db_dependency)):
    """The person's public profile, and HMC's theme: the page applies it once signed in (the
    only pages a signed-out visitor sees are HMC's login and the wall, which pins its own)."""
    try:
        user = await get_current_user(request, session)
    except HTTPException as e:
        if e.status_code == 403 and e.detail == NO_ACCESS:
            return _refused(request)
        raise
    # `display_key_env`: the pod secret that would hold this person's display key (hmbi/auth.py
    # `display_user`), computed here so the Settings page does not repeat the normalisation. Only
    # the name, never a key: the keys are HMC's and the app lists none.
    return {**_public_user(user), "theme": runtime.theme(),
            "display_key_env": display_env_name(user.hmc_sub or user.username)}
