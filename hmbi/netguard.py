"""Outbound fetch of a URL somebody else chose (hmbi#8, phase 1).

A link in a Telegram message was fetched with no scheme check, no address
check and redirects followed: an SSRF primitive that could read the router,
Home Assistant or any LAN service and feed the answer to the extractor.

The rule: http/https only, default ports only (and 8443 for a saved https source address:
CalDAV servers such as Posteo's listen there), every address the name
resolves to must be globally routable (`is_global`, not `not is_private`:
the documentation and shared ranges are neither), and the connection goes to
the address that was checked. Resolving once to check and letting the client
resolve again to connect is DNS rebinding's whole trick. Redirects are
followed by hand, each hop checked again.
"""

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

MAX_REDIRECTS = 3
MAX_BYTES = 10 * 1024 * 1024
_PORTS = {"http": 80, "https": 443}
# A saved source address (CalDAV, a feed) may use this https port too; a link in a message may not.
HTTPS_ALT = 8443


class BlockedURL(ValueError):
    """The URL points somewhere this app must not fetch."""


@dataclass
class Fetched:
    url: str
    content_type: str
    content: bytes
    status: int = 200

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")


async def _resolve_public(host: str, port: int) -> str:
    """Return one address for host, refusing if ANY resolved address is not global."""
    try:
        literal = ipaddress.ip_address(host)
        addrs = [literal]
    except ValueError:
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as e:
            raise BlockedURL(f"cannot resolve {host}") from e
        addrs = [ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos]
    if not addrs:
        raise BlockedURL(f"cannot resolve {host}")
    for a in addrs:
        if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
            a = a.ipv4_mapped
        if not a.is_global:
            raise BlockedURL(f"{host} resolves to a non-public address")
    return str(addrs[0])


def check_url(url: str, alt: bool = False) -> tuple[str, str, int]:
    """Validate shape; return (scheme, host, port). Raises BlockedURL. `alt` lets https use
    HTTPS_ALT as well."""
    parts = urlsplit(url)
    scheme = (parts.scheme or "").lower()
    if scheme not in _PORTS:
        raise BlockedURL("only http and https links are fetched")
    if not parts.hostname:
        raise BlockedURL("link has no host")
    if parts.username or parts.password:
        raise BlockedURL("links with credentials are not fetched")
    port = parts.port or _PORTS[scheme]
    if port != _PORTS[scheme] and not (alt and scheme == "https" and port == HTTPS_ALT):
        raise BlockedURL("only default ports are fetched")
    return scheme, parts.hostname.lower().rstrip("."), port


async def request_public(method: str, url: str, *, headers: dict | None = None,
                         content: bytes | None = None, auth: tuple[str, str] | None = None,
                         https_only: bool = False, timeout: float = 30.0,
                         max_bytes: int = MAX_BYTES) -> Fetched:
    """One request to a public address, on the pinned connection.

    Any status comes back (the caller decides what a 207 or a 404 means).
    With `auth`, a redirect is followed only to the same scheme and host:
    Basic credentials sent to wherever a server points would hand them to
    that place (the CalDAV client uses this; the link follower does not).
    """
    first_host = None
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False,
                                 auth=httpx.BasicAuth(*auth) if auth else None) as client:
        for _ in range(MAX_REDIRECTS + 1):
            scheme, host, port = check_url(url, alt=https_only)
            if https_only and scheme != "https":
                raise BlockedURL("only https is allowed here")
            if first_host is None:
                first_host = (scheme, host)
            elif auth and (scheme, host) != first_host:
                raise BlockedURL("redirect to another host refused")
            ip = await _resolve_public(host, port)
            parts = urlsplit(url)
            netloc = f"[{ip}]" if ":" in ip else ip
            at = "" if port == _PORTS[scheme] else f":{port}"
            pinned = urlunsplit((scheme, netloc + at, parts.path or "/", parts.query, ""))
            async with client.stream(
                method, pinned, content=content,
                headers={**(headers or {}), "Host": host + at},
                extensions={"sni_hostname": host} if scheme == "https" else {},
            ) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location")
                    if not loc:
                        raise BlockedURL("redirect without a location")
                    url = urljoin(url, loc)
                    if resp.status_code == 303:
                        method, content = "GET", None
                    continue
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > max_bytes:
                        raise BlockedURL("response too large")
                return Fetched(url, resp.headers.get("content-type", "").lower(), bytes(body),
                               resp.status_code)
    raise BlockedURL("too many redirects")


async def fetch_public(url: str, timeout: float = 30.0) -> Fetched:
    """GET a public URL safely. Raises BlockedURL, or httpx.HTTPStatusError
    for an error status."""
    r = await request_public("GET", url, timeout=timeout)
    if r.status >= 400:
        raise httpx.HTTPStatusError(f"HTTP {r.status}", request=httpx.Request("GET", r.url),
                                    response=httpx.Response(r.status))
    return r


async def check_public_https(url: str) -> None:
    """Checked when a CalDAV or source address is saved, so a bad one is refused at the
    form and not at the first sync: https only, no credentials in the
    address, and a name that resolves to global addresses only. Every sync
    request then goes through request_public, which checks again and
    connects to the address it checked."""
    parts = urlsplit(url)
    if (parts.scheme or "").lower() != "https":
        raise BlockedURL("the address must be https")
    if not parts.hostname:
        raise BlockedURL("CalDAV address has no host")
    if parts.username or parts.password:
        raise BlockedURL("put the login in the username and password fields, not the address")
    if parts.port not in (None, 443, HTTPS_ALT):
        raise BlockedURL(f"only https port 443 or {HTTPS_ALT} is allowed")
    await _resolve_public(parts.hostname.lower().rstrip("."), parts.port or 443)
