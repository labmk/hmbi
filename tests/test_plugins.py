"""Plugins are the household's, set up in the app's menu (contract 2.12, hmkit blocks/plugins.md,
hmbi/pluginvalues.py, hmbi/api/menu.py): the bot token is the app's own sealed value; a
Telegram chat belongs to the household, waits for an admin's approval and names whom it concerns;
the per-person links of before became approved chats."""

import json
import sqlite3
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import delete, select

from hmbi import migrations, pluginvalues, runtime, telegram
from hmbi.database import get_session
from hmbi.models import PluginValue, Proposal, SourceType, TelegramChat
from tests import hmc
from tests.conftest import make_user

TOKEN = "123456789:AAsynthetic-stand-in-not-a-real-token"      # the shape BotFather gives, not a real one


def gov(actor: str = "test") -> dict:
    return {"Authorization": "Bearer " + hmc.token("hmc", None), "X-HM-Actor": actor}


@pytest.fixture(autouse=True)
async def _clean():
    async def wipe():
        async with get_session() as s:
            await s.execute(delete(PluginValue))
            await s.execute(delete(TelegramChat))
            await s.commit()
    await wipe()
    yield
    await wipe()
    runtime.use({})


def _msg(text="hello", chat_id=777001, chat_type="private", first="Mum"):
    from datetime import datetime, timezone
    return telegram.TelegramMessage(
        message_id=1, chat_id=chat_id, user_id=1, username=None, first_name=first, last_name=None,
        text=text, date=datetime.now(timezone.utc), entities=[], document=None, photo=None,
        caption=None, chat_type=chat_type)


async def _stored(key):
    async with get_session() as s:
        return await pluginvalues.get(s, key)


# --- the token: sealed, write-only ------------------------------------------------

async def test_a_secret_is_never_stored_unsealed(monkeypatch):
    monkeypatch.setattr("hmbi.pluginvalues.seal.seal", lambda v: v)
    async with get_session() as s:
        with pytest.raises(ValueError):
            await pluginvalues.put_secret(s, pluginvalues.TOKEN, TOKEN)
    assert await _stored(pluginvalues.TOKEN) is None


async def test_the_token_form_is_write_only_and_the_off_switch_keeps_the_token(raw_client):
    # not a bot token: refused where it is typed, nothing stored
    r = await raw_client.post("/api/menu/telegram/token", json={"token": "nonsense"}, headers=gov())
    assert r.status_code == 400 and await _stored(pluginvalues.TOKEN) is None
    # a token Telegram does not answer for: refused as well
    with patch("hmbi.telegram.check_token", AsyncMock(return_value=None)):
        r = await raw_client.post("/api/menu/telegram/token", json={"token": TOKEN}, headers=gov())
    assert r.status_code == 400 and TOKEN not in r.text and await _stored(pluginvalues.TOKEN) is None
    # a good one is stored sealed, and no answer carries it
    with patch("hmbi.telegram.check_token", AsyncMock(return_value="hm_family_bot")):
        r = await raw_client.post("/api/menu/telegram/token", json={"token": TOKEN}, headers=gov())
    assert r.status_code == 200 and TOKEN not in r.text
    assert (await _stored(pluginvalues.TOKEN)).startswith("sealed:v1:")
    seen = [await raw_client.get(p, headers=gov()) for p in (
        "/api/menu/telegram", "/api/menu/telegram/token", "/api/menu/telegram/chats", "/api/menu/status",
        "/api/menu/exposures", "/api/menu/attention", "/api/menu")]
    assert all(TOKEN not in x.text and "AAsynthetic" not in x.text for x in seen)
    assert seen[1].json() == {"values": {"off": False}}               # a secret has no value to read
    assert seen[0].json()["values"]["bot"] == "@hm_family_bot"
    # an empty token keeps the stored one; off keeps it too and silences the bot
    r = await raw_client.post("/api/menu/telegram/token", json={"token": "", "off": True}, headers=gov())
    assert r.status_code == 200
    assert await telegram.bot_token() is None and (await _stored(pluginvalues.TOKEN)).startswith("sealed:")
    assert (await raw_client.get("/api/menu/telegram", headers=gov())).json()["values"]["state"] == "switched off"
    assert (await raw_client.get("/api/menu/telegram/token", headers=gov())).json() == {"values": {"off": True}}
    await raw_client.post("/api/menu/telegram/token", json={"off": False}, headers=gov())
    assert await telegram.bot_token() == TOKEN


async def test_a_token_the_key_no_longer_opens_is_said_not_crashed(raw_client, monkeypatch):
    async with get_session() as s:
        await pluginvalues.put_secret(s, pluginvalues.TOKEN, TOKEN)
    monkeypatch.setattr("hmbi.seal.settings.secret_key", "another-key-another-key-another-key-0000")
    assert await telegram.bot_token() is None
    state = (await raw_client.get("/api/menu/telegram", headers=gov())).json()["values"]["state"]
    assert "cannot be read" in state


async def test_the_environment_token_still_serves_a_deployment_that_carries_one(monkeypatch):
    monkeypatch.setattr(telegram.settings, "telegram_bot_token", "555:env")
    assert await telegram.bot_token() == "555:env"
    async with get_session() as s:
        await pluginvalues.put_secret(s, pluginvalues.TOKEN, TOKEN)
    assert await telegram.bot_token() == TOKEN                         # the admin's own wins


# --- chats: waiting, approved with whom they concern, revoked ------------------------------------

async def test_an_unknown_chat_waits_and_nothing_it_sends_is_read():
    replies = []
    read = AsyncMock()
    with patch("hmbi.telegram._reply", AsyncMock(side_effect=lambda c, t: replies.append(t))), \
         patch("hmbi.telegram.ingest_message", read):
        await telegram.process_telegram_message(_msg("/start"))
        await telegram.process_telegram_message(_msg("Dentist on Friday at 9"))
        await telegram.process_telegram_message(_msg("/start"))
        await telegram.process_telegram_message(_msg("hi", chat_type="group", chat_id=-5))   # a group: ignored
    assert replies == [telegram.WAITING_REPLY, telegram.WAITING_REPLY] and "Plugins" in replies[0]
    read.assert_not_called()
    async with get_session() as s:
        rows = await telegram.chats(s)
    assert [(c.chat_id, c.name, c.state) for c in rows] == [("777001", "Mum", "waiting")]


async def test_only_so_many_chats_wait_and_the_oldest_goes():
    with patch("hmbi.telegram._reply", AsyncMock()):
        for n in range(telegram.MAX_WAITING + 3):
            await telegram.process_telegram_message(_msg(chat_id=9000 + n, first=f"c{n}"))
    async with get_session() as s:
        ids = {c.chat_id for c in await telegram.chats(s)}
    assert len(ids) == telegram.MAX_WAITING and "9000" not in ids and f"{9000 + telegram.MAX_WAITING + 2}" in ids


async def test_an_admin_approves_with_whom_it_concerns_and_it_files_for_them(raw_client):
    await make_user("mum", "user", "Mum")
    runtime.use({}, household=[{"handle": "mum", "display": "Mum"}, {"handle": "kid", "display": "Kim"},
                               {"handle": "dad", "display": "Dad"}])
    with patch("hmbi.telegram._reply", AsyncMock()):
        await telegram.process_telegram_message(_msg("/start"))
    # listed as waiting, with the attention item HMC shows, and its number nowhere in either
    items = (await raw_client.get("/api/menu/telegram/chats", headers=gov())).json()["items"]
    assert [(i["title"], i["facts"]["state"], i["actions"]) for i in items] == [
        ("Mum", "waiting", ["approve", "revoke"])]
    att = (await raw_client.get("/api/menu/attention", headers=gov())).json()["items"]
    assert len(att) == 1 and att[0]["node"] == "plugins/telegram/chats" and "Mum" in att[0]["text"]
    assert "777001" not in json.dumps(att)
    # approved: concerns Kim and Mum (a handle HMC does not hold is dropped)
    r = await raw_client.post("/api/menu/telegram/chats/777001/approve", headers=gov("test"),
                              json={"concerns": ["kid", "mum", "ghost"]})
    assert r.status_code == 200
    items = (await raw_client.get("/api/menu/telegram/chats", headers=gov())).json()["items"]
    assert items[0]["facts"] == {"state": "approved", "concerns": "Kim, Mum"} and items[0]["actions"] == ["concerns", "revoke"]
    assert (await raw_client.get("/api/menu/attention", headers=gov())).json() == {"items": []}

    async def read(session, user, message, intent):
        from hmbi.ingest import save_extracted_item
        await save_extracted_item(session, user, {"type": "event", "title": "Dentist",
                                                  "dtstart": "2026-12-20T09:00:00"}, SourceType.TELEGRAM, "telegram:1")
        await session.commit()
        return [{"title": "Dentist"}]
    replies = []
    with patch("hmbi.telegram._reply", AsyncMock(side_effect=lambda c, t: replies.append(t))), \
         patch("hmbi.telegram.ingest_message", read):
        await telegram.process_telegram_message(_msg("Dentist on Friday at 9"))
    assert replies[0].startswith("1 proposal")
    mum = await make_user("mum", "user", "Mum")
    async with get_session() as s:
        p = (await s.execute(select(Proposal).where(Proposal.source_ref == "telegram:1"))).scalars().one()
        filed = (p.owner_id, p.concerns)
        await s.execute(delete(Proposal).where(Proposal.id == p.id))
        await s.commit()
    # filed under the first of them who has opened hmbi (Kim has not: Mum), tagged with both
    assert filed == (mum.id, ["kid", "mum"])
    # Whom it concerns changes later; Revoke needs its word, forgets the chat, and it waits again.
    assert (await raw_client.post("/api/menu/telegram/chats/777001/concerns", headers=gov(),
                                  json={"concerns": ["dad"]})).status_code == 200
    assert (await raw_client.post("/api/menu/telegram/chats/777001/revoke", headers=gov(), json={})).status_code == 400
    assert (await raw_client.post("/api/menu/telegram/chats/777001/revoke", headers=gov(),
                                  json={"confirm": "revoke"})).status_code == 200
    assert (await raw_client.post("/api/menu/telegram/chats/777001/revoke", headers=gov(),
                                  json={"confirm": "revoke"})).status_code == 404
    with patch("hmbi.telegram._reply", AsyncMock()):
        await telegram.process_telegram_message(_msg("again"))
    async with get_session() as s:
        assert [(c.state, c.concerns) for c in await telegram.chats(s)] == [("waiting", None)]


async def test_a_chat_nobody_it_concerns_has_opened_hmbi_for_falls_back_to_the_approver_then_an_admin():
    async with get_session() as s:
        chat = TelegramChat(chat_id="1", name="F", state="approved", concerns=["nobody-yet"], approved_by="test")
        assert (await telegram.owner_for(s, chat)).username == "test"          # the approving admin
        chat.approved_by = "also-nobody"
        assert (await telegram.owner_for(s, chat)).role == "admin"             # else the first admin


async def test_the_menu_with_a_household_still_passes_the_kit(raw_client):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor" / "hmkit" / "tools"))
    import hmcontract as hc
    runtime.use({}, household=[{"handle": "mum", "display": "Mum"}, {"handle": "kid", "display": ""}])
    body = (await raw_client.get("/api/menu", headers=gov())).json()
    assert hc.app_menu_errors(body) == []
    assert "mum" in str(body) and "Mum" in str(body)


async def test_the_approval_form_offers_the_household_and_an_old_hmc_none():
    runtime.use({}, household=[])
    from hmbi.api.menu import _concerns_input
    assert _concerns_input() == []
    runtime.use({}, household=[{"handle": "mum", "display": "Mum"}])
    [inp] = _concerns_input()
    assert inp["type"] == "set" and inp["choices"] == ["mum"] and inp["choices_labels"] == {"mum": "Mum"}


# --- the per-person links of before become household chats ---------------------------------------

def _v14(tmp_path, monkeypatch):
    db = str(tmp_path / "old.db")
    monkeypatch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:14])
    monkeypatch.setattr(migrations, "LATEST", 14)
    migrations.migrate(db)
    monkeypatch.undo()
    return db


def test_each_old_link_becomes_an_approved_chat_concerning_that_person(tmp_path, monkeypatch):
    db = _v14(tmp_path, monkeypatch)
    c = sqlite3.connect(db)
    for name, sub, chat in (("mum", "mum", "4001"), ("dad", None, "4002"), ("kim", "kim", None)):
        c.execute("INSERT INTO users (username, display_name, role, language, telegram_chat_id, hmc_sub, "
                  "created_at, updated_at) VALUES (?, ?, 'user', 'en', ?, ?, datetime('now'), datetime('now'))",
                  (name, name.title(), chat, sub))
    c.execute("INSERT INTO telegram_link_codes (code_hash, user_id, expires_at) "
              "VALUES ('x', 1, datetime('now', '+1 hour'))")
    c.commit()
    c.close()
    assert migrations.migrate(db) == 14
    c = sqlite3.connect(db)
    rows = c.execute("SELECT chat_id, name, state, concerns, approved_by FROM telegram_chats ORDER BY id").fetchall()
    assert [(r[0], r[1], r[2], json.loads(r[3]), r[4]) for r in rows] == [
        ("4001", "Mum", "approved", ["mum"], "mum"),
        ("4002", "Dad", "approved", ["dad"], "dad")]       # no HMC handle yet: the account name stands in
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"plugin_values", "telegram_chats"} <= tables and "telegram_link_codes" not in tables
    # the old column is left as it was, unread
    assert c.execute("SELECT count(*) FROM users WHERE telegram_chat_id IS NOT NULL").fetchone()[0] == 2
    assert c.execute("PRAGMA user_version").fetchone()[0] == migrations.LATEST
    c.close()


async def test_no_account_page_route_links_a_chat(client):
    for method, path in (("GET", "/api/telegram/link"), ("POST", "/api/telegram/link"),
                         ("DELETE", "/api/telegram/link")):
        assert (await client.request(method, path)).status_code in (404, 405), (method, path)
