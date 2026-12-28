"""hmbi#8 phase 3: the review queue, one provider per ingest with hosted models
behind an admin switch, and who owns a watched-folder file."""

import logging
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from hmbi import policy
from hmbi.database import get_session
from hmbi.ingest import ProviderRefused, resolve_provider, save_extracted_item
from hmbi.main import app
from hmbi.models import Event, Proposal, SourceType, User
from tests.conftest import hold_policy, make_user, reset_policy
from tests.hmc import gateway


async def _user(email: str) -> User:
    async with get_session() as s:
        u = (await s.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if u is None:
            u = User(username=email.split("@")[0].lower(), email=email,
                    display_name=email.split("@")[0], role="user")
            s.add(u)
            await s.commit()
            await s.refresh(u)
        return u


async def _admin() -> User:
    return await _user("test@example.com")


async def _propose(user: User, item: dict) -> int:
    async with get_session() as s:
        p = await save_extracted_item(s, user, item, SourceType.TELEGRAM, "msg")
        await s.commit()  # the caller commits since 1.1.0
        return p.id if p else None


@pytest.fixture(autouse=True)
def _policy_reset():
    reset_policy()
    yield
    reset_policy()


# ---- the review queue -------------------------------------------------------

@pytest.mark.asyncio
async def test_extraction_queues_a_proposal_and_writes_no_event(client):
    admin = await _admin()
    async with get_session() as s:
        before = len((await s.execute(select(Event))).scalars().all())
    pid = await _propose(admin, {
        "type": "event", "title": "Dentist", "dtstart": "2026-10-01T09:00", "timezone": "Europe/Berlin",
        "provider": "ollama", "extracted_by": "qwen2.5:7b-instruct", "confidence": 70,
    })
    async with get_session() as s:
        after = len((await s.execute(select(Event))).scalars().all())
    assert pid and before == after

    res = await client.get("/api/proposals")
    mine = [p for p in res.json() if p["id"] == pid][0]
    assert mine["provider"] == "ollama" and mine["model"] == "qwen2.5:7b-instruct"
    assert mine["hosted"] is False
    assert (await client.get("/api/proposals/count")).json()["pending"] >= 1


@pytest.mark.asyncio
async def test_event_without_a_start_is_not_proposed():
    assert await _propose(await _admin(), {"type": "event", "title": "No date"}) is None


@pytest.mark.asyncio
async def test_accept_writes_the_event_once_and_keeps_provenance(client):
    pid = await _propose(await _admin(), {
        "type": "event", "title": "Swim", "dtstart": "2026-10-02T17:00:00+00:00",
        "provider": "openai", "extracted_by": "gpt-x",
    })
    res = await client.post(f"/api/proposals/{pid}/accept", json={})
    assert res.status_code == 200, res.text
    event_id = res.json()["event_id"]
    async with get_session() as s:
        ev = await s.get(Event, event_id)
        assert ev.extracted_by == "openai:gpt-x"
        assert ev.human_edited is False
        assert ev.raw_payload["title"] == "Swim"
    assert (await client.post(f"/api/proposals/{pid}/accept", json={})).status_code == 409


@pytest.mark.asyncio
async def test_an_edit_on_accept_marks_it_human(client):
    pid = await _propose(await _admin(), {
        "type": "event", "title": "Swm", "dtstart": "2026-10-02T17:00:00+00:00", "provider": "ollama",
    })
    res = await client.post(f"/api/proposals/{pid}/accept", json={"title": "Swim"})
    async with get_session() as s:
        ev = await s.get(Event, res.json()["event_id"])
        assert ev.title == "Swim" and ev.human_edited is True


@pytest.mark.asyncio
async def test_task_accept_and_reject(client):
    admin = await _admin()
    t1 = await _propose(admin, {"type": "task", "title": "Homework", "due_date": "2026-10-03T12:00:00"})
    t2 = await _propose(admin, {"type": "task", "title": "Junk"})
    assert (await client.post(f"/api/proposals/{t1}/accept")).json()["task_id"]
    res = await client.post(f"/api/proposals/{t2}/reject")
    assert res.json()["status"] == "rejected"
    rejected = await client.get("/api/proposals", params={"status": "rejected"})
    assert t2 in [p["id"] for p in rejected.json()]


@pytest.mark.asyncio
async def test_someone_elses_proposal_is_not_found(client):
    other = await _user("other-owner@example.com")
    pid = await _propose(other, {"type": "task", "title": "Theirs"})
    assert (await client.post(f"/api/proposals/{pid}/accept")).status_code == 404
    assert (await client.post(f"/api/proposals/{pid}/reject")).status_code == 404


# ---- one provider per ingest -----------------------------------------------

@pytest.mark.asyncio
async def test_resolve_provider_honours_the_admin_switch():
    u = await _user("resolver@example.com")
    async with get_session() as s:
        assert await resolve_provider(s, u, None) == "ollama"
        # an explicit request for a hosted one is refused
        with pytest.raises(ProviderRefused):
            await resolve_provider(s, u, "openai")
        hold_policy(hosted_llm_allowed=True)
        # nobody has a default of their own (2.04.0): none asked is local
        assert await resolve_provider(s, u, None) == "ollama"
        assert await resolve_provider(s, u, "anthropic") == "anthropic"
        with pytest.raises(ProviderRefused):
            await resolve_provider(s, u, "nonsense")


@pytest.mark.asyncio
async def test_no_silent_fallback_to_a_hosted_model():
    """0.3.0 tried Ollama and then quietly sent the text to OpenAI. With nothing asked for, even
    with hosted models allowed, the text runs locally, and only locally."""
    from hmbi.ingest import ingest_text
    gate = gateway('{"items": []}')
    u = await _user("fallback@example.com")
    hold_policy(hosted_llm_allowed=True)
    with patch("hmbi.llm.gateway", return_value=gate):
        async with get_session() as s:
            assert await ingest_text(s, u, "Dentist on Monday at 9", SourceType.UI, None) == []
    assert len(gate.calls) == 1 and gate.calls[0]["input"]["prompt"].endswith("Dentist on Monday at 9")


@pytest.mark.asyncio
async def test_items_are_tagged_with_the_provider_that_ran():
    from hmbi.ingest import ingest_text

    u = await _user("tagger@example.com")
    with patch("hmbi.llm.gateway", return_value=gateway('{"items": [{"type": "task", "title": "t"}]}')):
        async with get_session() as s:
            items = await ingest_text(s, u, "text", SourceType.UI, None)
    assert items[0]["provider"] == "ollama"
    assert items[0]["extracted_by"] == "qwen2.5:7b-instruct"


@pytest.mark.asyncio
async def test_upload_refuses_a_hosted_provider_while_switched_off(client):
    res = await client.post("/api/upload/document", data={"provider": "openai"},
                            files={"file": ("a.txt", b"Dentist Monday 9:00", "text/plain")})
    assert res.status_code == 403


@pytest.mark.asyncio
async def test_ingest_providers_offer_local_only_while_switched_off(client):
    body = (await client.get("/api/ingest/providers")).json()
    assert body["hosted_allowed"] is False
    assert [o["name"] for o in body["options"]] == ["ollama"]


@pytest.mark.asyncio
async def test_the_policy_is_read_only_and_is_what_hmc_holds(client):
    """Set in HMC (hmbi/policy.py): no route writes it, and a value that is not a bool is the
    default, so a malformed copy never turns a hosted model on."""
    assert policy.snapshot() == {
        "hosted_llm_allowed": False, "source_dropins_allowed": False, "folder_owner": None}
    hold_policy(hosted_llm_allowed=True, folder_owner="someone")
    assert policy.get("hosted_llm_allowed") is True and policy.get("folder_owner") == "someone"
    hold_policy(hosted_llm_allowed="true")
    assert policy.get("hosted_llm_allowed") is False
    for method in ("put", "post", "patch"):
        res = await getattr(client, method)("/api/admin/policy", json={"hosted_llm_allowed": True})
        assert res.status_code in (404, 405), method
    assert (await client.put("/api/llm/settings", json={"provider": "openai"})).status_code in (404, 405)


# ---- Telegram (the chats and the token: tests/test_plugins.py) -----------

def test_ingest_reply_names_count_and_provider():
    from hmbi.telegram import ingest_reply
    assert "Nothing" in ingest_reply([])
    text = ingest_reply([{"provider": "ollama"}, {"provider": "ollama"}])
    assert text.startswith("2 proposals") and "ollama" in text


@pytest.mark.asyncio
async def test_poller_is_built_from_the_token_string():
    """main passed a TelegramBot where the token belongs, so it never polled."""
    from hmbi import pluginvalues, telegram
    async with get_session() as s:
        await pluginvalues.put_secret(s, pluginvalues.TOKEN, "123:abc")
    try:
        with patch.object(telegram.TelegramPoller, "start", AsyncMock()), \
             patch.object(telegram.TelegramPoller, "stop", AsyncMock()):
            assert await telegram.restart_poller() is True
            assert telegram._poller.bot.base_url == "https://api.telegram.org/bot123:abc"
            await telegram.stop_poller()
    finally:
        async with get_session() as s:
            await pluginvalues.drop(s, pluginvalues.TOKEN)


def test_log_lines_never_carry_a_bot_token():
    from hmbi.logscrub import ScrubbingFormatter, scrub
    url = "GET https://api.telegram.org/bot123456789:AAFRSPsyntheticStandInNotARealToken0/getMe"
    assert "AAFRSP" not in scrub(url)
    rec = logging.LogRecord("httpx", logging.ERROR, __file__, 1, "failed %s", (url,), None)
    assert "AAFRSP" not in ScrubbingFormatter("%(message)s").format(rec)


# ---- watched folder owner --------------------------------------------------

@pytest.mark.asyncio
async def test_folder_owner_routing(tmp_path):
    from hmbi.folder_watch import folder_slug, resolve_owner

    u = await make_user("kid-one", "user", "Kid One", "Kid.One@example.com")
    assert folder_slug(u) == "kid.one"
    async with get_session() as s:
        # root file, no owner set: left alone
        assert await resolve_owner(s, tmp_path, tmp_path / "a.pdf") is None
        # subfolder named after a user
        assert (await resolve_owner(s, tmp_path, tmp_path / "kid.one" / "a.pdf")).id == u.id
        # unknown subfolder and the archive
        assert await resolve_owner(s, tmp_path, tmp_path / "nobody" / "a.pdf") is None
        assert await resolve_owner(s, tmp_path, tmp_path / "archive" / "a.pdf") is None
        # the owner is HMC's handle for the person, and `none` or a handle with no row is nobody
        hold_policy(folder_owner="kid-one")
        assert (await resolve_owner(s, tmp_path, tmp_path / "a.pdf")).id == u.id
        hold_policy(folder_owner="none")
        assert await resolve_owner(s, tmp_path, tmp_path / "a.pdf") is None
        hold_policy(folder_owner="nobody-has-this-handle")
        assert await resolve_owner(s, tmp_path, tmp_path / "a.pdf") is None


@pytest.mark.asyncio
async def test_long_poll_read_timeout_outlasts_the_poll():
    from hmbi.telegram import TelegramBot
    bot = TelegramBot("1:x")
    resp = type("R", (), {"raise_for_status": lambda self: None, "json": lambda self: {"ok": True, "result": []}})()
    bot.client.get = AsyncMock(return_value=resp)
    await bot.get_updates(timeout=30)
    assert bot.client.get.call_args.kwargs["timeout"] > 30
    await bot.close()
