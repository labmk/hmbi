"""The app's menu: hmbi's administration, drawn by HMC (contract 2.2, HMC#557; Plugins 2.12).

Under managed only hmbi keeps its working screens and Account (the language), nothing else. What
the Administration page showed and did is here as `hm-menu/1` nodes HMC draws in Settings › Apps ›
hmbi: the status, the Plugins, the people with their folder names. HMC's own settings (the theme,
the home, the policy) are its `configuration` node and are not repeated here.

Plugins (contract 2.12, hmkit blocks/plugins.md) is one top-level group with `place: plugins`, which
HMC draws in hmbi's own card under that caption: Telegram (the bot's facts, its token with an off
switch, its chats to approve), Sources (what hmbi reads from), Exposures (what it serves out, and in
which formats) and the source drop-ins. A plugin belongs to the household, set up once by the admin:
the bot token is the app's own sealed value (hmbi/pluginvalues.py), and a chat names whom it concerns
and is approved here, never linked in Account. A person still connects their own source in hmbi's
Account (decision D1); Sources lists each one and who connected it, for the household.

Every route takes the governor's token only (hmbi/auth.py `governor`): HMC has already decided that
the person may act and names them in `X-HM-Actor`, which goes into the log and is never authority.
Reason: an admin page inside the app was a second door into the household's
controls."""

import logging
import os
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import hmbi.runtime as runtime
from hmbi import mount, pluginvalues, policy, telegram
from hmbi.auth import DISPLAY_KEY_ENV, governor
from hmbi.config import settings
from hmbi.database import db_dependency
from hmbi.folder_watch import folder_slug
from hmbi.models import SourceConfig, User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/menu", tags=["menu"], dependencies=[Depends(governor)])

def _t(en: str, de: str, ru: str) -> dict:
    return {"en": en, "de": de, "ru": ru}


def _node(i: str, title: dict, kind: str, **k) -> dict:
    return {"id": i, "title": title, "kind": kind, **k}


def _sources():
    from hmbi import sources
    return list(sources.registry().values())


def _connect(src) -> dict:
    name = src.name or {}
    return {"en": f"Connect {name.get('en', src.id)}", "de": f"{name.get('de') or name.get('en', src.id)} verbinden",
            "ru": f"Подключить: {name.get('ru') or name.get('en', src.id)}"}


def _field(f: dict) -> dict:
    """A descriptor setting as an action form field (contract §13: string, url, secret, bool)."""
    en = lambda v: v.get("en") if isinstance(v, dict) else v     # a form field's words are one string
    out = {"key": f["key"], "type": f["type"], "label": en(f.get("label")) or f["key"]}
    if f.get("help"):
        out["help"] = en(f["help"])
    if "default" in f and f["type"] != "secret":
        out["default"] = f["default"]
    return out


def _connection_actions() -> list[dict]:
    """What a connection's row offers (no connection could be changed or
    removed from HMC). Change is one action per source, its fields empty, since a client prefills
    no more than one inline field: what is left empty is kept, and a secret is never shown."""
    c = "api/menu/sources/connections/{id}"
    keep = "Empty keeps what is stored."
    change = [{"id": f"change-{src.id}", "label": _t("Change", "Ändern", "Изменить"), "method": "POST",
               "path": f"{c}/change", "form": [
                   {**{k: v for k, v in _field(f).items() if k != "default"},
                    "help": " ".join(x for x in (_field(f).get("help"), keep) if x)}
                   for f in src.settings]}
              for src in _sources() if src.settings]
    return [
        {"id": "sync", "label": _t("Read now", "Jetzt lesen", "Прочитать сейчас"), "method": "POST",
         "path": f"{c}/sync"},
        *change,
        {"id": "pause", "label": _t("Pause", "Anhalten", "Приостановить"), "method": "POST",
         "path": f"{c}/pause"},
        {"id": "resume", "label": _t("Resume", "Fortsetzen", "Возобновить"), "method": "POST",
         "path": f"{c}/resume"},
        {"id": "remove", "label": _t("Remove", "Entfernen", "Удалить"), "method": "POST",
         "path": f"{c}/remove", "confirm": {"word": "remove", "label": _t(
             "The connection and what it brought in go. Items a person changed stay.",
             "Die Verbindung und was sie gebracht hat, gehen. Von Hand geänderte Einträge bleiben.",
             "Подключение и то, что оно принесло, удаляются. Изменённые вручную записи остаются.")}},
    ]


def _household() -> tuple[list[str], dict[str, str]]:
    """The household's handles and their names, for the `set` input that says whom a chat concerns."""
    handles = [h["handle"] for h in runtime.household() if h.get("handle")]
    return handles, {h: h_display for h in handles if (h_display := runtime.display(h))}


def _concerns_input() -> list[dict]:
    """The input saying whom a chat concerns: a `set` of the household. Everyone is the default;
    no household yet, no input, and the chat concerns whoever HMC lists once it does."""
    handles, names = _household()
    if not handles:
        return []
    return [{"key": "concerns", "type": "set", "label": "Whom it concerns", "choices": handles,
             "choices_labels": names, "default": handles,
             "help": "Nobody ticked is everyone in the household. What the chat sends is filed under the "
                     "first of them who has opened hmbi, and its reminders go to the chat."}]


def menu() -> dict:
    """`GET <menu>`: the nodes, with hmbi's own ids and routes (HMC prefixes and rewrites both)."""
    f = lambda key, label: {"key": key, "label": label}
    chat_form = _concerns_input()
    p = "api/menu/telegram"
    return {"children": [
        _node("status", _t("Status", "Status", "Состояние"), "facts", read="api/menu/status",
              place="status", fields=[
            f("version", _t("Version", "Version", "Версия")),
            f("people", _t("People", "Personen", "Люди")),
            f("telegram_chats", _t("Telegram chats approved", "Telegram-Chats freigegeben",
                                   "Чаты Telegram одобрены")),
            f("folder_owner", _t("Watched folder", "Überwachter Ordner", "Отслеживаемая папка")),
        ]),
        # The household's plugins, drawn by HMC in hmbi's own card (contract 2.12).
        _node("plugins", _t("Plugins", "Plugins", "Плагины"), "group", place="plugins", children=[
            _node("plugins/telegram", _t("Telegram", "Telegram", "Telegram"), "group", children=[
                _node("plugins/telegram/state", _t("Bot", "Bot", "Бот"), "facts", read=p, fields=[
                    f("bot", _t("Bot", "Bot", "Бот")), f("state", _t("State", "Zustand", "Состояние")),
                    f("chats", _t("Chats", "Chats", "Чаты"))],
                      commands=[{"id": "check", "label": _t("Check the token", "Token prüfen", "Проверить токен"),
                                 "method": "POST", "path": f"{p}/check"}]),
                _node("plugins/telegram/token", _t("Bot token", "Bot-Token", "Токен бота"), "form",
                      read=f"{p}/token", submit={"method": "POST", "path": f"{p}/token"}, form=[
                          {"key": "token", "type": "secret", "label": "Bot token",
                           "help": "From BotFather. Use a bot of its own: only one service may poll a bot, and a "
                                   "second one breaks the first. Leave empty to keep the token."},
                          {"key": "off", "type": "bool", "label": "Switch the bot off", "default": False,
                           "help": "It neither polls nor answers; the token is kept."}]),
                _node("plugins/telegram/chats", _t("Chats", "Chats", "Чаты"), "resource", list=f"{p}/chats",
                      actions=[
                          {"id": "approve", "label": _t("Approve", "Freigeben", "Одобрить"), "method": "POST",
                           "path": f"{p}/chats/{{id}}/approve", "form": chat_form},
                          {"id": "concerns", "label": _t("Whom it concerns", "Wen es betrifft", "О ком"),
                           "method": "POST", "path": f"{p}/chats/{{id}}/concerns", "form": chat_form},
                          {"id": "revoke", "label": _t("Revoke", "Widerrufen", "Отозвать"), "method": "POST",
                           "path": f"{p}/chats/{{id}}/revoke",
                           "confirm": {"word": "revoke", "label": _t(
                               "The chat is forgotten and what it filed stays. It waits again if it writes again.",
                               "Der Chat wird vergessen, was er abgelegt hat, bleibt. Er wartet wieder, wenn er schreibt.",
                               "Чат забыт, то, что он добавил, остаётся. Он снова ждёт, если напишет.")}}])]),
            # A group: the connections, then one form per source that connects it for the admin who
            # fills it in ("I cannot enter calendar ... plugin details" from
            # HMC). The person is X-HM-Actor; their own login, as in Account (decision D1).
            _node("plugins/sources", _t("Sources", "Quellen", "Источники"), "group", children=[
                _node("plugins/sources/connections", _t("Connections", "Verbindungen", "Подключения"),
                      "resource", list="api/menu/sources", actions=_connection_actions()),
                *[_node(f"plugins/sources/connect-{src.id}", _connect(src), "form",
                        submit={"method": "PUT", "path": f"api/menu/sources/{src.id}/mine"},
                        form=[_field(f) for f in src.settings])
                  for src in _sources()]]),
            _node("plugins/exposures", _t("Exposures", "Freigaben", "Выдача"), "resource",
                  list="api/menu/exposures"),
            _node("plugins/dropins", _t("Source drop-ins", "Quellen-Erweiterungen", "Подключаемые источники"),
                  "resource", list="api/menu/dropins"),
        ]),
        # `folder` is the subfolder of the watched folder whose files are that person's.
        _node("people", _t("People", "Personen", "Люди"), "resource", list="api/menu/people"),
    ]}


@router.get("")
async def get_menu():
    return menu()


@router.get("/status")
async def status(session: AsyncSession = Depends(db_dependency)):
    users = (await session.execute(select(User))).scalars().all()
    owner = policy.get("folder_owner")
    who = next((u.display_name or u.username for u in users
                if owner and (u.hmc_sub or "").lower() == owner.lower()), None)
    return {"values": {
        "version": settings.version,
        "people": str(len(users)),
        "telegram_chats": str(len(await _approved(session))),
        # A handle with no row yet is shown as is: nobody has opened hmbi under it.
        "folder_owner": who or owner or "nobody",
    }}


async def _approved(session) -> list:
    return [c for c in await telegram.chats(session) if c.state == "approved"]


@router.get("/people")
async def people(session: AsyncSession = Depends(db_dependency)):
    users = (await session.execute(select(User).order_by(User.id))).scalars().all()
    return {"items": [{"id": str(u.id), "title": u.display_name or u.username, "facts": {
        "handle": u.hmc_sub or "not signed in since 2.0.0",
        "folder": folder_slug(u),
        "role": u.role,
        "language": u.language or "en",
        "telegram": f"{n} chat(s)" if (n := len(await telegram.chats_concerning(session, u))) else "none",
    }} for u in users]}


@router.get("/dropins")
async def dropins():
    from hmbi import sources
    inv = sources.dropin_inventory()
    items = [{"id": d["id"], "title": (d["name"] or {}).get("en") or d["id"], "facts": {
        "status": d["status"], "hosts": ", ".join(d["hosts"]) or "none",
    }} for d in inv["dropins"]]
    if inv["root_error"]:
        items.insert(0, {"id": "-", "title": "The drop-in folder could not be read", "facts": {}})
    return {"items": items}


def _names(handles) -> str:
    shown = {h.get("handle"): h.get("display") or h.get("handle") for h in runtime.household()}
    return ", ".join(shown.get(h, h) for h in handles or []) or "nobody"


@router.get("/sources")
async def source_list(request: Request, session: AsyncSession = Depends(db_dependency)):
    """One row per connection a person made: the source, whose, its state, whom it concerns, the
    server's host. Credentials never, nor a feed's path: a person's login is theirs (decision D1),
    so Change is offered on the asker's own connection only."""
    from hmbi import sources
    configs = (await session.execute(select(SourceConfig).order_by(SourceConfig.id))).scalars().all()
    users = {u.id: u for u in (await session.execute(select(User))).scalars().all()}
    actor = _actor(request)
    items = []
    for c in configs:
        src = sources.for_config(c)
        if src is None or (c.settings or {}).get(sources.REMOVED):
            continue
        u = users.get(c.owner_id)
        who = (u.display_name or u.username) if u else "?"
        state = "paused" if not c.sync_enabled else c.last_sync_status or "not yet read"
        facts = {"state": state,
                 "last read": c.last_sync.strftime("%Y-%m-%d %H:%M UTC") if c.last_sync else "never",
                 "concerns": _names(c.concerns)}
        url = next((((c.settings or {}).get(f["key"]) or "") for f in src.settings if f["type"] == "url"), "")
        if url:
            facts["server"] = urlsplit(url).netloc
        own = bool(u and actor and actor in (u.hmc_sub, u.username))
        offers = ["sync", *([f"change-{src.id}"] if own and src.settings else []),
                  "pause" if c.sync_enabled else "resume", "remove"]
        item = {"id": str(c.id), "title": f"{(src.name or {}).get('en') or src.id} · {who}",
                "facts": facts, "actions": offers}
        if c.sync_enabled and c.last_sync_status == "error" and c.last_sync_error:
            item["note"] = c.last_sync_error[:300]
        items.append(item)
    return {"items": items}


async def _connection(session, cid: str) -> SourceConfig | None:
    return await session.get(SourceConfig, int(cid)) if cid.isdigit() else None


def _read_line(r: dict) -> str:
    return "Read." if r.get("ok") else f"Reading failed: {r.get('error') or 'see the row'}"


@router.post("/sources/connections/{cid}/sync")
async def connection_sync(cid: str, session: AsyncSession = Depends(db_dependency)):
    from hmbi import sources
    sc = await _connection(session, cid)
    if sc is None:
        return _fail("No such connection", 404)
    return {"ok": True, "message": _read_line(await sources.sync(session, sc))}


@router.post("/sources/connections/{cid}/change")
async def connection_change(cid: str, request: Request, body: dict = Body(...),
                            session: AsyncSession = Depends(db_dependency)):
    """The owner's own settings, as Account saves them; empty keeps the stored value. Read at once,
    so the answer says whether the new values work."""
    from hmbi import sources
    from hmbi.api.sources import _values
    sc = await _connection(session, cid)
    src = sources.for_config(sc) if sc else None
    if src is None:
        return _fail("No such connection", 404)
    owner = await session.get(User, sc.owner_id)
    actor = _actor(request)
    if not (owner and actor and actor in (owner.hmc_sub, owner.username)):
        return _fail("Only the person whose login it is changes it", 403)
    known = {f["key"] for f in src.settings}
    body = {k: v for k, v in body.items() if k in known and not (v == "" or v is None)}
    try:
        sc.settings = await _values(src, body, sc.settings or {})
    except HTTPException as e:
        return _fail(str(e.detail), 422)
    await session.commit()
    return {"ok": True, "message": "Saved. " + _read_line(await sources.sync(session, sc))}


async def _pause(session, cid: str, on: bool):
    sc = await _connection(session, cid)
    if sc is None:
        return _fail("No such connection", 404)
    sc.sync_enabled = on
    await session.commit()
    return {"ok": True, "message": "Resumed: read on its next turn." if on else "Paused: not read until resumed."}


@router.post("/sources/connections/{cid}/pause")
async def connection_pause(cid: str, session: AsyncSession = Depends(db_dependency)):
    return await _pause(session, cid, False)


@router.post("/sources/connections/{cid}/resume")
async def connection_resume(cid: str, session: AsyncSession = Depends(db_dependency)):
    return await _pause(session, cid, True)


@router.post("/sources/connections/{cid}/remove")
async def connection_remove(cid: str, session: AsyncSession = Depends(db_dependency)):
    from hmbi import sources
    sc = await _connection(session, cid)
    src = sources.for_config(sc) if sc else None
    if src is None:
        return _fail("No such connection", 404)
    await sources.remove(session, src, sc)
    await session.commit()
    return {"ok": True, "message": "Removed."}


def _display_keys() -> str:
    """Who holds a display key, and how many: the pod secrets' NAMES (hmbi/auth.py), never a value."""
    counts: dict[str, int] = {}
    for name, value in os.environ.items():
        if name.startswith(DISPLAY_KEY_ENV) and value:
            h = name[len(DISPLAY_KEY_ENV):].split("__", 1)[0].lower()
            counts[h] = counts.get(h, 0) + 1
    return ", ".join(f"{h} ({n})" if n > 1 else h for h, n in sorted(counts.items())) or "none"


@router.get("/exposures")
async def exposures(session: AsyncSession = Depends(db_dependency)):
    """What hmbi serves out: the address, the format and the credential of each."""
    from hmbi.export import DAY_SPANS, PALETTES, VIEWS
    base = (mount.BASE or "").rstrip("/")
    # One link per wall view, each opening the picture with the admin's own HMC sign-in (no key):
    # the operator could read the views but not open one to test it (2026-12-07). HMC draws a
    # path fact as a link (HMC 4.05.0).
    walls = [{"id": f"wall-{v}", "title": f"Wall display: {v}", "facts": {
        "screen": f"{base}/api/export/png?view={v}&width=1280&height=800",
        "e-paper": f"{base}/api/export/png?view={v}&width=800&height=480&palette=bwr"}} for v in VIEWS]
    return {"items": [
        {"id": "png", "title": "Wall display picture", "facts": {
            "address": f"{base}/api/export/png", "format": "PNG",
            "views": ", ".join(VIEWS), "palettes": ", ".join(PALETTES),
            "days": ", ".join(map(str, DAY_SPANS)) + " (view days)",
            "size": "320 to 3840 wide, 240 to 2160 high",
            "credential": f"a display key (?key=), LAN only; secret {DISPLAY_KEY_ENV}<HANDLE>",
            "display keys": _display_keys()}},
        {"id": "png-info", "title": "Wall display change check", "facts": {
            "address": f"{base}/api/export/png/info", "format": "JSON digest",
            "credential": "as the picture", "use": "a display redraws only when the digest moves"}},
        {"id": "ics", "title": "Calendar file", "facts": {
            "address": f"{base}/api/ical/export", "format": "iCalendar (.ics), events and open tasks",
            "credential": "signed in through HMC; each person downloads their own"}},
        {"id": "telegram", "title": "Telegram bot", "facts": {
            "sends": "reminders", "takes": "quick capture",
            "credential": "the bot token, in Plugins, Telegram",
            "chats": str(len(await _approved(session)))}},
    ] + walls}


@router.put("/sources/{sid}/mine")
async def connect_mine(sid: str, request: Request, body: dict = Body(...),
                       session: AsyncSession = Depends(db_dependency)):
    """Connect a source for the person HMC names in X-HM-Actor, as Account does for them: their
    login, their connection. HMC has decided they may act; hmbi only finds who they are."""
    from hmbi.api.sources import put_config
    actor = request.headers.get("x-hm-actor", "")[:255]
    user = (await session.execute(select(User).where(
        (User.hmc_sub == actor) | (User.username == actor)))).scalars().first() if actor else None
    if user is None:
        return JSONResponse({"error": "Open hmbi once, then connect the source here"}, status_code=400)
    body = {k: v for k, v in body.items() if not (v == "" or v is None)}
    await put_config(sid, body, session, user)
    return {"ok": True, "message": "Connected"}


def _fail(message: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status_code)


def _actor(request: Request) -> str:
    return request.headers.get("x-hm-actor", "")[:255]


async def _bot_name(session, token: str | None) -> str | None:
    """The @name kept for exactly this token (hmbi/telegram.py note_bot), else None."""
    kept = await pluginvalues.get(session, pluginvalues.BOT)
    fp, _, name = (kept or "").partition(":")
    return name if token and name and fp == telegram.fingerprint(token) else None


@router.get("/telegram")
async def telegram_state(session: AsyncSession = Depends(db_dependency)):
    """The bot's @name, its state in words and its chats. Never the token."""
    token = await telegram.bot_token()
    if telegram.bot_disabled() or await pluginvalues.get(session, pluginvalues.OFF) == "1":
        state = "switched off"
    elif await pluginvalues.unreadable(session, pluginvalues.TOKEN):
        state = "the stored token cannot be read (SECRET_KEY changed): enter it again"
    elif not token:
        state = "no token yet"
    else:
        state = "on: the poller takes what the chats send"
    name = await _bot_name(session, token)
    rows = await telegram.chats(session)
    n = lambda st: sum(c.state == st for c in rows)
    return {"values": {"bot": f"@{name}" if name else "not seen yet" if token else "none", "state": state,
                       "chats": f"{n('approved')} approved, {n('waiting')} waiting"}}


@router.post("/telegram/check")
async def telegram_check(request: Request, session: AsyncSession = Depends(db_dependency)):
    """Ask Telegram who the stored token belongs to."""
    logger.info("telegram token checked by %s", _actor(request)[:64] or "?")
    token = await telegram.bot_token()
    if not token:
        return _fail("No Telegram bot token configured")
    name = await telegram.check_token(token)
    if name is None:
        return _fail("Invalid Telegram bot token")
    await telegram.note_bot(token, name)
    return {"ok": True, "message": f"Token valid: @{name}" if name else "Token valid"}


@router.get("/telegram/token")
async def telegram_token_values(session: AsyncSession = Depends(db_dependency)):
    """The token form's initial values: the off switch only. A secret never has one."""
    return {"values": {"off": await pluginvalues.get(session, pluginvalues.OFF) == "1"}}


@router.post("/telegram/token")
async def telegram_token(request: Request, body: dict = Body(...),
                         session: AsyncSession = Depends(db_dependency)):
    """The bot token (sealed, write-only: an empty one keeps the stored token) and the off switch,
    which keeps it. A token Telegram does not answer for is refused here, where it is typed, not by
    a poller that fails every five seconds."""
    token = str(body.get("token") or "").strip()
    if token:
        if not re.fullmatch(r"\d+:[\w-]{30,}", token):
            return _fail("That is not a bot token: it looks like 123456789:AA... from BotFather")
        name = await telegram.check_token(token)
        if name is None:
            return _fail("Telegram does not accept that token")
        await pluginvalues.put_secret(session, pluginvalues.TOKEN, token)
        await telegram.note_bot(token, name)
        logger.info("telegram token stored by %s", _actor(request)[:64] or "?")
    if body.get("off") is True:
        await pluginvalues.put(session, pluginvalues.OFF, "1")
    elif "off" in body:
        await pluginvalues.drop(session, pluginvalues.OFF)
    await telegram.restart_poller()      # a no-op beside a poller container, which looks at the database
    return {"ok": True, "message": "Saved." + (" The bot is off." if body.get("off") is True else "")}


@router.get("/telegram/chats")
async def telegram_chats(session: AsyncSession = Depends(db_dependency)):
    """Every chat that wrote: a waiting one offers Approve and Revoke, an approved one Whom it
    concerns and Revoke. The name is what Telegram calls the sender; the chat's number is never shown."""
    return {"items": [{"id": c.chat_id, "title": c.name or "Telegram chat",
                       "facts": {"state": c.state,
                                 **({"concerns": _names(c.concerns)} if c.state == "approved" else {})},
                       "actions": ["approve", "revoke"] if c.state == "waiting" else ["concerns", "revoke"]}
                      for c in await telegram.chats(session)]}


@router.post("/telegram/chats/{cid}/{what}")
async def telegram_chat(cid: str, what: str, request: Request, body: dict = Body(default={}),
                        session: AsyncSession = Depends(db_dependency)):
    if what in ("approve", "concerns"):
        picked = body.get("concerns")
        if picked is not None and not isinstance(picked, list):
            return _fail("concerns: a list of handles", 422)
        if not await telegram.approve(session, cid, _actor(request),
                                      runtime.household_concerns([str(c) for c in picked or []])):
            return _fail("No such chat", 404)
        return {"ok": True, "message": "Approved: what it sends is filed." if what == "approve" else "Saved."}
    if what != "revoke":
        return _fail("No such action", 404)
    if body.get("confirm") != "revoke":
        return _fail("Type revoke to revoke the chat")
    if not await telegram.revoke(session, cid):
        return _fail("No such chat", 404)
    return {"ok": True, "message": "Chat revoked. What it filed stays."}


@router.get("/attention")
async def attention(session: AsyncSession = Depends(db_dependency)):
    """Contract 2.14: each chat that wrote and waits for an admin's approval, done in Plugins,
    Telegram, Chats. MAX_WAITING keeps the list under the contract's 100. Never a chat number."""
    return {"items": [{"id": f"chat:{c.id}",
                       "text": f"Telegram chat {c.name or 'unnamed'} wrote and waits for approval."[:200],
                       "node": "plugins/telegram/chats"}
                      for c in await telegram.chats(session) if c.state == "waiting"]}
