"""The household's home (hm/location, hmkit contract/spec.md §6, 1.35).

HMC holds it and the app pulls it with the rest of its settings
(hmbi/runtime.py): no admin form writes it, because a second writer on one
value is what the old owner flag existed to prevent. HMbi has no map, so it uses the value in
three places: the Administration page says what it holds, the extraction prompt
(hmbi/llm.py) says which town a venue without one is likely in, and the school
holidays source asks for its country and region (hmbi/sources/school_holidays).
All use the place by NAME ONLY: coordinates and radius are never put in a
prompt and never on a page, because a model that is handed a point treats it
as a fact about the document, and an admin cannot do anything with one.

The held form is the Location object as HMC sent it. `normalise` applies the
same rules as `hmcontract.location_errors`. The validator is vendored for the
gate tools and CI, not imported at runtime, so the rules are repeated here;
tests/test_home.py runs both over the same cases, which is what keeps the two
from drifting apart.
"""
import re
from typing import Any

import hmbi.runtime as runtime

KEY = "home"
REF = "hm/location"
PRECISIONS = ("none", "country", "city", "postcode", "address")
_FIELDS = ("precision", "lat", "lon", "radius_m", "country", "region", "city", "timezone")


def ref_ok(ref: Any) -> bool:
    # The schema's ref is a kind, the PUT's ref an id of that kind (spec.md §6).
    return ref in (None, "") or ref == REF or (isinstance(ref, str) and ref.startswith(REF + "/"))


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def normalise(value: Any) -> dict:
    """The Location as stored, or ValueError naming the first thing wrong."""
    if not isinstance(value, dict):
        raise ValueError("a location value is an object")
    for k in value:
        if k not in _FIELDS:
            raise ValueError(f"unknown field {k!r}")
    p = value.get("precision")
    if p not in PRECISIONS:
        raise ValueError(f"precision {p!r} is not one of {', '.join(PRECISIONS)}")
    if p == "none":
        extra = [k for k in value if k != "precision"]
        if extra:
            raise ValueError(f"precision none carries no {extra[0]}")
        return {"precision": "none"}
    lat, lon, rad = value.get("lat"), value.get("lon"), value.get("radius_m")
    if not (_num(lat) and -90 <= lat <= 90):
        raise ValueError("lat is a number in -90..90")
    if not (_num(lon) and -180 <= lon <= 180):
        raise ValueError("lon is a number in -180..180")
    if not (_num(rad) and rad > 0):
        raise ValueError("radius_m is a positive number")
    country = value.get("country")
    if not (isinstance(country, str) and re.fullmatch(r"[A-Z]{2}", country)):
        raise ValueError("country is an ISO 3166 code")
    region = value.get("region")
    if region is not None and not (isinstance(region, str)
                                   and re.fullmatch(r"[A-Z]{2}-[A-Z0-9]{1,3}", region)
                                   and region[:2] == country):
        raise ValueError("region is an ISO 3166-2 code of the country")
    for k in ("city", "timezone"):
        if value.get(k) is not None and not isinstance(value[k], str):
            raise ValueError(f"{k} is a string")
    return {k: value.get(k) for k in _FIELDS if k in value}


def get() -> dict | None:
    """The held Location, or None while HMC holds none."""
    return runtime.home()


def config_value() -> dict | None:
    return get()


def _usable(h: dict | None) -> bool:
    return bool(h) and h.get("precision") not in (None, "none")


def region() -> tuple[str, str | None] | None:
    """(country, its region or None) for a lookup by place, or None when HMC holds no home."""
    h = get()
    return (h["country"], h.get("region")) if _usable(h) else None


def prompt_line() -> str:
    """One line of context for the extraction prompt, or "" (unset, none, or a
    country-level home with nothing to name). Place names only, by design."""
    h = get()
    if not _usable(h):
        return ""
    city = (h.get("city") or "").strip()
    country = h.get("country") or ""
    if h["precision"] == "country":
        return f"The household lives in {country}; a venue named without a town is most likely there.\n"
    if not city:
        return f"The household lives in {country}; a venue named without a town is most likely there.\n"
    # A name is data, not an instruction: one line, no control characters, bounded.
    city = re.sub(r"[\x00-\x1f\x7f]+", " ", city)[:80]
    return (f"The household lives in {city}, {country}; a venue named without a town "
            "is most likely near there.\n")
