"""The app's menu (contract 2.2, HMC#557, hmbi/api/menu.py): what the Administration page showed,
drawn by HMC. The governor's token only; a person, admin or not, is refused, and the old admin
routes are gone. Accounts are HMC's (hmbi#109), so nothing creates, renames, resets or disables a
person."""

import sys
from pathlib import Path

import pytest

from tests import hmc
from tests.conftest import client_as

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor" / "hmkit" / "tools"))
import hmcontract as hc  # noqa: E402

READS = ("/api/menu", "/api/menu/status", "/api/menu/people", "/api/menu/dropins",
         "/api/menu/sources", "/api/menu/exposures", "/api/menu/telegram", "/api/menu/telegram/token",
         "/api/menu/telegram/chats", "/api/menu/attention")


def gov() -> dict:
    return {"Authorization": "Bearer " + hmc.token("hmc", None)}


@pytest.mark.asyncio
async def test_the_document_declares_the_menu_and_it_passes_the_kit(raw_client):
    doc = (await raw_client.get("/.well-known/hm-app.json")).json()
    assert doc["contract"] == "2.29" and doc["menu"] == "api/menu"
    body = (await raw_client.get("/api/menu", headers=gov())).json()
    assert hc.app_menu_errors(body) == []
    ids = [n["id"] for n in body["children"]]
    assert ids == ["status", "plugins", "people"]
    # Contract 2.12: the household's plugins are ONE top-level group, which HMC draws in the app's own
    # card under Plugins; nothing else says `place: plugins`, here or in the settings.
    assert [n["id"] for n in body["children"] if n.get("place") == "plugins"] == ["plugins"]
    group = next(n for n in body["children"] if n["id"] == "plugins")
    assert group["kind"] == "group"
    assert [n["id"] for n in group["children"]] == [
        "plugins/telegram", "plugins/sources", "plugins/exposures", "plugins/dropins"]
    # Contract 2.2: the Status node goes to HMC's Status section; no node here is a diagnostics one.
    assert {n["id"] for n in body["children"] if n.get("place") == "status"} == {"status"}
    assert not [n for n in body["children"] if n.get("place") in ("observability", "app")]
    assert not [s for s in doc["settings"] if s.get("place") == "plugins"]
    assert doc["attention"] == "api/menu/attention"


@pytest.mark.asyncio
async def test_telegram_is_facts_a_write_only_token_form_and_chats(raw_client):
    body = (await raw_client.get("/api/menu", headers=gov())).json()
    group = next(n for n in body["children"] if n["id"] == "plugins")
    tg = next(n for n in group["children"] if n["id"] == "plugins/telegram")
    kids = {n["id"]: n for n in tg["children"]}
    assert [(i, n["kind"]) for i, n in kids.items()] == [
        ("plugins/telegram/state", "facts"), ("plugins/telegram/token", "form"),
        ("plugins/telegram/chats", "resource")]
    form = kids["plugins/telegram/token"]
    assert {f["key"]: f["type"] for f in form["form"]} == {"token": "secret", "off": "bool"}
    assert form["read"] == "api/menu/telegram/token"
    assert [a["id"] for a in kids["plugins/telegram/chats"]["actions"]] == ["approve", "concerns", "revoke"]
    assert "chats" in [f["key"] for f in kids["plugins/telegram/state"]["fields"]]
    # a node's own routes are all declared by the menu and none is a settings route
    assert "telegram-test" not in str(body)


@pytest.mark.asyncio
async def test_sources_list_every_connection_and_whom_it_concerns_never_a_login(raw_client, monkeypatch):
    import hmbi.netguard as ng
    from hmbi import runtime

    async def _public(host, port):
        return "185.67.36.1"
    monkeypatch.setattr(ng, "_resolve_public", _public)  # no DNS in the test
    runtime.use({}, household=[{"handle": "test", "display": "Tess", "sign_in": True},
                               {"handle": "kid", "display": "Kim", "sign_in": False}])
    try:
        me = client_as("test", "admin")
        assert (await me.put("/api/sources/ics_feed/config", json={
            "url": "https://school.example/secret-feed.ics", "concerns": ["test", "kid"]})).status_code == 200
        items = (await raw_client.get("/api/menu/sources", headers=gov())).json()["items"]
        feed = next(i for i in items if i["title"].startswith("Calendar feed"))
        assert feed["facts"]["concerns"] == "Tess, Kim" and feed["facts"]["server"] == "school.example"
        assert "secret-feed" not in str(items)
    finally:
        runtime.use({})
        await me.delete("/api/sources/ics_feed/config")


@pytest.mark.asyncio
async def test_exposures_name_the_formats_and_the_key_holders_never_a_key(raw_client, monkeypatch):
    monkeypatch.setenv("HMBI_DISPLAY_KEY_TEST", "display-key-not-real-1")
    monkeypatch.setenv("HMBI_DISPLAY_KEY_TEST__KITCHEN", "display-key-not-real-2")
    res = await raw_client.get("/api/menu/exposures", headers=gov())
    items = {i["id"]: i["facts"] for i in res.json()["items"]}
    assert {"png", "png-info", "ics", "telegram"} <= set(items)
    # one link per wall view ("I need links to test"); HMC draws a path as a link
    from hmbi.export import VIEWS
    assert {f"wall-{v}" for v in VIEWS} <= set(items)
    assert items["wall-month"]["screen"].endswith("/api/export/png?view=month&width=1280&height=800")
    assert "palette=bwr" in items["wall-month"]["e-paper"] and "key=" not in str(items["wall-month"])
    assert "month" in items["png"]["views"] and items["png"]["format"] == "PNG"
    assert items["png"]["display keys"] == "test (2)"
    assert "not-real" not in res.text


@pytest.mark.asyncio
async def test_only_the_governor_opens_the_menu(raw_client):
    admin, user = client_as("test", "admin"), client_as("plainmenu", "user")
    for path in READS:
        assert (await raw_client.get(path)).status_code == 401, path
        assert (await admin.get(path)).status_code == 403, path
        assert (await user.get(path)).status_code == 403, path
        assert (await raw_client.get(path, headers=gov())).status_code == 200, path
    for path in ("/api/menu/telegram/check", "/api/menu/telegram/token", "/api/menu/telegram/chats/1/revoke"):
        assert (await admin.post(path, json={})).status_code == 403, path


@pytest.mark.asyncio
async def test_people_carry_their_folder_and_status_never_a_key(raw_client):
    from hmbi import pluginvalues
    from hmbi.database import get_session
    async with get_session() as s:
        await pluginvalues.put_secret(s, pluginvalues.TOKEN, "123456789:AAnot-a-real-token-synthetic-00000")
    try:
        items = (await raw_client.get("/api/menu/people", headers=gov())).json()["items"]
        me = next(i for i in items if i["facts"]["handle"] == "test")
        assert me["facts"]["folder"] == "test" and me["facts"]["role"] == "admin"
        res = await raw_client.get("/api/menu/status", headers=gov())
        assert res.json()["values"]["telegram_chats"] == "0" and "AAnot" not in res.text
    finally:
        async with get_session() as s:
            await pluginvalues.drop(s, pluginvalues.TOKEN)


@pytest.mark.asyncio
async def test_the_telegram_check_without_a_token_is_an_error(raw_client):
    res = await raw_client.post("/api/menu/telegram/check", json={}, headers={**gov(), "X-HM-Actor": "test"})
    assert res.status_code == 400 and res.json() == {"error": "No Telegram bot token configured"}


@pytest.mark.asyncio
async def test_no_admin_route_is_left(client):
    for method, path in (("GET", "/api/admin/users"), ("GET", "/api/admin/settings"),
                         ("GET", "/api/admin/policy"), ("GET", "/api/admin/source-dropins"),
                         ("GET", "/api/admin/llm-status"), ("POST", "/api/settings/credentials/test-telegram"),
                         ("POST", "/api/telegram/test-reminder"), ("POST", "/api/admin/users"),
                         ("PUT", "/api/admin/users/1/username")):
        res = await client.request(method, path, json={})
        assert res.status_code in (404, 405), (method, path)


@pytest.mark.asyncio
async def test_an_admin_connects_a_source_from_hmc(raw_client, monkeypatch):
    """calendar details could not be entered from HMC. Sources is a group: the
    connections, then a form per source that connects it for the person HMC names (X-HM-Actor)."""
    import hmbi.netguard as ng

    async def _public(host, port):
        return "185.67.36.1"
    monkeypatch.setattr(ng, "_resolve_public", _public)
    body = (await raw_client.get("/api/menu", headers=gov())).json()
    plugins = next(n for n in body["children"] if n["id"] == "plugins")
    src = next(n for n in plugins["children"] if n["id"] == "plugins/sources")
    kids = {n["id"]: n for n in src["children"]}
    assert src["kind"] == "group" and kids["plugins/sources/connections"]["kind"] == "resource"
    form = kids["plugins/sources/connect-ics_feed"]
    assert form["submit"] == {"method": "PUT", "path": "api/menu/sources/ics_feed/mine"}
    assert [f["key"] for f in form["form"]] == ["url"]
    me = client_as("test", "admin")
    await me.get("/api/sources")   # the person exists once they have used hmbi
    try:
        r = await raw_client.put("/api/menu/sources/ics_feed/mine", headers={**gov(), "X-HM-Actor": "test"},
                                 json={"url": "https://school.example/feed.ics"})
        assert r.status_code == 200, r.text
        mine = (await me.get("/api/sources")).json()["sources"]
        assert next(s for s in mine if s["source"]["id"] == "ics_feed")["configured"] is True
        r = await raw_client.put("/api/menu/sources/ics_feed/mine", headers={**gov(), "X-HM-Actor": "nobody"},
                                 json={"url": "https://school.example/feed.ics"})
        assert r.status_code == 400
    finally:
        await me.delete("/api/sources/ics_feed/config")


@pytest.mark.asyncio
async def test_a_connection_is_read_changed_paused_and_removed_from_hmc(raw_client, monkeypatch):
    """no connection could be changed or removed on the Sources page. Each
    connection is a row; Change is its owner's only, and empty keeps what is stored."""
    import hmbi.netguard as ng
    from hmbi import sources

    async def _public(host, port):
        return "185.67.36.1"
    monkeypatch.setattr(ng, "_resolve_public", _public)

    async def _sync(session, sc):
        return {"ok": False, "error": "this address is not a CalDAV server (HTTP 405)"}
    monkeypatch.setattr(sources, "sync", _sync)
    me = client_as("test", "admin")
    assert (await me.put("/api/sources/caldav/config", json={
        "url": "https://posteo.de/", "username": "u@example.org", "password": "sekrit"})).status_code == 200
    try:
        body = (await raw_client.get("/api/menu", headers=gov())).json()
        plugins = next(n for n in body["children"] if n["id"] == "plugins")
        src = next(n for n in plugins["children"] if n["id"] == "plugins/sources")
        node = next(n for n in src["children"] if n["id"] == "plugins/sources/connections")
        change = next(a for a in node["actions"] if a["id"] == "change-caldav")
        assert not any("default" in f for f in change["form"])
        mine = {**gov(), "X-HM-Actor": "test"}
        row = next(i for i in (await raw_client.get("/api/menu/sources", headers=mine)).json()["items"]
                   if i["title"].startswith("CalDAV"))
        assert row["facts"]["server"] == "posteo.de" and "sekrit" not in str(row)
        assert row["actions"] == ["sync", "change-caldav", "pause", "remove"]
        other = next(i for i in (await raw_client.get("/api/menu/sources", headers={
            **gov(), "X-HM-Actor": "someone"})).json()["items"] if i["id"] == row["id"])
        assert "change-caldav" not in other["actions"]
        base = f"/api/menu/sources/connections/{row['id']}"
        r = await raw_client.post(f"{base}/sync", headers=mine)
        assert r.status_code == 200 and "not a CalDAV server" in r.json()["message"]
        r = await raw_client.post(f"{base}/change", headers={**gov(), "X-HM-Actor": "someone"},
                                  json={"url": "https://posteo.de:8443/"})
        assert r.status_code == 403
        r = await raw_client.post(f"{base}/change", headers=mine,
                                  json={"url": "https://posteo.de:8443/", "username": "", "password": ""})
        assert r.status_code == 200, r.text
        cfg = next(s for s in (await me.get("/api/sources")).json()["sources"] if s["source"]["id"] == "caldav")
        assert cfg["values"]["url"] == "https://posteo.de:8443/" and cfg["values"]["username"] == "u@example.org"
        assert cfg["values"]["password_set"] is True
        assert (await raw_client.post(f"{base}/pause", headers=mine)).status_code == 200
        row = next(i for i in (await raw_client.get("/api/menu/sources", headers=mine)).json()["items"]
                   if i["id"] == row["id"])
        assert row["facts"]["state"] == "paused" and "resume" in row["actions"]
        assert (await raw_client.post(f"{base}/remove", headers=mine)).status_code == 200
        assert not any(i["id"] == row["id"] for i in
                       (await raw_client.get("/api/menu/sources", headers=mine)).json()["items"])
        assert (await raw_client.post(f"{base}/sync", headers=mine)).status_code == 404
    finally:
        await me.delete("/api/sources/caldav/config")
