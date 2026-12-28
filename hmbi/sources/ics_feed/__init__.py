"""A subscribed iCal feed: one GET of a public https address per interval.

Through netguard's pinned connection, as CalDAV is: the address is checked
when it is saved, and every fetch goes to the address that was checked, so a
name cannot be rebound to a LAN host between the two. `webcal://` is the same
feed over https (it is only a scheme that tells a phone to subscribe).
"""

from hmbi.netguard import BlockedURL, request_public
from hmbi.sources import SourceError

MAX_FEED_BYTES = 10 * 1024 * 1024


def https(url: str) -> str:
    url = (url or "").strip()
    return "https://" + url[len("webcal://"):] if url.lower().startswith("webcal://") else url


async def fetch(sc, start, end) -> list[bytes]:
    url = https((sc.settings or {}).get("url"))
    if not url:
        raise SourceError("no feed address")
    try:
        r = await request_public("GET", url, https_only=True, max_bytes=MAX_FEED_BYTES,
                                 headers={"Accept": "text/calendar, */*;q=0.5"})
    except BlockedURL as e:
        raise SourceError(str(e))
    except Exception as e:
        raise SourceError(f"the feed could not be reached ({e.__class__.__name__})")
    if r.status != 200:
        raise SourceError(f"the feed answered HTTP {r.status}")
    if not r.content.lstrip().startswith(b"BEGIN:VCALENDAR"):
        raise SourceError("the address did not return a calendar")
    return [r.content]
