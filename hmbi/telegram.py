"""Telegram bot client and poller service."""

import asyncio
import hashlib
import json
import logging
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Callable, Awaitable
from pathlib import Path
from urllib.parse import urlparse

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi.config import settings
from hmbi.database import get_session
from hmbi.models import Event, Task, SourceType, User

logger = logging.getLogger(__name__)


@dataclass
class TelegramMessage:
    """Parsed Telegram message."""
    message_id: int
    chat_id: int
    user_id: int
    username: Optional[str]
    first_name: Optional[str]
    last_name: Optional[str]
    text: Optional[str]
    date: datetime
    entities: list[dict]
    document: Optional[dict]
    photo: Optional[list[dict]]
    caption: Optional[str]
    chat_type: str = "private"


class TelegramBot:
    """Telegram Bot API client."""

    def __init__(self, token: str):
        self.token = token
        self.base_url = f"https://api.telegram.org/bot{token}"
        self.client = httpx.AsyncClient(timeout=30.0)

    async def close(self):
        await self.client.aclose()

    async def set_photo(self, jpg: bytes) -> bool:
        """setMyProfilePhoto: a static photo uploaded in multipart, named by attach://."""
        resp = await self.client.post(f"{self.base_url}/setMyProfilePhoto",
                                      data={"photo": json.dumps({"type": "static", "photo": "attach://icon"})},
                                      files={"icon": ("icon.jpg", jpg, "image/jpeg")}, timeout=60.0)
        return bool(resp.json().get("ok"))

    async def get_me(self) -> dict:
        """Get bot info."""
        resp = await self.client.get(f"{self.base_url}/getMe")
        resp.raise_for_status()
        return resp.json()["result"]

    async def get_updates(
        self,
        offset: Optional[int] = None,
        limit: int = 100,
        timeout: int = 30,
        allowed_updates: Optional[list[str]] = None,
    ) -> list[dict]:
        """Raw updates via long polling. The poller stores them as jobs; they
        are parsed when the job runs (parse_message)."""
        params = {"limit": limit, "timeout": timeout}
        if offset:
            params["offset"] = offset
        if allowed_updates:
            params["allowed_updates"] = json.dumps(allowed_updates)

        # The read timeout must outlast the long poll: with both at 30s every
        # quiet poll ended in a ReadTimeout, a stack trace and a 5s back-off,
        # so a message could wait 35s instead of arriving at once (0.4.0).
        resp = await self.client.get(
            f"{self.base_url}/getUpdates", params=params, timeout=timeout + 15)
        resp.raise_for_status()
        data = resp.json()

        if not data.get("ok"):
            raise RuntimeError(f"Telegram API error: {data}")

        return data["result"]

    async def send_message(
        self,
        chat_id: int,
        text: str,
        parse_mode: str | None = None,
        reply_markup: Optional[dict] = None,
    ) -> dict:
        """Send a message."""
        data = {"chat_id": chat_id, "text": text}
        if parse_mode:
            data["parse_mode"] = parse_mode
        if reply_markup:
            data["reply_markup"] = json.dumps(reply_markup)

        resp = await self.client.post(f"{self.base_url}/sendMessage", json=data)
        resp.raise_for_status()
        return resp.json()["result"]

    async def get_file(self, file_id: str) -> dict:
        """Get file info."""
        resp = await self.client.get(f"{self.base_url}/getFile", params={"file_id": file_id})
        resp.raise_for_status()
        return resp.json()["result"]

    async def download_file(self, file_path: str) -> bytes:
        """Download a file by its path."""
        url = f"https://api.telegram.org/file/bot{self.token}/{file_path}"
        resp = await self.client.get(url)
        resp.raise_for_status()
        return resp.content



def parse_message(msg: dict) -> TelegramMessage:
    """Parse a raw Bot API message dict."""
    from_user = msg.get("from", {})
    return TelegramMessage(
        message_id=msg["message_id"],
        chat_id=msg["chat"]["id"],
        user_id=from_user.get("id"),
        username=from_user.get("username"),
        first_name=from_user.get("first_name"),
        last_name=from_user.get("last_name"),
        text=msg.get("text"),
        date=datetime.fromtimestamp(msg["date"], tz=timezone.utc),
        entities=msg.get("entities", []),
        document=msg.get("document"),
        photo=msg.get("photo"),
        caption=msg.get("caption"),
        chat_type=msg["chat"].get("type", "private"),
    )


# The bot wears the app's icon: the icon as Telegram takes a profile photo.
PHOTO = Path(__file__).with_name("bot.jpg")


def _photo_mark_file() -> Optional[Path]:
    """Where the mark of the photo last set is kept: beside the SQLite database, which is durable."""
    url = settings.database_url
    return Path(url.split(":///", 1)[1]).with_name("telegram-photo") if url.startswith("sqlite") and ":///" in url else None


async def ensure_photo(bot: "TelegramBot") -> bool:
    """Set the bot's photo to the app's icon once per token and photo: when the poller starts on a token,
    so at enroll and for a bot connected before. Whether it was set now; a refusal is asked again at the
    next start."""
    marks = _photo_mark_file()
    if marks is None or not PHOTO.exists():
        return False
    jpg = PHOTO.read_bytes()
    mark = f"{hashlib.sha256(bot.token.encode()).hexdigest()[:12]}:{hashlib.sha256(jpg).hexdigest()[:12]}"
    if marks.exists() and marks.read_text().strip() == mark:
        return False
    try:
        ok = await bot.set_photo(jpg)
    except (httpx.HTTPError, ValueError) as e:
        logger.warning("setting the bot's photo failed: %s", type(e).__name__)
        return False
    if not ok:
        logger.warning("Telegram refused the bot's photo")
        return False
    marks.write_text(mark + "\n")
    return True


class TelegramPoller:
    """Long poll that turns updates into ingest jobs, plus the worker that runs them.

    The poll loop does no work of its own: for each batch it queues one job
    per update and saves the next offset IN THE SAME TRANSACTION, then polls
    again. So the loop cycles every 30s whatever an extraction costs (liveness
    stays true), a crash after the commit loses nothing, and a crash before it
    re-receives the batch into jobs that already exist (dedupe on update_id).
    Up to 0.5.1 the offset lived in memory and the handler ran inline.

    Only `message` is taken: `edited_message` was ingested as a new message and
    made duplicate proposals.
    """

    def __init__(self, token: str, handler: Callable[[TelegramMessage], Awaitable[None]]):
        self.bot = TelegramBot(token)
        self.handler = handler
        self.running = False
        self.last_cycle = time.monotonic()
        self._task: Optional[asyncio.Task] = None
        self._worker: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()

    async def start(self):
        if self.running:
            return
        self.running = True
        self._stop.clear()
        await ensure_photo(self.bot)
        self._task = asyncio.create_task(self._poll_loop())
        from hmbi.jobs import run_worker
        self._worker = asyncio.create_task(run_worker("telegram", self._run_job, self._stop))
        logger.info("Telegram poller started")

    async def stop(self):
        self.running = False
        self._stop.set()
        for t in (self._task, self._worker):
            if t:
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass
        await self.bot.close()
        logger.info("Telegram poller stopped")

    async def _run_job(self, payload: dict) -> None:
        await self.handler(parse_message(payload["message"]))

    async def _poll_loop(self):
        from sqlalchemy import update
        from hmbi.database import db_session_factory
        from hmbi.jobs import enqueue
        from hmbi.models import AppState

        while self.running:
            self.last_cycle = time.monotonic()
            try:
                async with db_session_factory() as session:
                    offset = (await session.get(AppState, 1)).telegram_offset or 0
                updates = await self.bot.get_updates(
                    offset=offset or None, limit=100, timeout=30, allowed_updates=["message"])
                if not updates:
                    continue
                async with db_session_factory() as session:
                    for u in updates:
                        msg = u.get("message")
                        if msg and msg.get("chat", {}).get("type") == "private":
                            await enqueue(session, "telegram", f"tg:{u['update_id']}", {"message": msg})
                    await session.execute(update(AppState).where(AppState.id == 1).values(
                        telegram_offset=max(u["update_id"] for u in updates) + 1))
                    await session.commit()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Telegram polling error: %s", type(e).__name__)
                await asyncio.sleep(5)


def parse_intent(message: TelegramMessage) -> dict:
    """Infer intent from message (no verb menus - per blocks/telegram.md)."""
    text = message.text or message.caption or ""
    text_lower = text.lower().strip()

    # URL detection
    urls = []
    if message.entities:
        for entity in message.entities:
            if entity.get("type") == "url":
                offset = entity.get("offset", 0)
                length = entity.get("length", 0)
                urls.append(message.text[offset:offset + length])

    # Check for URLs in text
    import re
    url_pattern = r'https?://[^\s]+'
    urls.extend(re.findall(url_pattern, text))

    intent = {
        "type": "unknown",
        "raw_text": text,
        "urls": list(set(urls)),  # deduplicate
        "has_document": message.document is not None,
        "has_photo": message.photo is not None,
    }

    # Intent inference
    if text_lower.startswith(("/hmbi", "/start", "/help")):
        intent["type"] = "command"
        intent["command"] = text_lower.split()[0]
    elif urls:
        intent["type"] = "link"
    elif message.document:
        intent["type"] = "document"
    elif message.photo:
        intent["type"] = "photo"
    elif text:
        intent["type"] = "text"

    return intent


# --- the household's chats ---------------------------------------------------
#
# A chat belongs to the household, not to a person (contract 2.12, hmkit blocks/plugins.md). Up to
# 3.09.0 a person linked their own chat in Account with a one-time code; now a private chat that
# writes to the bot is recorded as WAITING, and an admin approves it in the menu (Plugins,
# Telegram, Chats), naming whom it concerns. The admin's approval is the whole authorisation, so a
# stranger who finds the bot gets one polite answer and nothing is read, filed or replied to
# until then. In a group the bot stays silent (the poller does not even queue it).
# What an approved chat sends is filed under the first person it concerns who has used hmbi, and
# tagged with everyone it concerns; a reminder reaches every approved chat that concerns its owner.

MAX_WAITING = 20     # chats that wrote and wait; the oldest goes, so a stranger cannot grow the table
WAITING_REPLY = ("This chat is waiting for approval. An admin of the household approves it in HMC, "
                 "in HMbi's menu under Plugins, Telegram, Chats. Until then nothing sent here is read.")
NO_OWNER_REPLY = ("Nobody this chat concerns has opened HMbi yet, so there is no calendar to file this in. "
                  "Open HMbi once and send it again.")


def _sender_name(message: "TelegramMessage") -> str:
    full = " ".join(filter(None, [message.first_name, message.last_name]))
    return (full or message.username or str(message.chat_id))[:200]


async def chat_for(session, chat_id: str | int):
    from sqlalchemy import select
    from hmbi.models import TelegramChat
    return (await session.execute(select(TelegramChat).where(
        TelegramChat.chat_id == str(chat_id)))).scalar_one_or_none()


async def chats(session) -> list:
    """Every chat that wrote, waiting ones first, then by name."""
    from sqlalchemy import select
    from hmbi.models import TelegramChat
    rows = (await session.execute(select(TelegramChat))).scalars().all()
    return sorted(rows, key=lambda c: (c.state != "waiting", c.name.lower(), c.id))


async def note_waiting(session, message: "TelegramMessage") -> bool:
    """Record a chat that is not approved as waiting (its name is what Telegram calls the sender,
    refreshed at every message). True when it is new. At most MAX_WAITING wait."""
    from sqlalchemy import delete, select
    from hmbi.models import TelegramChat
    from hmbi.timeutil import utcnow

    row = await chat_for(session, message.chat_id)
    if row is not None:
        row.name, row.seen_at = _sender_name(message), utcnow()
        await session.commit()
        return False
    session.add(TelegramChat(chat_id=str(message.chat_id), name=_sender_name(message),
                             state="waiting", seen_at=utcnow()))
    await session.flush()
    waiting = (await session.execute(select(TelegramChat).where(TelegramChat.state == "waiting")
                                     .order_by(TelegramChat.seen_at.desc(), TelegramChat.id.desc()))).scalars().all()
    for old in waiting[MAX_WAITING:]:
        await session.execute(delete(TelegramChat).where(TelegramChat.id == old.id))
    await session.commit()
    return True


async def approve(session, chat_id: str | int, by: str, concerns: list[str]) -> bool:
    """Approve a chat, or change whom an approved one concerns. False for a chat nobody has seen."""
    row = await chat_for(session, chat_id)
    if row is None:
        return False
    if row.state != "approved":
        row.approved_by = by[:255] or None
    row.state, row.concerns = "approved", list(concerns)
    await session.commit()
    return True


async def revoke(session, chat_id: str | int) -> bool:
    """Forget a chat. What it filed stays; it waits again if it writes again."""
    from sqlalchemy import delete
    from hmbi.models import TelegramChat
    res = await session.execute(delete(TelegramChat).where(TelegramChat.chat_id == str(chat_id)))
    await session.commit()
    return bool(res.rowcount)


def _handles(user) -> set[str]:
    return {h.lower() for h in (user.hmc_sub, user.username) if h}


async def owner_for(session, chat):
    """The account what `chat` sends is filed under: the first person it concerns who has a row in
    hmbi, else the admin who approved it, else the first admin."""
    from sqlalchemy import select
    from hmbi.models import User
    users = (await session.execute(select(User).order_by(User.id))).scalars().all()
    for handle in [*(chat.concerns or []), chat.approved_by or ""]:
        for u in users:
            if handle and handle.lower() in _handles(u):
                return u
    return next((u for u in users if u.role == "admin"), None)


async def chats_concerning(session, user) -> list[str]:
    """The approved chats a reminder of `user` goes to: those that name them in `concerns`."""
    from sqlalchemy import select
    from hmbi.models import TelegramChat
    mine = _handles(user)
    rows = (await session.execute(select(TelegramChat).where(
        TelegramChat.state == "approved").order_by(TelegramChat.id))).scalars().all()
    return [c.chat_id for c in rows if mine & {h.lower() for h in (c.concerns or [])}]


async def tag_concerns(session, user, before: int, concerns: list[str] | None) -> None:
    """Whom what a chat just sent is about (contract 2.1): the proposals this message queued, found
    as the Telegram ones of `user` newer than `before` that name nobody yet."""
    from sqlalchemy import update
    from hmbi.models import Proposal
    if not concerns:
        return
    await session.execute(update(Proposal).where(
        Proposal.id > before, Proposal.owner_id == user.id, Proposal.source_type == SourceType.TELEGRAM,
        Proposal.concerns.is_(None)).values(concerns=list(concerns)))
    await session.commit()


def ingest_reply(items: list[dict]) -> str:
    """One answer per message: how many proposals, which model made them."""
    if not items:
        return "Nothing with a date in that. Nothing was added."
    providers = sorted({i.get("provider") or "ollama" for i in items})
    n = len(items)
    noun = "proposal" if n == 1 else "proposals"
    return (f"{n} {noun} waiting for review in HMbi (read by {', '.join(providers)}). "
            "Nothing is in the calendar until you accept it.")


UNAVAILABLE_REPLY = ("The model is unavailable right now, so nothing was read. "
                     "Send it again later.")
# HMC's Models set text.extract to `none` (hmbi/purposes.py): off, not broken.
OFF_REPLY = ("Reading messages is switched off in HMC's Models, so nothing was read. "
             "Calendar files (.ics) still import.")
MAX_TELEGRAM_FILE = 20 * 1024 * 1024


async def _download(file_id: str) -> bytes | None:
    token = await bot_token()
    if not token or not file_id:
        return None
    bot = TelegramBot(token)
    try:
        info = await bot.get_file(file_id)
        if (info.get("file_size") or 0) > MAX_TELEGRAM_FILE:
            return None
        return await bot.download_file(info["file_path"])
    except Exception as e:
        logger.warning("telegram file download failed: %s", type(e).__name__)
        return None
    finally:
        await bot.close()


async def ingest_message(session, user, message: TelegramMessage, intent: dict) -> list[dict]:
    """Everything in one message through hmbi.ingest: its links, its
    document, its photo (OCR plus the caption, which 1.0.0 dropped) and its
    text. Raises LLMUnavailable."""
    from hmbi.ingest import ingest_document, ingest_text, ingest_url, text_from_image
    src, ref = SourceType.TELEGRAM, f"telegram:{message.message_id}"
    items: list[dict] = []
    for url in intent.get("urls", []):
        items += await ingest_url(session, user, url, src)
    if message.document:
        doc = message.document
        content = await _download(doc.get("file_id", ""))
        if content:
            items += await ingest_document(session, user, doc.get("file_name") or "document",
                                           content, doc.get("mime_type") or "", src, ref)
    elif message.photo:
        largest = max(message.photo, key=lambda p: p.get("file_size", 0))
        content = await _download(largest.get("file_id", ""))
        if content:
            from hmbi import documents
            await documents.record(session, user, f"photo-{message.message_id}.jpg", content,
                                   "image/jpeg", "bot", ref)
            await session.commit()
            text = "\n\n".join(filter(None, [message.caption, text_from_image(content)]))
            items += await ingest_text(session, user, text, src, ref)
    elif intent.get("type") == "text":
        items += await ingest_text(session, user, message.text or "", src, ref)
    return items


async def _reply(chat_id: int, text: str) -> None:
    token = await bot_token()
    if not token:
        return
    bot = TelegramBot(token)
    try:
        # plain text: a title a model wrote may contain '<', and HTML parse
        # mode drops the whole message on one bad tag (blocks/telegram.md)
        await bot.send_message(chat_id, text, parse_mode=None)
    except Exception:
        logger.exception("telegram reply failed")
    finally:
        await bot.close()


async def process_telegram_message(message: TelegramMessage):
    """Process incoming Telegram message - entry point for poller."""
    from sqlalchemy import func, select
    from hmbi.ingest import ProviderRefused, Unreadable
    from hmbi.llm import LLMUnavailable
    from hmbi.models import Proposal

    intent = parse_intent(message)
    text = (message.text or "").strip()

    # Private chats only. The poller does not even queue anything else, and
    # this is the second gate: in a group the bot stays silent rather than
    # telling a room of people how to link it.
    if message.chat_type != "private":
        return

    async with get_session() as session:
        chat = await chat_for(session, message.chat_id)
        if chat is None or chat.state != "approved":
            # Answered once, when it first writes and at /start; a stranger who keeps writing gets
            # no more than that, and nothing it sends is read.
            new = await note_waiting(session, message)
            if new or text.startswith("/start"):
                await _reply(message.chat_id, WAITING_REPLY)
            return

        user = await owner_for(session, chat)
        if user is None:
            await _reply(message.chat_id, NO_OWNER_REPLY)
            return

        if intent["type"] == "command":
            await _reply(message.chat_id,
                         "Send me a message, a link, a photo or a document with dates in it. "
                         "I read it and put what I find in HMbi's review queue.")
            return

        before = await session.scalar(select(func.max(Proposal.id))) or 0
        try:
            items = await ingest_message(session, user, message, intent)
        except LLMUnavailable as e:
            if e.state == "off":
                await _reply(message.chat_id, OFF_REPLY)
                return
            logger.warning("telegram ingest: model unavailable: %s", e)
            await _reply(message.chat_id, UNAVAILABLE_REPLY)
            return
        except (Unreadable, ProviderRefused) as e:
            await _reply(message.chat_id, f"Not read: {e}.")
            return
        await tag_concerns(session, user, before, chat.concerns)
        await _reply(message.chat_id, ingest_reply(items))


# --- the poller's lifecycle -----------------------------------------------
#
# The token is the admin's, stored in Plugins at runtime, but the poller was
# started only at boot, and with a TelegramBot object where the token belongs, so
# it never polled at all (hmbi#8, phase 3). restart_poller() runs at startup and
# again whenever the token is saved.

_poller: Optional["TelegramPoller"] = None


def bot_disabled() -> bool:
    """True when HMBI_TELEGRAM_BOT=off: the bot neither polls nor sends.

    The token stays where it is (the sealed row), so turning the bot back on is
    removing the variable, not re-entering a credential. The admin's own off
    switch (Plugins, Telegram, Bot token) does the same and is read with the token.
    bots off for every app except hmeme for now.
    """
    import os
    return os.environ.get("HMBI_TELEGRAM_BOT", "").strip().lower() == "off"


async def bot_token() -> Optional[str]:
    """The bot token every Telegram call uses, or None while the bot is off. The one the admin
    stored in Plugins, else the environment's (a deployment whose manifest still carries one).
    Read from the database each time: the web and poller containers share it, and the poller
    sees a new token at its next look."""
    if bot_disabled():
        return None
    from hmbi import pluginvalues
    async with get_session() as session:
        if await pluginvalues.get(session, pluginvalues.OFF) == "1":
            return None
        stored = await pluginvalues.secret(session, pluginvalues.TOKEN)
    return (stored or settings.telegram_bot_token or "").strip() or None


def poller_is_external() -> bool:
    """True when the poller runs in its own container (hmkit blocks/telegram.md:
    a wedged long poll against a third party must not take the web UI down).

    The web process then never polls: one getUpdates consumer per token, and a
    second one on the same token breaks the first. Unset means in-process, which
    is what the tests and a single-container compose run use.
    """
    import os
    return os.environ.get("HMBI_TELEGRAM_POLLER", "").strip().lower() == "external"


async def restart_poller() -> bool:
    global _poller
    if poller_is_external():
        return False
    if _poller is not None:
        await _poller.stop()
        _poller = None
    token = await bot_token()
    if not token:
        return False
    _poller = TelegramPoller(token, process_telegram_message)
    await _poller.start()
    return True


async def stop_poller() -> None:
    global _poller
    if _poller is not None:
        await _poller.stop()
        _poller = None


async def bot_username() -> Optional[str]:
    token = await bot_token()
    return await check_token(token) if token else None


def fingerprint(token: str) -> str:
    """What identifies a token in the stored bot name without being it."""
    return hashlib.sha256(token.encode()).hexdigest()[:12]


async def note_bot(token: str, name: str | None = None) -> None:
    """Keep the @name Telegram gave this token where the menu can show it (`name` when the caller
    just asked, else asked now). Nothing is kept for a token Telegram does not answer for."""
    from hmbi import pluginvalues
    name = name if name is not None else await check_token(token)
    if name:
        async with get_session() as session:
            await pluginvalues.put(session, pluginvalues.BOT, f"{fingerprint(token)}:{name}")


async def check_token(token: str) -> Optional[str]:
    """The bot's @name when `token` answers getMe, else None (used before saving it)."""
    bot = TelegramBot(token)
    try:
        return (await bot.get_me()).get("username") or ""
    except Exception as e:
        logger.warning("telegram getMe failed: %s", type(e).__name__)
        return None
    finally:
        await bot.close()


async def send_reminder(chat_id: str | int, text: str) -> None:
    """Send a reminder as plain text. Raises on failure, so the ledger records
    it and retries: 0.5.x returned False and the reminder was still marked
    sent. Plain text, because a '<' in an event title made Telegram answer 400
    to the HTML parse mode and the reminder was lost."""
    token = await bot_token()
    if not token:
        raise RuntimeError("Telegram bot is off or has no token (Plugins, Telegram)")
    bot = TelegramBot(token)
    try:
        await bot.send_message(chat_id, text, parse_mode=None)
    finally:
        await bot.close()
