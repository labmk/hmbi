"""CalDAV: read one calendar per person into HMbi (rework stage B, 1.1.0).

Rewritten on httpx through netguard's pinned connection. The `caldav`
library resolved the host again when it connected, so the address check made
on save could be rebound to a LAN address between the check and the request;
every request here goes to the address that was checked.

What a sync does:
- discovery by PROPFIND: the address may be the calendar itself, or any page
  that leads to one through current-user-principal and calendar-home-set;
- one REPORT calendar-query for VEVENTs overlapping [now - 60 d, now + 400 d];
- every event goes through hmbi.ical, so zones, UIDs and changed occurrences
  are read the same way as an imported file, and a row a person edited is
  never overwritten;
- a row this calendar gave us that the server no longer returns, although it
  has an occurrence inside the window, was deleted there and is deleted here.

A failed request changes nothing: the error is stored on the config and
shown. The 1.0.0 client returned an empty list on a fetch failure, and an
empty answer is exactly what "everything was deleted" looks like.

Read-only. The two-way push was removed in 1.1.0: it created server copies
of local events and never updated or deleted them.

Since hmbi#54 the run (upsert, scoped deletion, the outcome on the config,
the schedule) is the source runner's, hmbi/sources; this module is the
protocol, and sources/caldav plugs it in.
"""

import asyncio
import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi.models import SourceConfig
from hmbi.netguard import BlockedURL, request_public
from hmbi.seal import unseal
from hmbi.sources import SourceError

logger = logging.getLogger(__name__)

CONFIG_KEY = "posteo_caldav"
DEFAULT_URL = "https://posteo.de:8443/"
MAX_REPORT_BYTES = 20 * 1024 * 1024

D, C = "DAV:", "urn:ietf:params:xml:ns:caldav"
_XML = {"Content-Type": "application/xml; charset=utf-8"}


class SyncError(SourceError):
    """A sync that failed; the text is safe to show (no hosts, no ports)."""


@dataclass
class Account:
    url: str
    username: str
    password: str
    calendar_name: str | None = None


def account(sc: SourceConfig) -> Account | None:
    st = sc.settings or {}
    password = unseal(st.get("password"))
    if not st.get("username") or not password:
        return None
    return Account(st.get("url") or DEFAULT_URL, st["username"], password,
                   st.get("calendar_name") or None)


async def _dav(method: str, url: str, acc: Account, body: str, depth: str,
               max_bytes: int = 2 * 1024 * 1024) -> list[tuple[str, ET.Element]]:
    """A PROPFIND or REPORT; returns (absolute href, <prop>) per response."""
    try:
        r = await request_public(method, url, headers={**_XML, "Depth": depth},
                                 content=body.encode(), auth=(acc.username, acc.password),
                                 https_only=True, max_bytes=max_bytes)
    except BlockedURL as e:
        raise SyncError(f"address refused: {e}") from None
    except httpx.HTTPError as e:
        raise SyncError(f"server not reachable ({type(e).__name__})") from None
    if r.status in (401, 403):
        raise SyncError(f"sign-in refused (HTTP {r.status})")
    if r.status in (404, 405):
        # A web page, not a calendar server: posteo.de is Posteo's site, its CalDAV is posteo.de:8443.
        raise SyncError(f"this address is not a CalDAV server (HTTP {r.status}); "
                        "for Posteo it is https://posteo.de:8443/")
    if r.status != 207:
        raise SyncError(f"unexpected answer (HTTP {r.status})")
    try:
        root = ET.fromstring(r.content)
    except ET.ParseError:
        raise SyncError("the server's answer is not XML") from None
    out = []
    for resp in root.iter(f"{{{D}}}response"):
        href = resp.findtext(f"{{{D}}}href")
        if not href:
            continue
        for ps in resp.findall(f"{{{D}}}propstat"):
            if "200" in (ps.findtext(f"{{{D}}}status") or ""):
                prop = ps.find(f"{{{D}}}prop")
                if prop is not None:
                    out.append((urljoin(r.url, href.strip()), prop))
    return out


def _href(prop: ET.Element, name: str, base: str) -> str | None:
    h = prop.findtext(f"{name}/{{{D}}}href")
    return urljoin(base, h.strip()) if h else None


def _is_calendar(prop: ET.Element) -> bool:
    rt = prop.find(f"{{{D}}}resourcetype")
    return rt is not None and rt.find(f"{{{C}}}calendar") is not None


def _has_vevent(prop: ET.Element) -> bool:
    comps = prop.find(f"{{{C}}}supported-calendar-component-set")
    return comps is None or any(c.get("name") == "VEVENT" for c in comps)


_PROPFIND_START = f"""<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="{D}" xmlns:c="{C}"><d:prop>
<d:resourcetype/><d:current-user-principal/><c:calendar-home-set/>
</d:prop></d:propfind>"""

_PROPFIND_CALS = f"""<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="{D}" xmlns:c="{C}"><d:prop>
<d:resourcetype/><d:displayname/><c:supported-calendar-component-set/>
</d:prop></d:propfind>"""


async def discover(acc: Account) -> str:
    """The URL of the calendar collection to read."""
    here = await _dav("PROPFIND", acc.url, acc, _PROPFIND_START, "0")
    if not here:
        raise SyncError("the address answered with nothing")
    url, prop = here[0]
    if _is_calendar(prop):
        return url
    home = _href(prop, f"{{{C}}}calendar-home-set", url)
    if home is None:
        principal = _href(prop, f"{{{D}}}current-user-principal", url)
        if principal is None:
            raise SyncError("no calendar found at this address")
        found = await _dav("PROPFIND", principal, acc, _PROPFIND_START, "0")
        home = _href(found[0][1], f"{{{C}}}calendar-home-set", principal) if found else None
        if home is None:
            raise SyncError("no calendar home found for this account")
    cals = [(h, p) for h, p in await _dav("PROPFIND", home, acc, _PROPFIND_CALS, "1")
            if _is_calendar(p) and _has_vevent(p)]
    if not cals:
        raise SyncError("this account has no calendar with events")
    if acc.calendar_name:
        named = [h for h, p in cals if (p.findtext(f"{{{D}}}displayname") or "").strip() == acc.calendar_name]
        if not named:
            raise SyncError(f"no calendar named {acc.calendar_name!r}")
        return named[0]
    return cals[0][0]


def _report(start, end) -> str:
    fmt = "%Y%m%dT%H%M%SZ"
    return f"""<?xml version="1.0" encoding="utf-8"?>
<c:calendar-query xmlns:d="{D}" xmlns:c="{C}">
<d:prop><c:calendar-data/></d:prop>
<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">
<c:time-range start="{start.strftime(fmt)}" end="{end.strftime(fmt)}"/>
</c:comp-filter></c:comp-filter></c:filter>
</c:calendar-query>"""


async def fetch(acc: Account, start, end) -> list[bytes]:
    """The calendar-data of every object overlapping [start, end)."""
    cal_url = await discover(acc)
    rows = await _dav("REPORT", cal_url, acc, _report(start, end), "1", MAX_REPORT_BYTES)
    return [p.findtext(f"{{{C}}}calendar-data").encode() for _, p in rows
            if p.findtext(f"{{{C}}}calendar-data")]


async def sync(session: AsyncSession, sc: SourceConfig) -> dict:
    """One sync of one config: the runner's (hmbi/sources), which records the
    outcome on the config and commits. The window (60 days back, 400 ahead)
    and the 15-minute interval are in sources/caldav/source.json."""
    from hmbi import sources
    return await sources.sync(session, sc)


async def get_config(session: AsyncSession, owner_id: int) -> SourceConfig | None:
    return (await session.execute(select(SourceConfig).where(
        SourceConfig.owner_id == owner_id, SourceConfig.config_key == CONFIG_KEY))).scalar_one_or_none()
