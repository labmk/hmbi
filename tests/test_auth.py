"""Identity under HMC (hmbi#109, contract 2.0): the token is the only way in, its `apps` claim
is the level, and a `users` row per person follows it."""

import time

import pytest
from sqlalchemy import select

from hmbi.auth import for_person, get_instance_owner_id, sync_people
from hmbi.database import get_session
from hmbi.models import User
from tests import hmc
from tests.conftest import client_as, make_user


async def row(sub):
    async with get_session() as session:
        return (await session.execute(select(User).where(User.hmc_sub == sub))).scalar_one_or_none()


async def test_me_requires_a_token(raw_client):
    assert (await raw_client.get("/api/auth/me")).status_code == 401


async def test_me_returns_the_profile_the_cookie_names(client):
    res = await client.get("/api/auth/me")
    assert res.status_code == 200
    me = res.json()
    assert me["email"] == "test@example.com" and me["role"] == "admin" and me["display_name"] == "Test User"
    assert me["theme"] == "auto"


async def test_the_header_works_and_wins_over_the_cookie(raw_client):
    raw_client.cookies.set("hm_access", hmc.token("cookie-person", "user"))
    res = await raw_client.get("/api/auth/me", headers={"Authorization": "Bearer " + hmc.token("header-person", "user")})
    assert res.json()["username"] == "header-person"
    assert (await raw_client.get("/api/auth/me")).json()["username"] == "cookie-person"


async def test_no_hmbi_entry_is_403_and_names_who_decides(raw_client):
    hmc.sign_in(raw_client, "no-entry", None)
    res = await raw_client.get("/api/auth/me")
    assert res.status_code == 403 and "HMC has not given you access to HMbi" in res.text
    assert await row("no-entry") is None            # no entry, no row


async def test_a_refused_session_signs_in_once_more_then_gets_the_403(raw_client):
    # hmkit#540: a token minted before the grant. The first refusal drops it and marks one retry;
    # refused again with the marker is the real 403, which clears the marker, never a loop.
    hmc.sign_in(raw_client, "late-grant", None)
    first = await raw_client.get("/api/auth/me")
    assert first.status_code == 403 and first.json()["regrant"] is True
    cookies = first.headers.get_list("set-cookie")
    assert any(c.startswith("hm_regrant=1") and "Max-Age=60" in c for c in cookies)
    assert any(c.startswith("hm_access=") and "Max-Age=0" in c for c in cookies)
    hmc.sign_in(raw_client, "late-grant", None)
    raw_client.cookies.set("hm_regrant", "1")
    second = await raw_client.get("/api/auth/me")
    assert second.status_code == 403 and "regrant" not in second.json()
    assert any(c.startswith("hm_regrant=") and "Max-Age=0" in c for c in second.headers.get_list("set-cookie"))


async def test_a_bearer_call_keeps_the_plain_403(raw_client):
    res = await raw_client.get("/api/auth/me", headers={"Authorization": "Bearer " + hmc.token("no-entry", None)})
    assert res.status_code == 403 and "regrant" not in res.json()


async def test_an_entry_for_another_app_is_no_entry(raw_client):
    raw_client.cookies.set("hm_access", hmc.token("elsewhere", None, apps={"hmtrip": "admin"}))
    assert (await raw_client.get("/api/auth/me")).status_code == 403


async def test_hmcs_own_token_is_nobody(raw_client):
    res = await raw_client.get("/api/auth/me", headers={"Authorization": "Bearer " + hmc.token("hmc", "admin")})
    assert res.status_code == 403


async def test_a_token_that_does_not_verify_is_401(raw_client):
    good = hmc.token("someone", "admin")
    head, body, sig = good.split(".")
    for bad in (good[:-4] + "AAAA", "x.y.z", head + "." + body + "." + sig[::-1], ""):
        res = await raw_client.get("/api/auth/me", headers={"Authorization": "Bearer " + bad})
        assert res.status_code == 401, bad
    now = int(time.time())
    expired = hmc.token("someone", "admin", iat=now - 2000, exp=now - 1000)
    assert (await raw_client.get("/api/auth/me", headers={"Authorization": "Bearer " + expired})).status_code == 401


async def test_the_removed_routes_are_gone(raw_client):
    for method, path in (("POST", "/api/auth/login"), ("POST", "/api/auth/onboard"), ("POST", "/api/auth/logout"),
                         ("GET", "/api/auth/status"), ("POST", "/api/auth/change-passphrase"),
                         ("POST", "/api/auth/logout-everywhere"), ("PUT", "/api/auth/me"),
                         ("GET", "/api/admin/schema"), ("GET", "/api/admin/config"),
                         ("GET", "/api/admin/hmc/users"), ("PUT", "/api/admin/theme"),
                         ("GET", "/api/settings/credentials")):
        res = await raw_client.request(method, path, json={} if method != "GET" else None)
        assert res.status_code in (404, 405), (method, path, res.status_code)


async def test_protected_routes_require_auth(raw_client):
    for path in ("/api/events", "/api/tasks", "/api/menu",
                 "/api/menu/status", "/api/caldav/config", "/api/settings/language"):
        res = await raw_client.get(path)
        assert res.status_code == 401, path


async def test_normal_user_cannot_open_the_menu():
    await make_user("family", "user")
    c = client_as("family", "user")
    assert (await c.get("/api/settings/language")).status_code == 200
    assert (await c.get("/api/menu/status")).status_code == 403


# --- the row behind a person --------------------------------------------------

async def test_the_first_request_makes_the_row():
    assert await row("newcomer") is None
    c = client_as("newcomer", "user")
    assert (await c.get("/api/auth/me")).status_code == 200
    r = await row("newcomer")
    assert r.username == "newcomer" and r.display_name == "newcomer" and r.role == "user"


async def test_role_follows_the_level_on_every_request():
    c = client_as("shifter", "admin")
    assert (await c.get("/api/auth/me")).json()["role"] == "admin"
    hmc.sign_in(c, "shifter", "user")
    assert (await c.get("/api/auth/me")).json()["role"] == "user"


async def test_an_account_named_by_the_handle_is_linked_once():
    async with get_session() as session:
        session.add(User(username="OldHand", display_name="Old Hand", role="user", email="oldhand@example.org"))
        await session.commit()
    assert await row("oldhand") is None
    assert (await client_as("oldhand", "user").get("/api/auth/me")).json()["email"] == "oldhand@example.org"
    linked = await row("oldhand")
    assert linked is not None and linked.username == "OldHand"
    async with get_session() as session:
        assert (await session.execute(select(User).where(User.username == "oldhand"))).scalar_one().id == linked.id


async def test_two_handles_that_differ_in_case_only_keep_two_names():
    async with get_session() as session:
        a = await for_person(session, "Dupe", "user")
        b = await for_person(session, "dupe", "user")
    assert a.id != b.id and a.username != b.username


async def test_handles_are_made_into_usernames():
    async with get_session() as session:
        odd = await for_person(session, "Ünï Çode!!", "user")
    assert odd.username and all(ch in "abcdefghijklmnopqrstuvwxyz0123456789._-" for ch in odd.username)


async def test_people_from_hmc_become_rows_with_their_name_and_email():
    people = [{"handle": "pat", "display": "Pat Example", "email": "pat@example.org", "level": "admin"},
              {"handle": "kim", "display": "Kim Example", "email": None, "level": "user"},
              {"handle": "", "display": "Nobody", "level": "user"},
              {"handle": "off", "display": "Off", "level": None}]
    async with get_session() as session:
        await sync_people(session, people)
        await sync_people(session, people)              # again: nothing new
    pat, kim = await row("pat"), await row("kim")
    assert (pat.display_name, pat.email, pat.role) == ("Pat Example", "pat@example.org", "admin")
    assert (kim.display_name, kim.email, kim.role) == ("Kim Example", None, "user")
    assert await row("off") is None
    async with get_session() as session:
        assert len((await session.execute(select(User).where(User.username == "pat"))).scalars().all()) == 1


async def test_an_email_another_row_holds_is_left_alone():
    await make_user("holder", "user", email="shared@example.org")
    async with get_session() as session:
        other = await for_person(session, "second", "user", email="shared@example.org")
    assert other.email is None


async def test_the_instance_owner_is_the_lowest_admin_among_hmcs_people():
    async with get_session() as session:
        session.add(User(username="legacy", display_name="Legacy", role="admin"))
        await session.commit()
        owner = await get_instance_owner_id(session)
        legacy = (await session.execute(select(User).where(User.username == "legacy"))).scalar_one()
        admin = (await session.execute(select(User).where(User.hmc_sub == "test"))).scalar_one()
    assert owner == admin.id and owner != legacy.id
