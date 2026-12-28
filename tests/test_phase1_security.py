"""hmbi#8 phase 1: SSRF guard on fetched links, CSRF header, response headers. Sign-in, the
throttle, revocation and the passphrase rules left with the local accounts (hmbi#109)."""

from functools import partial

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from hmbi import netguard
from hmbi.config import settings
from hmbi.main import app


def test_trusted_proxies_exclude_the_lan():
    # A LAN client reaching :8143 directly must not be able to set its own address.
    assert not any(p.startswith(("10.0.0.", "192.168.")) for p in settings.trusted_proxies)


# ---- SSRF guard -------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/x", "gopher://example.com/",
    "http://example.com:8123/", "http://user:pw@example.com/", "http:///nohost",
])
def test_check_url_refuses_shapes(url):
    with pytest.raises(netguard.BlockedURL):
        netguard.check_url(url)


@pytest.mark.asyncio
@pytest.mark.parametrize("host", [
    "127.0.0.1", "192.0.2.10", "192.0.2.12", "192.168.1.1", "169.254.169.254",
    "100.64.0.1", "::1", "::ffff:10.0.0.1", "fd00::1", "0.0.0.0",
    "203.0.113.9",  # documentation range: not private, and not global either
    "localhost",
])
async def test_resolve_refuses_non_global(host):
    with pytest.raises(netguard.BlockedURL):
        await netguard._resolve_public(host, 80)


@pytest.mark.asyncio
async def test_redirect_to_lan_is_refused(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://192.0.2.12:80/api/"})

    monkeypatch.setattr(netguard.httpx, "AsyncClient",
                        partial(httpx.AsyncClient, transport=httpx.MockTransport(handler)))
    with pytest.raises(netguard.BlockedURL):
        await netguard.fetch_public("http://93.184.215.14/start")


@pytest.mark.asyncio
async def test_fetch_connects_to_checked_address(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["host"] = request.url.host
        seen["header"] = request.headers["host"]
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<p>ok</p>")

    async def fake_resolve(host, port):
        return "93.184.215.14"

    monkeypatch.setattr(netguard, "_resolve_public", fake_resolve)
    monkeypatch.setattr(netguard.httpx, "AsyncClient",
                        partial(httpx.AsyncClient, transport=httpx.MockTransport(handler)))
    res = await netguard.fetch_public("http://school.example.org/plan")
    assert seen == {"host": "93.184.215.14", "header": "school.example.org"}
    assert res.text == "<p>ok</p>" and "html" in res.content_type



@pytest.mark.asyncio
async def test_a_source_address_may_use_https_8443_a_link_may_not(monkeypatch):
    """Posteo's CalDAV is posteo.de:8443; the pinned connection keeps the port and the Host."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(host=request.url.host, port=request.url.port, header=request.headers["host"])
        return httpx.Response(207, content=b"<multistatus/>")

    async def fake_resolve(host, port):
        seen["resolved_port"] = port
        return "185.67.36.1"

    monkeypatch.setattr(netguard, "_resolve_public", fake_resolve)
    monkeypatch.setattr(netguard.httpx, "AsyncClient",
                        partial(httpx.AsyncClient, transport=httpx.MockTransport(handler)))
    await netguard.check_public_https("https://posteo.de:8443/")
    await netguard.request_public("PROPFIND", "https://posteo.de:8443/", https_only=True)
    assert seen == {"resolved_port": 8443, "host": "185.67.36.1", "port": 8443, "header": "posteo.de:8443"}
    with pytest.raises(netguard.BlockedURL):
        await netguard.fetch_public("https://posteo.de:8443/")
    with pytest.raises(netguard.BlockedURL):
        await netguard.check_public_https("https://posteo.de:8080/")

# ---- 1.0.0: CSRF, headers (rework stage A) ----------------------------------

@pytest.mark.asyncio
async def test_state_change_without_the_header_is_refused(client):
    """A cross-site form carries the cookie but cannot add the header."""
    from hmbi.main import app as _app
    cookie = client.cookies["hm_access"]
    async with AsyncClient(transport=ASGITransport(app=_app), base_url="http://test") as c:
        c.cookies.set("hm_access", cookie)
        r = await c.post("/api/tasks", json={"title": "forged"})
        assert r.status_code == 403


@pytest.mark.asyncio
async def test_security_headers_on_every_answer(raw_client):
    for path in ("/api/health", "/", "/offline", "/api/nope"):
        r = await raw_client.get(path)
        csp = r.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
        assert "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]
        assert r.headers["x-content-type-options"] == "nosniff"


@pytest.mark.asyncio
async def test_unknown_api_path_is_404_not_the_app(raw_client):
    r = await raw_client.get("/api/definitely-not-a-route")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")


@pytest.mark.asyncio
async def test_round_trip_endpoint_is_gone(client):
    """It deleted the caller's calendar and re-imported a lossy export."""
    assert (await client.post("/api/ical/round-trip-test")).status_code == 404


@pytest.mark.asyncio
async def test_caldav_refuses_private_and_plain_http(client):
    for url in ("http://dav.posteo.de/", "https://192.0.2.12:8123/", "https://localhost/"):
        r = await client.put("/api/caldav/config", json={"url": url, "username": "u", "password": "p"})
        assert r.status_code == 422, url


def test_secret_key_check_refuses_the_default(monkeypatch):
    from hmbi import config
    monkeypatch.delenv("HMBI_ALLOW_WEAK_KEY", raising=False)
    monkeypatch.setattr(config.settings, "secret_key", "changeme-in-production")
    with pytest.raises(SystemExit):
        config.check_secret_key()
    monkeypatch.setattr(config.settings, "secret_key", "k" * 64)
    config.check_secret_key()


def test_sealed_secrets_round_trip_and_are_not_plaintext():
    from hmbi.seal import seal, unseal
    s = seal("123:ABC-bot-token")
    assert s.startswith("sealed:v1:") and "ABC" not in s
    assert unseal(s) == "123:ABC-bot-token"
    assert unseal("legacy-plain") == "legacy-plain"


def test_no_house_detail_is_a_code_default():
    """hmkit blocks/oss.md: the built-in values are a stranger's fresh install.
    a deployment sets its own zone with TZ."""
    from hmbi.config import Settings
    assert Settings.model_fields["tz"].default == "UTC"
