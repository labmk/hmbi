"""Identity: HMC's `hm-access/1` token, the level in its `apps` claim, one `users` row per person.

hmbi#109 (contract 2.0, hmkit contract/spec.md §3 and §4 App state): who may open hmbi, and at
which level, is HMC's. The token comes as `Authorization: Bearer` or the `hm_access` cookie, the
header first, is verified locally (hmbi/sso.py) and its `apps` claim names the level, `user` or
`admin` (`hmstate.level`), read on every request. A valid token without an hmbi entry is a 403,
no token a 401. hmbi keeps no credential: until 2.0.0 it also held passphrases, server-side
sessions, a sign-in throttle and a governed mode, none of which has a use when HMC signs people in.

What stays is a `users` row per person, because every event, task, reminder and source is keyed by
`users.id`: found by `hmc_sub`, else an unlinked row whose username is the handle is linked once
(governed mode named accounts by handle), else created. `role` is rewritten from the level
whenever the two differ, so the copy never decides anything.

HMC's own token (`sub: "hmc"`) is nobody here: it is the governor's, accepted only on the routes
that name it (the backup, the events feed and the menu, `governor`).
"""

import hmac
import os
import re
import time

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi import hmstate, mount, runtime, sso
from hmbi.database import db_dependency
from hmbi.models import User

# HMC's token is the only way in (hmbi#109): both are required, or the app does not start.
HMC_JWKS, HMC_AUD = sso.load_config()

ADMIN = "admin"
USER = "user"
NO_ACCESS = f"HMC has not given you access to {mount.DISPLAY}"

_USERNAME_STRIP = re.compile(r"[^a-z0-9._-]")


async def by_hmc_sub(session: AsyncSession, sub: str) -> User | None:
    return (await session.execute(select(User).where(User.hmc_sub == sub))).scalar_one_or_none()


async def _free_username(session: AsyncSession, base: str) -> str:
    """A username no row has, case-insensitively (the unique index is NOCASE), made from `base`."""
    base = _USERNAME_STRIP.sub("", (base or "").lower()).lstrip("._-")[:32] or "person"
    name, n = base, 1
    while (await session.execute(select(User.id).where(func.lower(User.username) == name.lower()))).first():
        n += 1
        suffix = str(n)
        name = base[:32 - len(suffix)] + suffix
    return name


async def for_person(session: AsyncSession, sub: str, level: str,
                     display: str | None = None, email: str | None = None) -> User:
    """The row behind HMC person `sub` at `level`: found by `hmc_sub`, else an unlinked row whose
    username is the handle is linked once, else a new row. Role (and, when given, display name and
    email) follow HMC. An email another row already holds is left alone: the column is unique."""
    row = await by_hmc_sub(session, sub)
    if row is None:
        row = (await session.execute(select(User).where(
            User.hmc_sub.is_(None), func.lower(User.username) == sub.lower()))).scalar_one_or_none()
        if row is not None:
            row.hmc_sub = sub
    if row is None:
        row = User(username=await _free_username(session, sub), hmc_sub=sub,
                   display_name=(display or sub)[:100], role=USER, language="en")
        session.add(row)
    row.role = ADMIN if level == ADMIN else USER
    if display:
        row.display_name = display[:100]
    email = (email or "").strip().lower() or None
    if email and email != row.email:
        taken = (await session.execute(select(User.id).where(User.email == email, User.id != row.id))).first()
        if not taken:
            row.email = email
    if row in session.new or session.is_modified(row):
        await session.commit()
        await session.refresh(row)
    return row


async def sync_people(session: AsyncSession, people: list[dict]) -> None:
    """A row for every person HMC lists for hmbi (app/state `people`), so the people list and the
    folder owner reach someone who has not opened hmbi yet."""
    for p in people or []:
        handle = str(p.get("handle") or "").strip()
        if handle and p.get("level") in (ADMIN, USER):
            await for_person(session, handle, p["level"], p.get("display") or "", p.get("email") or "")


def hmc_claims(request: Request) -> dict | None:
    """The claims of a currently valid `hm-access` token on this request, or `None`.
    Header over cookie (hmkit contract/spec.md §3)."""
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header[:7].lower() == "bearer " else request.cookies.get("hm_access")
    if not token:
        return None
    verdict, claims = sso.verify(token, HMC_JWKS, HMC_AUD, int(time.time()))
    return claims if verdict == "valid" else None


async def get_current_user(
    request: Request,
    session: AsyncSession = Depends(db_dependency),
) -> User:
    """FastAPI dependency: the person on this request, from HMC's token only.

    No valid token is a 401 ("sign in again": the SPA sends the browser to HMC's login), a valid one
    without an hmbi entry in `apps` is a 403, and so is HMC's own token, which is nobody's."""
    claims = hmc_claims(request)
    if claims is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in")
    if claims.get("sub") == sso.GOVERNOR_SUB:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "the governor's route")
    level = hmstate.level(claims, mount.NAME)
    if level is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, NO_ACCESS)
    return await for_person(session, claims["sub"], level)


# ---- display keys (hmbi#101; the pod's secrets since 2.04.0) -----------------

DISPLAY_KEY_ENV = "HMBI_DISPLAY_KEY_"


def env_handle(handle: str) -> str:
    """A handle as it is spelled in an environment variable name: upper case, every character
    outside A-Z0-9 an underscore. HMC's handles may carry `-` or `.`, which a variable name
    cannot."""
    return re.sub(r"[^A-Z0-9]", "_", str(handle or "").upper())


def display_env_name(handle: str) -> str:
    """The pod secret that holds a person's display key."""
    return DISPLAY_KEY_ENV + env_handle(handle)


def _display_key_owner(key: str) -> str | None:
    """The normalised handle a display key belongs to, or None. The key is compared with every
    value in the environment, never stopping at the first match, so the time taken says nothing
    about which one it was (hmac.compare_digest, as for any credential)."""
    raw = key.encode()
    owner = None
    for name, value in os.environ.items():
        if not name.startswith(DISPLAY_KEY_ENV) or not value:
            continue
        if hmac.compare_digest(raw, value.encode()):
            owner = name[len(DISPLAY_KEY_ENV):]
    return owner


async def display_user(request: Request, session: AsyncSession, key: str) -> User:
    """The owner of a display key, or 401.

    The keys are HMC pod secrets read from the environment at call time (`HMBI_DISPLAY_KEY_<HANDLE>`,
    optionally `__<LABEL>` so one person can have several displays): an admin sets them in HMC, so
    the app keeps no table of them and no page that mints them (HMC
    managed-only-plan phase 4b: the app's own Settings holds only what a person sets for themselves).

    LAN only: the key sits in a URL, and a URL is logged by every proxy it
    crosses, so it is never accepted through the tunnel. Read-only and for the
    picture and the closings calendar (api/export.py) alone. One 401 for an unknown
    key, one whose handle matches nobody and one whose owner HMC has removed; a WAN caller is
    a 403 of its own."""
    from hmbi.metrics import is_lan
    refused = HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in")
    if not is_lan(request):
        # Said apart from a bad key (hmbi#101 follow-up): a Settings page that showed the
        # address opened through the tunnel answered "Not signed in", which read as a broken
        # key. The check runs before the lookup, so the answer says nothing about the key.
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Display keys work only from the home network")
    if not key or len(key) > 128:
        raise refused
    suffix = _display_key_owner(key)
    if suffix is None:
        raise refused
    # A handle may itself hold `__` (`a-b` is `A_B`, `a--b` is `A__B`), so the suffix is matched
    # against each person's handle rather than split at the first `__`: the handle, then
    # optionally `__` and a label. Two people whose handles normalise alike are ambiguous: refused.
    rows = (await session.execute(select(User).where(User.hmc_sub.is_not(None)))).scalars().all()
    owners = [u for u in rows
              if suffix == env_handle(u.hmc_sub) or suffix.startswith(env_handle(u.hmc_sub) + "__")]
    if owners:
        longest = max(len(env_handle(u.hmc_sub)) for u in owners)
        owners = [u for u in owners if len(env_handle(u.hmc_sub)) == longest]
    if len(owners) != 1:
        raise refused
    user = owners[0]
    # HMC decides who is a person here, so a key outlives its owner only until HMC drops them from
    # the people it lists for hmbi (their level removed, or the person deleted): the wall must not
    # keep drawing a removed person's calendar. Not before the first copy: an empty list then is
    # "not heard yet", and a restart must not blank the wall while HMC is slow to answer.
    if runtime.copied() and user.hmc_sub not in {
            p.get("handle") for p in runtime.people() if p.get("level") in (ADMIN, USER)}:
        raise refused
    return user


def governor(request: Request) -> None:
    """The governor's token only: Bearer, valid, `sub: "hmc"`. A person is 403; nothing, or
    anything invalid, is 401. Whether the person behind HMC may act is HMC's decision, already
    made (hmkit contract/spec.md §4 Menu, *The app's side*)."""
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header[:7].lower() == "bearer " else None
    if not token:
        if request.cookies:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "the governor's route")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign in required")
    verdict, claims = sso.verify(token, HMC_JWKS, HMC_AUD, int(time.time()))
    if verdict != "valid":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign in required")
    if claims.get("sub") != sso.GOVERNOR_SUB:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "the governor's route")


async def get_instance_owner_id(session: AsyncSession, fallback: int = 1) -> int:
    """Resolve the instance-level owner (the user for layer="instance" rows): the lowest-id admin
    among HMC's people, else the lowest id, so rows written before the first copy still land
    somewhere (and `fallback` on an empty table)."""
    admin = (await session.execute(
        select(User.id).where(User.role == ADMIN, User.hmc_sub.is_not(None)).order_by(User.id).limit(1)
    )).scalar_one_or_none()
    if admin is not None:
        return admin
    first = (await session.execute(select(User.id).order_by(User.id).limit(1))).scalar_one_or_none()
    return first if first is not None else fallback
