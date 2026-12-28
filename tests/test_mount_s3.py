"""HMC S3: mount, the contract document, HMC's token (1.4.0, managed only since 2.0.0). HMC#8.

docs/architecture.md "Mounting" is the shape; vendor/hmkit/contract/spec.md §1-§3, §6 is the
rule. Two kinds of test here:

- most of this file runs against the SHARED standalone app (the `client` /
  `raw_client` fixtures from conftest.py), and passes again unchanged when
  the whole suite is re-run with `HMBI_BASE_PATH=/hmbi` (conftest.py's
  transparent base-prefixing) — same as every other test file, not
  duplicated here.
- `TestMounted` exercises the REAL mounted wire behaviour (redirects, the
  404 outside the base, the cookie's `Path=`) by reloading `hmbi.mount`
  mid-session, the way hmtrip's `tests/test_mount.py` does. Its own client
  opts out of conftest.py's rewriting (`_no_base_prefix`) and builds
  "/hmbi/..." literals itself.
"""
from __future__ import annotations

import importlib
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
VENDOR_TOOLS = ROOT / "vendor" / "hmkit" / "tools"
sys.path.insert(0, str(VENDOR_TOOLS))
import hmcontract as hc  # noqa: E402
import hmtoken  # noqa: E402

from hmbi import sso  # noqa: E402

VECTORS = json.loads((ROOT / "vendor" / "hmkit" / "contract" / "vectors.json").read_text())
DIST = ROOT / "web" / "dist"
built = pytest.mark.skipif(not (DIST / "assets").exists(), reason="frontend not built")


# --- hm-access/1: the vendored vectors, byte-identical to hmtrip's ----------
# Every case's `expect` must hold at the file's own now/aud/jwks, so a
# verifier that agrees with the reference for every OTHER app agrees here too.

@pytest.mark.parametrize("case", VECTORS["cases"], ids=lambda c: c["name"])
def test_vector(case):
    verdict, _claims = sso.verify(case["token"], VECTORS["jwks"], VECTORS["aud"], VECTORS["now"])
    assert verdict == case["expect"], case["name"]


def test_sso_config_unset_refuses_startup():
    """hmbi runs only under HMC (hmbi#109): no keys, no start."""
    with pytest.raises(SystemExit):
        sso.load_config({})


def test_sso_config_exactly_one_set_refuses_startup():
    with pytest.raises(SystemExit):
        sso.load_config({"HMBI_HMC_JWKS": json.dumps(VECTORS["jwks"])})
    with pytest.raises(SystemExit):
        sso.load_config({"HMBI_HMC_AUD": VECTORS["aud"]})


def test_sso_config_malformed_jwks_refuses_startup():
    with pytest.raises(SystemExit):
        sso.load_config({"HMBI_HMC_JWKS": "not json", "HMBI_HMC_AUD": VECTORS["aud"]})
    with pytest.raises(SystemExit):
        sso.load_config({"HMBI_HMC_JWKS": "{}", "HMBI_HMC_AUD": VECTORS["aud"]})


# --- the contract document ---------------------------------------------------

async def test_contract_document_validates(raw_client):
    r = await raw_client.get("/.well-known/hm-app.json")
    assert r.status_code == 200
    assert r.headers["content-type"].split(";")[0] == "application/json"
    doc = r.json()
    errs = hc.validate(doc)
    assert not errs, errs
    assert doc["contract"] == "2.29"
    assert doc["app"] == "hmbi"
    assert doc["name"].startswith("HM")
    # `base_path` itself has no trailing "/", so it is the one field
    # conftest.py's generic body-stripping cannot touch (it strips
    # "BASE/" -> "/", and this value ends right after BASE) — the actual,
    # mode-dependent expectation, not a hardcoded "/".
    from tests.conftest import _PROCESS_BASE
    assert doc["base_path"] == (_PROCESS_BASE or "/")
    assert doc["anonymous"] is False
    assert doc["managed_by"] == "hmc"
    assert doc["sso"] == {"accepts": "hm-access/1"}
    # Contract 2.0: HMC keeps the settings and the token carries the level, so the document has no
    # admin.schema, admin.config or admin.users, and only the backup is left under admin.
    assert doc["admin"] == {"backup": "api/admin/hmc/backup"}
    assert {"id": "telegram", "settings": []} in doc["bots"]
    # every URL relative: no leading "/", no scheme
    for url in (doc["health"], doc["icon"], doc["admin"]["backup"]):
        assert not url.startswith("/") and "://" not in url


@built   # the icon and sw.js are files of the built bundle; the tests job has none
async def test_contract_health_and_icon_answer(raw_client):
    doc = (await raw_client.get("/.well-known/hm-app.json")).json()
    assert (await raw_client.get("/" + doc["health"])).status_code == 200
    assert (await raw_client.get("/" + doc["icon"])).status_code == 200


# --- settings (contract 2.0) ----------------------------------------------------------

async def test_settings_are_declared_and_pass_settings_errors(raw_client):
    doc = (await raw_client.get("/.well-known/hm-app.json")).json()
    assert hc.settings_errors({"schema": "hm-settings/1", "settings": doc["settings"]}) == []
    rep = hc.Report("t")
    hc.declared_settings(doc, rep)
    assert rep.passed
    assert all(s["layer"] == "instance" for s in doc["settings"])
    keys = {s["key"] for s in doc["settings"]}
    assert "telegram_bot_token" not in keys     # the app's own, under Plugins
    # the app holds no provider key: a model is asked through HMC's gateway
    assert not keys & {"openai_api_key", "anthropic_api_key", "gemini_api_key"}
    assert doc["ai"] == {"purposes": ["text.extract"], "gateway": True}


# --- admin.access is withdrawn (decision 13) ------------------------------------

async def test_access_is_withdrawn(client, raw_client):
    assert (await raw_client.get("/api/admin/access")).status_code == 404
    assert (await client.patch("/api/admin/access/1", json={"hmc_sub": "alice"})).status_code == 404


# --- __HMBI_BASE__ never reaches a browser -----------------------------------

async def test_placeholder_never_served(raw_client):
    for path in ("/", "/manifest.webmanifest", "/sw.js"):
        r = await raw_client.get(path)
        assert "__HMBI_" not in r.text, path


@built
def test_placeholder_never_in_what_is_served():
    """The BUILT artifact carries the placeholder by design (decision 2); it
    is `mount.served_bytes` — what actually reaches a browser — that must
    never carry it, in every mode a process can run in."""
    from hmbi import mount
    for p in DIST.rglob("*"):
        if p.suffix in (".js", ".css", ".html", ".webmanifest"):
            body = mount.served_bytes(str(p))
            assert body is not None and b"__HMBI_" not in body, p


@built
def test_storage_keys_in_the_built_js_carry_the_hmbi_prefix():
    """The exact rule `mount-check`'s `js_check` enforces (contract/spec.md
    §2 rule 3): every LITERAL passed straight to `getItem`/`setItem`/
    `removeItem` starts `<app>:`, the install's name as SERVED (`__HMBI_NAME__` substituted,
    rule 8). The pre-1.4.0 names still exist in the bundle — storage.ts drops them on purpose —
    as loop variables, never as a literal argument, which is what this checks."""
    from hmbi import mount
    # Every key actually goes through an imported constant (storage.ts), so
    # a passing run typically finds ZERO direct-literal calls — that is the
    # point, not a reason to skip the check: any call that DOES show up as a
    # literal (a minifier inlining a single-use const, a future direct call)
    # must still carry the prefix.
    import re
    js = "\n".join(mount.served_bytes(str(p)).decode("utf-8") for p in DIST.rglob("*.js"))
    calls = re.findall(
        r'\blocalStorage\s*\.\s*(?:setItem|getItem|removeItem)\s*\(\s*(["\'`])([^"\'`]*)\1', js)
    for _, key in calls:
        assert key.startswith(mount.NAME + ":"), f"localStorage call with un-prefixed key {key!r}"
    # The constants themselves must still be there, prefixed, so the KEYS
    # driving those (now-indirect) calls are the new names, not the old.
    for new in ("signed_in", "role", "name", "locale", "calendar_mode"):
        new = f"{mount.NAME}:{new}"
        assert new in js, f"{new} missing from the built bundle"


# --- CSRF: a Bearer token with no cookie is exempt ---------------------------

async def test_bearer_without_cookie_is_csrf_exempt_cookie_alone_is_not(client):
    from httpx import ASGITransport, AsyncClient
    from hmbi.main import app
    from tests import hmc

    token = client.cookies["hm_access"]
    # A bare client, no default headers at all (raw_client carries the CSRF
    # header on every request by design — not what this test wants).
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as bare:
        bare.cookies.set("hm_access", token)
        # cookie, no X-Requested-With header: still refused (unchanged)
        r = await bare.put("/api/settings/language", json={"language": "en"})
        assert r.status_code == 403
        bare.cookies.clear()
        # Bearer, no cookie at all: exempt (nothing ambient to forge)
        r = await bare.put("/api/settings/language", json={"language": "en"},
                           headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200


# --- SSO through a live route: a freshly minted token, real clock ----------
# `hmtoken` (vendored, pure Python) mints; `hmbi.sso` verifies — two
# independent implementations of the same spec, exactly the cross-check
# `contract/vectors.json` exists to make possible.

@pytest.fixture
def hmc_identity():
    seed = b"s3-mount test seed, 32 bytes!!!"
    pub = hmtoken.public_key(seed)
    kid = "test-key-1"
    aud = "https://hmc.example"
    jwks = {"keys": [hmtoken.jwk(kid, pub)]}
    return {"seed": seed, "kid": kid, "aud": aud, "jwks": jwks}


def _mint(identity, sub, **kw):
    return hmtoken.issue(identity["seed"], identity["kid"], "hmc", identity["aud"], sub, **kw)


@pytest.fixture
async def sso_client(monkeypatch, hmc_identity):
    """Reloads hmbi.auth with another key and audience (the vendored reference minter's),
    against the SAME shared DB the `client`/`raw_client` fixtures use (test_db in conftest.py)."""
    import hmbi.auth as auth_mod
    monkeypatch.setenv("HMBI_HMC_JWKS", json.dumps(hmc_identity["jwks"]))
    monkeypatch.setenv("HMBI_HMC_AUD", hmc_identity["aud"])
    importlib.reload(auth_mod)
    try:
        from httpx import ASGITransport, AsyncClient
        from hmbi.main import app
        from tests.conftest import CSRF
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test",
                               headers=CSRF) as c:
            yield c
    finally:
        # See the `mounted` fixture below for why undo() and not delenv.
        monkeypatch.undo()
        importlib.reload(auth_mod)


async def test_sso_a_person_without_an_hmbi_entry_is_403(sso_client, hmc_identity):
    token = _mint(hmc_identity, "nobody-given-access", apps={"hmtrip": "admin"})
    r = await sso_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403
    assert "HMC has not given you access to HMbi" in r.text
    assert (await sso_client.get("/api/auth/me", headers={"Authorization": "Bearer " + _mint(hmc_identity, "x")})).status_code == 403


async def test_sso_tampered_token_is_401(sso_client, hmc_identity):
    good = _mint(hmc_identity, "test", apps={"hmbi": "admin"})
    header, claims, sig = good.split(".")
    tampered = header + "." + claims + "." + sig[:-4] + ("A" * 4 if sig[-4:] != "AAAA" else "BBBB")
    r = await sso_client.get("/api/auth/me", headers={"Authorization": f"Bearer {tampered}"})
    assert r.status_code == 401


async def test_sso_a_token_minted_elsewhere_signs_in_at_its_level(sso_client, hmc_identity):
    """`hmtoken` (vendored) mints, `hmbi.sso` verifies: two implementations of the one spec."""
    token = _mint(hmc_identity, "test", apps={"hmbi": "admin"})
    r = await sso_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert r.json()["email"] == "test@example.com" and r.json()["role"] == "admin"
    lower = _mint(hmc_identity, "test", apps={"hmbi": "user"})
    assert (await sso_client.get("/api/auth/me", headers={"Authorization": f"Bearer {lower}"})).json()["role"] == "user"


# --- TestMounted: the real wire behaviour under HMBI_BASE_PATH=/hmbi -------
# Mirrors hmtrip's tests/test_mount.py: `hmbi.mount.BASE` is a process-global
# read live (not snapshotted) by every function that uses it, so reloading
# the module alone re-points the already-wrapped `app` mid-session.

MOUNT_BASE = "/hmbi"


@pytest.fixture
async def mounted(monkeypatch, tmp_path):
    import hmbi.mount as mount_mod
    from hmbi.config import settings as cfg
    from hmbi.database import close_db, init_db, reconfigure_database
    from httpx import ASGITransport, AsyncClient
    from hmbi.main import app as wrapped_app

    monkeypatch.setenv("HMBI_BASE_PATH", MOUNT_BASE)
    importlib.reload(mount_mod)

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'mount.sqlite'}"
    prior_url = cfg.database_url
    cfg.database_url = db_url
    await close_db()
    reconfigure_database(db_url)
    await init_db()

    client = AsyncClient(transport=ASGITransport(app=wrapped_app), base_url="http://test",
                         headers={"X-Requested-With": "hmbi"})
    client._no_base_prefix = True
    try:
        yield client
    finally:
        await client.aclose()
        await close_db()
        cfg.database_url = prior_url
        reconfigure_database(prior_url)
        # monkeypatch.undo() NOW, not delenv: this fixture's own teardown
        # runs BEFORE monkeypatch's automatic one (LIFO — monkeypatch was
        # set up first, so it tears down last), so a plain delenv here
        # would reload against "unset" even when the WHOLE SUITE is being
        # run a second time with HMBI_BASE_PATH=/hmbi for every OTHER test
        # (conftest.py's transparent rewriting) — undo() restores that
        # process-wide value immediately, before the reload reads it.
        monkeypatch.undo()
        importlib.reload(mount_mod)


class TestMounted:
    async def test_the_base_alone_redirects_to_the_base_with_a_slash(self, mounted):
        r = await mounted.get(MOUNT_BASE, follow_redirects=False)
        assert r.status_code == 308
        assert r.headers["location"] == MOUNT_BASE + "/"

    async def test_the_root_redirects_into_the_base(self, mounted):
        r = await mounted.get("/", follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["location"] == MOUNT_BASE + "/"

    async def test_outside_the_base_is_404(self, mounted):
        for path in ("/api/health", "/manifest.webmanifest", "/static/x.js"):
            r = await mounted.get(path, follow_redirects=False)
            assert r.status_code == 404, path

    async def test_the_contract_reports_the_base(self, mounted):
        r = await mounted.get(f"{MOUNT_BASE}/.well-known/hm-app.json")
        assert r.status_code == 200
        doc = r.json()
        assert doc["base_path"] == MOUNT_BASE
        assert doc["health"] == "api/healthz" and not doc["health"].startswith("/")

    @built   # the icon and sw.js are files of the built bundle; the tests job has none
    async def test_health_and_icon_answer_under_the_base(self, mounted):
        assert (await mounted.get(f"{MOUNT_BASE}/api/healthz")).status_code == 200
        assert (await mounted.get(f"{MOUNT_BASE}/icon-192.png")).status_code == 200

    async def test_hmcs_cookie_signs_in_under_the_base(self, mounted):
        """`hm_access` is HMC's, set at `/` by HMC; hmbi only reads it, wherever it is mounted."""
        from tests import hmc
        assert (await mounted.get(f"{MOUNT_BASE}/api/auth/me")).status_code == 401
        hmc.sign_in(mounted, "mounted", "user")
        r = await mounted.get(f"{MOUNT_BASE}/api/auth/me")
        assert r.status_code == 200 and r.json()["username"] == "mounted"
        assert "set-cookie" not in r.headers

    @built   # the icon and sw.js are files of the built bundle; the tests job has none
    async def test_sw_js_and_manifest_are_base_relative(self, mounted):
        sw = await mounted.get(f"{MOUNT_BASE}/sw.js")
        assert sw.status_code == 200
        assert sw.headers["service-worker-allowed"] == MOUNT_BASE + "/"
        assert "__HMBI_BASE__" not in sw.text
        m = await mounted.get(f"{MOUNT_BASE}/manifest.webmanifest")
        assert m.status_code == 200
        body = m.json()
        assert body["start_url"] == MOUNT_BASE + "/"
        assert all(i["src"].startswith(MOUNT_BASE + "/") for i in body["icons"])


# --- a second install names itself by its base (contract 2.23 §2 rule 8) ----

async def test_second_install_is_its_own_app(monkeypatch):
    """Under /hmbi2 the contract's `app`, every hm:// uri, the CSRF header and the browser's
    storage and cache names say hmbi2, so HMC enrolls it beside /hmbi (refs labmk/HMC#670)."""
    import hmbi.mount as mount_mod
    from httpx import ASGITransport, AsyncClient
    from hmbi import documents
    from hmbi.main import app as wrapped_app

    monkeypatch.setenv("HMBI_BASE_PATH", "/hmbi2")
    monkeypatch.setenv("HMBI_DISPLAY_NAME", "HMbi Anna")
    importlib.reload(mount_mod)
    try:
        assert mount_mod.NAME == "hmbi2" and documents.hm_uri("event", 7) == "hm://hmbi2/event/7"
        async with AsyncClient(transport=ASGITransport(app=wrapped_app), base_url="http://test") as c:
            c._no_base_prefix = True
            doc = (await c.get("/hmbi2/.well-known/hm-app.json")).json()
            assert doc["app"] == "hmbi2" and doc["base_path"] == "/hmbi2"
            r = await c.post("/hmbi2/api/upload/document", headers={"X-Requested-With": "hmbi"})
            assert r.status_code == 403   # the standalone install's header is not this one's
            r = await c.post("/hmbi2/api/upload/document", headers={"X-Requested-With": "hmbi2"})
            assert r.status_code == 401
            if (DIST / "sw.js").exists():
                sw = (await c.get("/hmbi2/sw.js")).text
                assert "const NAME = 'hmbi2'" in sw and "__HMBI_NAME__" not in sw
                m = (await c.get("/hmbi2/manifest.webmanifest")).json()
                assert m["name"] == "HMbi Anna"
                assert "<title>HMbi Anna</title>" in (await c.get("/hmbi2/")).text
    finally:
        monkeypatch.undo()
        importlib.reload(mount_mod)
