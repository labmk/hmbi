"""Tests for Telegram and ingest modules."""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone

from hmbi.telegram import TelegramBot, TelegramMessage, parse_intent, parse_message
from hmbi.ingest import text_from_html


class TestTelegramParsing:
    """Tests for Telegram message parsing."""

    def test_parse_text_message(self):
        """Parse a simple text message."""
        raw = {
            "message_id": 123,
            "chat": {"id": 123456789, "type": "private"},
            "from": {"id": 987654321, "username": "testuser", "first_name": "Test"},
            "text": "Remind me about Sport tomorrow evening",
            "date": 1700000000,
            "entities": [],
        }
        msg = parse_message(raw)

        assert msg.message_id == 123
        assert msg.chat_id == 123456789
        assert msg.user_id == 987654321
        assert msg.username == "testuser"
        assert msg.text == "Remind me about Sport tomorrow evening"
        assert msg.document is None
        assert msg.photo is None

    def test_parse_message_with_url(self):
        """Parse message with URL entity."""
        raw = {
            "message_id": 124,
            "chat": {"id": 123456789, "type": "private"},
            "from": {"id": 987654321, "username": "testuser"},
            "text": "Check this event https://example.com/event",
            "date": 1700000000,
            "entities": [
                {"type": "url", "offset": 17, "length": 22}
            ],
        }
        msg = parse_message(raw)

        assert msg.text == "Check this event https://example.com/event"

    def test_parse_document_message(self):
        """Parse message with document."""
        raw = {
            "message_id": 125,
            "chat": {"id": 123456789, "type": "private"},
            "from": {"id": 987654321},
            "text": None,
            "date": 1700000000,
            "entities": [],
            "document": {
                "file_id": "doc123",
                "file_name": "schedule.pdf",
                "mime_type": "application/pdf",
                "file_size": 1024,
            },
        }
        msg = parse_message(raw)

        assert msg.document is not None
        assert msg.document["file_name"] == "schedule.pdf"

    def test_parse_photo_message(self):
        """Parse message with photo."""
        raw = {
            "message_id": 126,
            "chat": {"id": 123456789, "type": "private"},
            "from": {"id": 987654321},
            "caption": "My schedule",
            "date": 1700000000,
            "entities": [],
            "photo": [
                {"file_id": "photo1", "width": 100, "height": 100, "file_size": 1000},
                {"file_id": "photo2", "width": 800, "height": 600, "file_size": 50000},
            ],
        }
        msg = parse_message(raw)

        assert msg.photo is not None
        assert len(msg.photo) == 2
        assert msg.caption == "My schedule"


class TestIntentParsing:
    """Tests for intent inference (no verb menus - per blocks/telegram.md)."""

    def test_command_intent(self):
        """Command messages detected."""
        msg = TelegramMessage(
            message_id=1, chat_id=1, user_id=1, username="test",
            first_name=None, last_name=None,
            text="/hmbi help", date=datetime.now(timezone.utc),
            entities=[], document=None, photo=None, caption=None
        )
        intent = parse_intent(msg)
        assert intent["type"] == "command"
        assert intent["command"] == "/hmbi"

    def test_link_intent(self):
        """Messages with URLs detected as link."""
        msg = TelegramMessage(
            message_id=1, chat_id=1, user_id=1, username="test",
            first_name=None, last_name=None,
            text="Check https://example.com/event", date=datetime.now(timezone.utc),
            entities=[], document=None, photo=None, caption=None
        )
        intent = parse_intent(msg)
        assert intent["type"] == "link"
        assert "https://example.com/event" in intent["urls"]

    def test_document_intent(self):
        """Document uploads detected."""
        msg = TelegramMessage(
            message_id=1, chat_id=1, user_id=1, username="test",
            first_name=None, last_name=None,
            text=None, date=datetime.now(timezone.utc),
            entities=[], document={"file_id": "x"}, photo=None, caption=None
        )
        intent = parse_intent(msg)
        assert intent["type"] == "document"
        assert intent["has_document"] is True

    def test_photo_intent(self):
        """Photo uploads detected."""
        msg = TelegramMessage(
            message_id=1, chat_id=1, user_id=1, username="test",
            first_name=None, last_name=None,
            text=None, date=datetime.now(timezone.utc),
            entities=[], document=None, photo=[{"file_id": "x"}], caption=None
        )
        intent = parse_intent(msg)
        assert intent["type"] == "photo"
        assert intent["has_photo"] is True

    def test_text_intent(self):
        """Plain text messages."""
        msg = TelegramMessage(
            message_id=1, chat_id=1, user_id=1, username="test",
            first_name=None, last_name=None,
            text="Remind me about meeting tomorrow", date=datetime.now(timezone.utc),
            entities=[], document=None, photo=None, caption=None
        )
        intent = parse_intent(msg)
        assert intent["type"] == "text"


class TestReadingPages:
    """What a followed link turns into before the model sees it. The old
    tests here asserted only `isinstance(result, list)`, which a swallowed
    model failure also satisfied (1.1.0)."""

    def test_visible_text_without_scripts(self):
        html = "<html><body><script>x()</script><h1>Training</h1><p>Monday 18:00</p></body></html>"
        text = text_from_html(html)
        assert "Training" in text and "Monday 18:00" in text and "x()" not in text

    def test_json_ld_event_goes_first(self):
        html = ('<html><head><script type="application/ld+json">'
                '{"@type": "Event", "name": "Match", "startDate": "2026-09-22T18:00:00+02:00"}'
                "</script></head><body>Match</body></html>")
        assert text_from_html(html).startswith('{"@type": "Event"')


class TestUnavailableReply:
    @pytest.mark.asyncio
    async def test_model_down_is_said(self):
        """A model outage is answered as one, never as "nothing with a date"."""
        from hmbi import telegram
        from hmbi.database import get_session
        from hmbi.llm import LLMUnavailable
        from hmbi.models import TelegramChat
        from sqlalchemy import delete
        replies = []

        async def fake_reply(chat_id, text):
            replies.append(text)

        async def down(*a, **k):
            raise LLMUnavailable("down")

        async with get_session() as s:
            s.add(TelegramChat(chat_id="5", name="Family", state="approved", concerns=["test"]))
            await s.commit()
        msg = parse_message({"message_id": 1, "chat": {"id": 5, "type": "private"},
                             "from": {"id": 5}, "date": 0, "text": "Dentist Friday 9:00"})
        try:
            with patch.object(telegram, "_reply", fake_reply), patch.object(telegram, "ingest_message", down):
                await telegram.process_telegram_message(msg)
        finally:
            async with get_session() as s:
                await s.execute(delete(TelegramChat))
                await s.commit()
        assert replies == [telegram.UNAVAILABLE_REPLY]


class TestBotOff:
    """HMBI_TELEGRAM_BOT=off: no call reaches Telegram, the token is kept."""

    @pytest.mark.asyncio
    async def test_off_hides_the_token(self, monkeypatch):
        from hmbi import pluginvalues
        from hmbi.database import get_session
        from hmbi.telegram import bot_token
        async with get_session() as s:
            await pluginvalues.put_secret(s, pluginvalues.TOKEN, "123:abc")
        try:
            monkeypatch.setenv("HMBI_TELEGRAM_BOT", "off")
            assert await bot_token() is None
            monkeypatch.delenv("HMBI_TELEGRAM_BOT")
            assert await bot_token() == "123:abc"
        finally:
            async with get_session() as s:
                await pluginvalues.drop(s, pluginvalues.TOKEN)

    @pytest.mark.asyncio
    async def test_off_refuses_to_send(self, monkeypatch):
        from hmbi import telegram
        monkeypatch.setenv("HMBI_TELEGRAM_BOT", "off")
        sent = AsyncMock()
        monkeypatch.setattr(telegram.TelegramBot, "send_message", sent)
        with pytest.raises(RuntimeError, match="off"):
            await telegram.send_reminder(1, "x")
        sent.assert_not_called()


@pytest.mark.asyncio
async def test_the_bot_wears_the_apps_icon_once_per_token_and_photo(tmp_path, monkeypatch):
    """setMyProfilePhoto with the app's icon as a static JPG when the poller starts on a token; the
    mark beside the database keeps the same token and photo from being sent again."""
    import httpx
    from hmbi import telegram
    monkeypatch.setattr(telegram.settings, "database_url", f"sqlite+aiosqlite:///{tmp_path}/hmbi.db")
    seen, answer = [], {"ok": True, "result": True}

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=answer)
    bot = TelegramBot("5555:synthetic")
    bot.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    assert await telegram.ensure_photo(bot) is True
    assert seen[0].url.path.endswith("/setMyProfilePhoto") and b"attach://icon" in seen[0].content
    assert telegram.PHOTO.read_bytes() in seen[0].content
    assert await telegram.ensure_photo(bot) is False and len(seen) == 1
    other = TelegramBot("6666:synthetic")
    other.client = bot.client
    answer["ok"] = False
    assert await telegram.ensure_photo(other) is False and len(seen) == 2   # refused: asked again next start
