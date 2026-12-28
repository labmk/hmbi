"""School holidays of the home's region, from OpenHolidays: open data (ODbL) that collects what
each country's school authority publishes, one JSON answer per region and no key.

The place is the household's home, or the region a person typed. With neither, no request leaves
the app. A home without a region gets the holidays that hold for its whole country, or an error
that says a region is missing: a neighbouring state's dates look right and cancel the wrong weeks.

The answer goes to the runner as iCalendar like any source's. The service's ids are not kept as
UIDs, because a corrected date may come with a new one: a UID is the region, the name and the
school year, so a moved holiday is the same row.
"""
import json
import re
from datetime import date, timedelta
from urllib.parse import urlencode

from icalendar import Calendar
from icalendar import Event as VEvent

from hmbi import home
from hmbi.ical import CLOSING
from hmbi.netguard import BlockedURL, request_public
from hmbi.sources import SourceError
from hmbi.timeutil import utcnow

URL = "https://openholidaysapi.org/SchoolHolidays"
MAX_BYTES = 2 * 1024 * 1024


def place(sc) -> tuple[str, str | None]:
    typed = str((sc.settings or {}).get("region") or "").strip().upper()
    if typed:
        if not re.fullmatch(r"[A-Z]{2}(-[A-Z0-9]{1,3})?", typed):
            raise SourceError("the region is an ISO code such as DE-BY")
        return typed[:2], typed if "-" in typed else None
    found = home.region()
    if found is None:
        raise SourceError("HMC holds no home, so nothing was fetched")
    return found


def _school_year(day: date) -> int:
    return day.year if day.month >= 8 else day.year - 1


def _name(row: dict, country: str) -> str:
    """The holiday as the country calls it, else in English."""
    names = {n["language"].upper(): n["text"] for n in row["name"]}
    return (names.get(country) or names.get("EN") or next(iter(names.values()))).strip()[:200]


def calendar(rows: list, country: str, region: str | None, start: date) -> bytes:
    """What has not ended by `start`. Two holidays of one name in a school year are told apart by
    their order in it, which is why the rows reach back to the year's beginning."""
    where = region or country
    cal, seen = Calendar(), {}
    cal.add("prodid", "-//HMbi//School holidays//EN")
    cal.add("version", "2.0")
    for row in sorted(rows, key=lambda r: r["startDate"]):
        first, last = date.fromisoformat(row["startDate"]), date.fromisoformat(row["endDate"])
        name = _name(row, country)
        key = f"{where}-{_school_year(first)}-{re.sub(r'[^\w]+', '-', name.lower())}"
        seen[key] = n = seen.get(key, 0) + 1
        if last < start or last < first:
            continue
        v = VEvent()
        v.add("uid", f"school-holidays-{key}-{n}"[:255])
        v.add("dtstamp", utcnow())
        v.add("summary", name)
        v.add("description", f"OpenHolidays, {where}")
        v.add("dtstart", first)
        v.add("dtend", last + timedelta(days=1))
        v.add(CLOSING, "TRUE")
        cal.add_component(v)
    return cal.to_ical()


async def fetch(sc, start, end) -> list[bytes]:
    country, region = place(sc)
    query = {"countryIsoCode": country, "validFrom": date(_school_year(start.date()), 8, 1).isoformat(),
             "validTo": end.date().isoformat()}
    if region:
        query["subdivisionCode"] = region
    try:
        r = await request_public("GET", f"{URL}?{urlencode(query)}", https_only=True, max_bytes=MAX_BYTES,
                                 headers={"Accept": "application/json"})
    except BlockedURL as e:
        raise SourceError(str(e))
    except Exception as e:
        raise SourceError(f"OpenHolidays could not be reached ({e.__class__.__name__})")
    if r.status != 200:
        raise SourceError(f"OpenHolidays answered HTTP {r.status}")
    try:
        rows = json.loads(r.content)
        if region is None and rows:
            rows = [h for h in rows if h.get("nationwide")]
            if not rows:
                raise SourceError(f"school holidays differ by region in {country}: name the region")
        # An unknown region is answered with an empty list, which would read as "all withdrawn".
        if not rows:
            raise SourceError(f"OpenHolidays lists no school holidays for {region or country}")
        return [calendar(rows, country, region, start.date())]
    except (ValueError, KeyError, TypeError, AttributeError, StopIteration):
        raise SourceError("OpenHolidays returned something unreadable")
