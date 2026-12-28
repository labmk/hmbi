"""Uploads from the web UI: size cap, type check, then hmbi.ingest."""

from pathlib import Path

from fastapi import HTTPException, UploadFile

from hmbi.database import get_session
from hmbi.ingest import ICS_EXT, IMAGE_EXT, TEXT_EXT, ingest_document
from hmbi.models import SourceType, User

MAX_FILE_SIZE = 20 * 1024 * 1024  # the Telegram cap, so both channels take the same files
ALLOWED_EXTENSIONS = {".pdf", *ICS_EXT, *IMAGE_EXT, *TEXT_EXT}
ALLOWED_TYPES = {"application/pdf", "text/plain", "text/markdown", "text/calendar",
                 "text/x-icalendar", "text/i-calendar"}


async def read_capped(file: UploadFile, limit: int = MAX_FILE_SIZE) -> bytes:
    """Read an upload in chunks and stop at `limit`: 413 before the whole
    thing is in memory, where `await file.read()` loaded it first and
    measured it after."""
    buf = bytearray()
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            return bytes(buf)
        buf += chunk
        if len(buf) > limit:
            raise HTTPException(413, f"File too large (max {limit // 1024 // 1024} MB)")


def validate_upload(file: UploadFile, content: bytes) -> tuple[bool, str]:
    if len(content) > MAX_FILE_SIZE:
        return False, f"File too large (max {MAX_FILE_SIZE // 1024 // 1024} MB)"
    ctype = (file.content_type or "").lower()
    ext = Path(file.filename or "").suffix.lower()
    if ext in ALLOWED_EXTENSIONS or ctype in ALLOWED_TYPES or ctype.startswith("image/"):
        return True, "OK"
    return False, f"File type not allowed: {file.content_type}"


async def process_upload(filename: str, content: bytes, content_type: str, user_id: int,
                         source_type: SourceType = SourceType.UI,
                         provider: str | None = None) -> list[dict]:
    """Queue what the file holds for review; returns the queued items.
    Raises LLMUnavailable, ProviderRefused or Unreadable."""
    async with get_session() as session:
        user = await session.get(User, user_id)
        if user is None:
            raise HTTPException(404, "User not found")
        return await ingest_document(session, user, filename, content, content_type,
                                     source_type, Path(filename).name, provider)
