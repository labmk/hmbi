"""Staged files (contract §16 "Staged files", 1.33): a document added on a phone without a
connection reaches HMbi in two steps, each repeatable on its own (refs labmk/hmkit#645).

The phone puts the bytes under a UUID it chose (`put`); then New document names that UUID in
its `file` input (`take`, then `mark` in the action's own write). A repeat of the PUT with the
same bytes is the same stage; other bytes under that UUID are 409. A stage is the person's:
(user_id, id) is the key. The bytes wait under `folder()` until the action records the document
(hmbi/documents.py keeps its own copy); the row then stays with `attached` naming it, so a phone
asking after a lost reply learns where its file went. An unattached stage is kept `DAYS` from its
last PUT and swept before the next one.
"""
from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi.config import settings
from hmbi.models import Stage
from hmbi.timeutil import as_utc, utcnow

DAYS = 7
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def folder() -> Path:
    """Beside the documents, not inside: documents.prune sweeps every file there no row holds."""
    return Path(settings.documents_dir).parent / "stages"


def _path(row: Stage) -> Path:
    return folder() / str(row.user_id) / row.id


def _expires(row: Stage):
    return as_utc(row.put_at) + timedelta(days=DAYS)


def view(row: Stage) -> dict:
    return {"id": row.id, "sha256": row.sha256, "bytes": row.bytes, "mime": row.mime,
            "name": row.name, "expires": _expires(row).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "attached": row.attached}


def _expired(row: Stage) -> bool:
    return row.attached is None and _expires(row) <= utcnow()


async def _row(session: AsyncSession, user_id: int, uid: str) -> Stage | None:
    return await session.get(Stage, (user_id, uid))


async def _drop(session: AsyncSession, row: Stage) -> None:
    await session.delete(row)
    _path(row).unlink(missing_ok=True)


async def sweep(session: AsyncSession) -> int:
    """Forget every expired unattached stage and its bytes. Caller commits."""
    gone = [r for r in (await session.execute(select(Stage).where(Stage.attached.is_(None)))).scalars()
            if _expired(r)]
    for r in gone:
        await _drop(session, r)
    return len(gone)


async def put(session: AsyncSession, user_id: int, uid: str, data: bytes, sha: str | None,
              mime: str, name: str) -> tuple[int, dict]:
    """PUT <stage>/<uuid>: 201 stored, 200 the same bytes again, 409 other bytes. Commits."""
    uid = uid.lower()
    if not UUID.match(uid):
        return 400, {"error": "not a UUID"}
    if sha is None or not HEX64.match(sha) or sha != hashlib.sha256(data).hexdigest():
        return 400, {"error": "sha256: required, lowercase hex of the bytes"}
    await sweep(session)
    have = await _row(session, user_id, uid)
    if have is not None:
        if have.sha256 != sha:
            return 409, {"error": "that UUID holds other bytes", "stage": view(have)}
        if have.attached is None:
            have.put_at = utcnow()   # kept from the last PUT (§16 Retention)
        await session.commit()
        return 200, view(have)
    row = Stage(user_id=user_id, id=uid, sha256=sha, bytes=len(data), mime=mime[:100],
                name=(name or "document")[:255], put_at=utcnow())
    path = _path(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{uid}.tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    session.add(row)
    await session.commit()
    return 201, view(row)


async def get(session: AsyncSession, user_id: int, uid: str) -> tuple[int, dict]:
    row = await _row(session, user_id, uid.lower())
    if row is None:
        return 404, {"error": "no such stage"}
    if _expired(row):
        return 410, {"error": "the stage expired"}
    return 200, view(row)


async def delete(session: AsyncSession, user_id: int, uid: str) -> tuple[int, dict | None]:
    """204 removed or already gone; 409 attached (only an action on the item removes it)."""
    row = await _row(session, user_id, uid.lower())
    if row is None:
        return 204, None
    if row.attached is not None:
        return 409, {"error": "already attached", "stage": view(row)}
    await _drop(session, row)
    await session.commit()
    return 204, None


def _accepts(mime: str, accepts: list[str]) -> bool:
    return any(a == mime or (a.endswith("/*") and mime.startswith(a[:-1])) for a in accepts)


async def take(session: AsyncSession, user_id: int, uid, accepts: list[str],
               max_bytes: int) -> tuple[int, dict | None, Stage | None, bytes]:
    """Check the stage a `file` input names (§13) before anything is written: (200, None, row,
    bytes), or the refusal. A refusal leaves the stage as it was, so the draft stays the
    client's."""
    row = await _row(session, user_id, uid.lower()) if isinstance(uid, str) and UUID.match(uid.lower()) else None
    if row is None:
        return 400, {"error": "unknown stage", "stage": uid}, None, b""
    if not _accepts(row.mime, accepts):
        return 400, {"error": f"{row.mime} is not accepted here", "stage": row.id}, None, b""
    if row.bytes > max_bytes:
        return 400, {"error": "over max_bytes", "stage": row.id}, None, b""
    if _expired(row):
        return 410, {"error": "the stage expired", "stage": row.id}, None, b""
    if row.attached is not None:
        return 409, {"error": "already attached by another operation", "stage": row.id}, None, b""
    try:
        data = _path(row).read_bytes()
    except OSError:
        return 410, {"error": "the stage's bytes are gone", "stage": row.id}, None, b""
    return 200, None, row, data


def release(row: Stage) -> None:
    """After the action's commit: the document store holds its own copy now."""
    _path(row).unlink(missing_ok=True)
