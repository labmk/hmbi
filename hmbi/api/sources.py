"""Source plugins per person (hmbi#54): what is active, and one config per
person per source, drawn and checked from the source's descriptor.

The form is the descriptor's `settings`, so a new source needs no route and
no screen of its own. Each input type is checked the way CalDAV's address and
password always were:

- `url`: https, no credentials in the address, a name that resolves to public
  addresses only (netguard), checked on save so a bad one is refused at the
  form and not at the first sync;
- `secret`: sealed at rest and never sent back (`<key>_set` instead); null
  keeps what is stored, so a form that never shows it can resave, and "" is
  refused where it is required (remove the config instead);
- `string` is trimmed to 255, `bool` is a bool.
"""

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

import hmbi.runtime as runtime
from hmbi import sources
from hmbi.auth import get_current_user
from hmbi.database import db_dependency
from hmbi.models import Proposal, SourceConfig, User
from hmbi.netguard import BlockedURL, check_public_https
from hmbi.seal import seal

router = APIRouter(prefix="/api/sources", tags=["sources"])


def _source(sid: str) -> sources.Source:
    src = sources.get(sid)
    if src is None:
        raise HTTPException(404, "no such source")
    return src


def view(src: sources.Source, sc: SourceConfig | None) -> dict:
    if sc is not None and (sc.settings or {}).get(sources.REMOVED):
        sc = None
    out = {"source": src.public(), "configured": sc is not None,
           "sync_enabled": bool(sc and sc.sync_enabled), "values": {},
           "concerns": (sc.concerns or []) if sc else []}
    st = (sc.settings or {}) if sc else {}
    out["unavailable_modules"] = st.get("_unavailable_modules", [])
    out["module_errors"] = st.get("_module_errors", [])
    for f in src.settings:
        k = f["key"]
        if f["type"] == "secret":
            out["values"][f"{k}_set"] = bool(st.get(k))
        else:
            out["values"][k] = st.get(k, f.get("default"))
    if sc is not None:
        out.update(last_sync=sc.last_sync.isoformat() if sc.last_sync else None,
                   last_sync_status=sc.last_sync_status, last_sync_error=sc.last_sync_error)
    return out


def ai_view(out, sc, provider):
    enabled = bool(sc and sc.ai_enabled)
    out.update(ai_enabled=enabled, ai_provider=provider,
               ai_status=("off" if not enabled else "paused" if not sc.sync_enabled
                          else "blocked" if provider["state"] == "blocked"
                          else sc.ai_status or "ready"), ai_error=sc.ai_error if sc else None,
               ai_processed_at=sc.ai_processed_at.isoformat() if sc and sc.ai_processed_at else None)
    return out


async def _values(src: sources.Source, body: dict, stored: dict) -> dict:
    known = {f["key"] for f in src.settings} | {"sync_enabled", "ai_enabled", "concerns"}
    extra = set(body) - known
    if extra:
        raise HTTPException(422, "unknown settings: " + ", ".join(sorted(extra)))
    st = dict(stored)
    for f in src.settings:
        k, t = f["key"], f["type"]
        v = body.get(k)
        if t == "secret":
            if v == "" and f.get("required"):
                raise HTTPException(422, f"{k} is empty")
            if v is not None and not isinstance(v, str):
                raise HTTPException(422, f"{k}: text")
            if v:
                st[k] = seal(v)
        elif k in body:
            if t == "bool":
                if not isinstance(v, bool):
                    raise HTTPException(422, f"{k}: true or false")
                st[k] = v
            else:
                if v is not None and not isinstance(v, str):
                    raise HTTPException(422, f"{k}: text")
                v = (v or "").strip()[:255 if t == "string" else 2048]
                if t == "url" and v:
                    if v.lower().startswith("webcal://"):
                        v = "https://" + v[len("webcal://"):]
                    try:
                        await check_public_https(v)
                    except BlockedURL as e:
                        raise HTTPException(422, f"{k}: {e}")
                st[k] = v or None
        if "default" in f and not st.get(k):
            st[k] = f["default"]
        if f.get("required") and not st.get(k):
            raise HTTPException(422, f"{k} is required")
    return st


@router.get("/household")
async def household(user: User = Depends(get_current_user)):
    """Whom a person's connection may concern (contract 2.1): every household person HMC holds,
    children who never sign in included, and the asker's own handle, ticked by default."""
    return {"me": user.hmc_sub or user.username, "household": [
        {"handle": h["handle"], "display": h.get("display") or h["handle"],
         "sign_in": h.get("sign_in", True)} for h in runtime.household() if h.get("handle")]}


@router.get("")
async def list_sources(session: AsyncSession = Depends(db_dependency),
                       user: User = Depends(get_current_user)):
    """Every active source with this person's config of it."""
    from hmbi.source_ai import provider_view
    provider = await provider_view(session, user)
    out = []
    for src in sources.registry().values():
        sc = await sources.config_of(session, src, user.id)
        item = ai_view(view(src, sc), sc, provider)
        item["review_count"] = 0
        if sc and (src.messages or src.lands == "review"):
            from sqlalchemy import func, select
            from hmbi.source_review import count_messages
            pending = await session.scalar(select(func.count()).select_from(Proposal).where(
                Proposal.owner_id == user.id, Proposal.status == "pending",
                Proposal.source_type == src.source_type, Proposal.source_ref == sources.ref(src, sc)))
            letters = await count_messages(session, user.id, sc.id) if src.messages else 0
            item["review_count"] = letters + (pending or 0)
        out.append(item)
    return {"sources": out}


@router.put("/{sid}/config")
async def put_config(sid: str, body: dict[str, Any] = Body(...),
                     session: AsyncSession = Depends(db_dependency),
                     user: User = Depends(get_current_user)):
    src = _source(sid)
    sc = await sources.config_of(session, src, user.id)
    enabled = body.get("sync_enabled", True)
    if not isinstance(enabled, bool):
        raise HTTPException(422, "sync_enabled: true or false")
    ai_enabled = body.get("ai_enabled", bool(sc and sc.ai_enabled))
    if not isinstance(ai_enabled, bool):
        raise HTTPException(422, "ai_enabled: true or false")
    if ai_enabled and not src.messages:
        raise HTTPException(422, "source does not provide messages")
    st = await _values(src, body, (sc.settings or {}) if sc else {})
    st.pop(sources.REMOVED, None)
    if sc is None:
        sc = SourceConfig(owner_id=user.id, source_type=src.source_type,
                          config_key=src.config_key, display_name=src.name["en"][:100])
        session.add(sc)
    chosen = body.get("concerns")
    if chosen is not None and (not isinstance(chosen, list) or not all(isinstance(c, str) for c in chosen)):
        raise HTTPException(422, "concerns: a list of handles")
    sc.settings = st
    sc.sync_enabled = enabled
    sc.ai_enabled = ai_enabled
    sc.concerns = runtime.concerns(user.hmc_sub or user.username,
                                   chosen if chosen is not None else sc.concerns)
    if not ai_enabled:
        sc.ai_status, sc.ai_error = "off", None
    elif sc.ai_status in (None, "off"):
        sc.ai_status, sc.ai_error = "ready", None
    await session.flush()
    await sources.tag(session, src, sc)
    await session.commit()
    from hmbi.source_ai import provider_view
    return ai_view(view(src, sc), sc, await provider_view(session, user))


@router.delete("/{sid}/config")
async def delete_config(sid: str, session: AsyncSession = Depends(db_dependency),
                        user: User = Depends(get_current_user)):
    """Remove the config and the events it brought in; ones a person edited stay."""
    src = _source(sid)
    sc = await sources.config_of(session, src, user.id)
    if sc is None:
        raise HTTPException(404, "not configured")
    await sources.remove(session, src, sc)
    await session.commit()
    return {"ok": True}


@router.post("/{sid}/sync")
async def sync_now(sid: str, session: AsyncSession = Depends(db_dependency),
                   user: User = Depends(get_current_user)):
    src = _source(sid)
    sc = await sources.config_of(session, src, user.id)
    if sc is None:
        raise HTTPException(404, "not configured")
    return await sources.sync(session, sc)
