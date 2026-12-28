"""Tests for upload handling and ingest helpers."""

import pytest
from unittest.mock import AsyncMock, patch

from hmbi.upload import validate_upload, process_upload
from hmbi.models import SourceType


class FakeUpload:
    def __init__(self, filename, content_type, size):
        self.filename = filename
        self.content_type = content_type
        self.size = size


class TestValidateUpload:
    """Tests for upload validation."""

    def test_pdf_allowed(self):
        ok, msg = validate_upload(FakeUpload("sched.pdf", "application/pdf", 100), b"x" * 100)
        assert ok is True

    def test_empty_allowed(self):
        ok, msg = validate_upload(FakeUpload("note.txt", "text/plain", 5), b"hello")
        assert ok is True

    def test_ics_allowed(self):
        ok, msg = validate_upload(FakeUpload("cal.ics", "text/calendar", 50), b"BEGIN")
        assert ok is True

    def test_image_allowed(self):
        ok, msg = validate_upload(FakeUpload("photo.jpg", "image/jpeg", 200), b"jpegdata")
        assert ok is True

    def test_oversize_rejected(self):
        ok, msg = validate_upload(FakeUpload("big.pdf", "application/pdf", 21 * 1024 * 1024), b"x" * (21 * 1024 * 1024))
        assert ok is False
        assert "large" in msg

    def test_unknown_type_rejected(self):
        ok, msg = validate_upload(FakeUpload("malware.exe", "application/x-msdownload", 100), b"exe")
        assert ok is False


class TestProcessUpload:
    """process_upload against the test database."""

    @pytest.mark.asyncio
    async def test_ics_import(self):
        """An uploaded .ics becomes proposals, never calendar rows (1.0.0)."""
        from hmbi.database import get_session
        from hmbi.models import Proposal, User
        from sqlalchemy import delete, select
        ics = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:x\r\nSUMMARY:T\r\nDTSTART:20261001T100000Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        async with get_session() as s:
            uid = (await s.execute(select(User.id).where(User.email == "test@example.com"))).scalar_one()
        result = await process_upload("cal.ics", ics, "text/calendar", uid, SourceType.UI)
        assert [r["title"] for r in result] == ["T"]
        async with get_session() as s:
            assert (await s.execute(select(Proposal).where(Proposal.source_ref == "cal.ics"))).scalar_one()
            await s.execute(delete(Proposal))
            await s.commit()

    @pytest.mark.asyncio
    async def test_unknown_user(self):
        """Raises HTTPException 404 for unknown user."""
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc:
            await process_upload("a.txt", b"hi", "text/plain", 999999, SourceType.UI)
        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_pdf_without_text_asks_no_model(self):
        """A PDF with no text layer is 'nothing found' without a model call."""
        with patch("hmbi.ingest.extract", new_callable=AsyncMock) as ex, \
             patch("hmbi.ingest.read_pdf", return_value=("", [])):
            from hmbi.database import get_session
            from hmbi.models import User
            from sqlalchemy import select
            async with get_session() as s:
                uid = (await s.execute(select(User.id).where(User.email == "test@example.com"))).scalar_one()
            result = await process_upload("sched.pdf", b"%PDF-1.4 fake", "application/pdf", uid, SourceType.UI)
        assert result == []
        ex.assert_not_called()
