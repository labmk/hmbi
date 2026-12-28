"""Documents and the routing feed (contract 1.8, hmkit contract/spec.md §11).

Every file that reaches HMbi, whatever the channel, is recorded here before it
is read: the web upload (`via: ui`), the Telegram bot (`bot`), the watched
folder (`ui`: a person put it there, and §11 has no channel for a folder) and
HMC's `ingest` route (`ingest`). The record is metadata and a sha256 in the
database, and the original bytes in `settings.documents_dir/<owner>/<sha256>`,
so a client can preview what it was given (the detail's `original`). Undo
removes both. Adding or removing one writes a line to the feed HMC pulls,
which is how a bot upload shows up as a receipt in HMC without HMbi knowing
where HMC is. A row from before originals were kept has no file, and its
detail declares none.
"""

import hashlib
import os
import time
from datetime import timedelta
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi import mount
from hmbi.config import settings
from hmbi.models import Document, FeedEvent, Proposal, SourceType
from hmbi.timeutil import as_utc

KIND = "document"
# §11 keeps events at least 7 days; a month is cheap and covers a long outage.
FEED_DAYS = 30

VIA = {SourceType.UI: "ui", SourceType.TELEGRAM: "bot", SourceType.LOCAL_FOLDER: "ui"}


def app() -> str:
    """The install's name (contract 2.23 §2 rule 8, `mount.NAME`), read when it is used."""
    return mount.NAME


def hm_uri(kind: str, id_) -> str:
    return f"hm://{app()}/{kind}/{id_}"


def uri(doc: Document) -> str:
    return hm_uri(KIND, doc.id)


def person(user) -> str:
    return user.hmc_sub or user.username


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def original(doc: Document) -> Path:
    """Where the document's bytes are; the sha256 is hex, so the name is safe."""
    return Path(settings.documents_dir) / str(doc.owner_id) / doc.sha256


def _keep(doc: Document, content: bytes) -> None:
    path = original(doc)
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(content)
    os.replace(tmp, path)


def _drop(doc: Document) -> None:
    original(doc).unlink(missing_ok=True)


async def find(session: AsyncSession, owner_id: int, digest: str) -> Document | None:
    return (await session.execute(select(Document).where(
        Document.owner_id == owner_id, Document.sha256 == digest))).scalar_one_or_none()


def _feed(session: AsyncSession, kind: str, doc: Document, who: str, via: str) -> None:
    session.add(FeedEvent(at=int(time.time()), type=kind, sha256=doc.sha256, uri=uri(doc),
                          label=doc.filename[:255], person=who, via=via))


async def record(session: AsyncSession, user, filename: str, content: bytes, content_type: str,
                 via: str, source_ref: str | None = None,
                 hint: str | None = None) -> tuple[Document, bool]:
    """The document for these bytes and this person, and whether it is new.
    A repeat (a retried bot job, the same file uploaded twice) is the existing
    row and no second feed line. Caller commits."""
    digest = sha256(content)
    doc = await find(session, user.id, digest)
    if doc is not None:
        _keep(doc, content)  # a repeat of an older row brings its original back
        return doc, False
    doc = Document(owner_id=user.id, sha256=digest, filename=(filename or "document")[:255],
                   content_type=(content_type or None) and content_type[:100], size=len(content),
                   via=via, hint=hint, source_ref=(source_ref or "")[:255] or None)
    session.add(doc)
    await session.flush()
    _keep(doc, content)
    _feed(session, "added", doc, person(user), via)
    return doc, True


async def remove(session: AsyncSession, user, doc: Document, via: str) -> None:
    """Undo: the document and what it queued that nobody has decided yet. An
    accepted proposal is a calendar entry a person chose to keep, so it stays.
    Caller commits."""
    since = as_utc(doc.created_at) - timedelta(seconds=1)
    if doc.source_ref:
        await session.execute(delete(Proposal).where(
            Proposal.owner_id == doc.owner_id, Proposal.status == "pending",
            Proposal.source_ref == doc.source_ref, Proposal.created_at >= since))
    _feed(session, "removed", doc, person(user), via)
    await session.delete(doc)
    _drop(doc)


async def prune(session: AsyncSession) -> None:
    await session.execute(delete(FeedEvent).where(
        FeedEvent.at < int(time.time()) - FEED_DAYS * 86400))
    await _sweep(session)


async def _sweep(session: AsyncSession) -> None:
    """Originals no row holds: a person removed with their rows (the cascade
    never sees the files), or a write whose transaction rolled back. An hour
    of grace covers a record not yet committed."""
    root = Path(settings.documents_dir)
    if not root.is_dir():
        return
    held = {(str(o), d) for o, d in (await session.execute(
        select(Document.owner_id, Document.sha256))).all()}
    young = time.time() - 3600
    for path in root.glob("*/*"):
        if (path.parent.name, path.name) not in held and path.stat().st_mtime < young:
            path.unlink(missing_ok=True)
