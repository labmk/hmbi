"""`admin.backup`, contract 1.3 (hmkit contract/spec.md §8): a WAL-safe
snapshot on request, at `api/admin/hmc/backup`.

The snapshot is hmbi/snapshot.py's; this route speaks the contract's shape.

**Who may call it:** HMC's own token, `sub: "hmc"`, only (2.05.0). A person
admin's token was accepted too until the app's menu (contract 2.0, HMC#557):
an app that declares `menu` keeps no admin-only route outside it, and HMC's
Backup panel is the one door. Writes need `Content-Type: application/json` (415
otherwise), the CSRF guard of §7. Errors are §5 `{"error": ...}`.

There is no restore route (§8): HMC puts `<root>/data/hmbi` back before the
first start; by hand, docs/operations.md's restore is the way in.
"""
import asyncio

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

import hmbi.auth as core_auth
from hmbi import snapshot
from hmbi.config import settings

router = APIRouter(prefix="/api/admin/hmc", tags=["hmc"])


def _error(code: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=code)


def _refused(request: Request) -> JSONResponse | None:
    """None for HMC's own token, else the refusal as §5 `{error}` (hmbi/auth.py `governor`)."""
    try:
        core_auth.governor(request)
    except HTTPException as e:
        return _error(e.status_code, "sign in required" if e.status_code == 401 else "forbidden")
    return None


def _entry(s: dict) -> dict:
    return {"id": s["name"], "created": int(s["mtime"]), "bytes": s["size"], "trigger": s["trigger"]}


@router.get("/backup")
async def list_backup(request: Request):
    if refused := _refused(request):
        return refused
    return {"keep": max(1, settings.backup_keep),
            "snapshots": [_entry(s) for s in snapshot.list_snapshots()]}


@router.post("/backup")
async def take_backup(request: Request):
    """201 only once the file is complete on disk (fsynced and renamed):
    HMC starts the server backup on this answer."""
    if refused := _refused(request):
        return refused
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return _error(415, "expected application/json")
    try:
        s = await asyncio.to_thread(snapshot.take_snapshot, "hmc")
    except snapshot.Busy:
        return _error(409, "a snapshot is already running")
    except Exception as e:
        return _error(500, f"snapshot failed: {e}")
    return JSONResponse(_entry(s), status_code=201)


@router.get("/backup/{snapshot_id}")
async def download_backup(snapshot_id: str, request: Request):
    if refused := _refused(request):
        return refused
    p = snapshot.snapshot_path(snapshot_id)
    if p is None:
        return _error(404, "no such snapshot")
    return FileResponse(p, media_type="application/octet-stream", filename=p.name,
                        headers={"Cache-Control": "no-store"})
