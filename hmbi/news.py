"""The news carrier hm-news/1 (hmkit contract/spec.md §11, contract 2.6): one routed news topic
filed as an event in the person's calendar.

The event is the carrier's fields and nothing else: headline, summary, facts, where, who and the
source links. Never article text: the carrier carries none and the validator bounds every field.
No model reads it. Keyed on `topic`: the newest `published` is the record (the same digest is the
same bytes; a new digest of the topic replaces the old one), so a retry or an older copy changes
nothing and the calendar never shows a topic twice.
"""

import json
import re
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi.models import Event, SourceType, User

TYPE = "application/vnd.hm.news+json"
MAX_BYTES = 64 * 1024   # the carrier's own cap (spec §11)
SOURCE_REF = "hm-news"  # the rows this module owns: (UI, SOURCE_REF, topic)
# The note a receiver shows wherever it shows machine-written text (spec §11), kept with the
# text because the calendar shows an event's description and nothing beside it.
MACHINE_NOTE = "Summary written by a model."
_KEYS = ("schema", "topic", "kind", "headline", "summary", "facts", "where", "who", "published",
         "language", "machine_written", "sources")


_URI = re.compile(r"^hm://([a-z][a-z0-9]{1,23})/([a-z][a-z0-9_-]{0,31})/([A-Za-z0-9._-]{1,64})$")
_KIND = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_LANG = re.compile(r"^[a-z]{2}$")
_URL = re.compile(r"https?://[^\s]{1,2000}")


def errors(doc) -> list[str]:
    """The rules of `hmcontract.news_errors`. The validator is vendored for the gate tools and CI,
    not shipped in the image, so the rules are repeated here; tests/test_news_ingest.py runs both
    over the same cases, which keeps the two from drifting apart."""
    if not isinstance(doc, dict):
        return ["$: expected an object"]
    errs = []
    if doc.get("schema") != "hm-news/1":
        errs.append("$.schema: expected hm-news/1")
    if not isinstance(doc.get("topic"), str) or not _URI.match(doc["topic"]):
        errs.append("$.topic: expected hm://<app>/<kind>/<id>")
    for k, hi in (("headline", 200), ("summary", 1200)):
        v = doc.get(k)
        if not isinstance(v, str) or not 1 <= len(v) <= hi:
            errs.append(f"$.{k}: expected a string of 1 to {hi} characters")
    if not isinstance(doc.get("language"), str) or not _LANG.fullmatch(doc["language"]):
        errs.append("$.language: expected a language code")
    if doc.get("machine_written") not in (True, False):
        errs.append("$.machine_written: expected a boolean")
    if type(doc.get("published")) is not int or doc["published"] < 0:
        errs.append("$.published: expected unix seconds")
    if "kind" in doc and not (isinstance(doc["kind"], str) and _KIND.fullmatch(doc["kind"])):
        errs.append("$.kind: expected a lowercase kind word")
    if doc.get("where") is not None and not (isinstance(doc["where"], str) and 1 <= len(doc["where"]) <= 100):
        errs.append("$.where: expected null or a string of at most 100 characters")
    for k, n, hi in (("facts", 6, 400), ("who", 5, 100)):
        v = doc.get(k, [])
        if not isinstance(v, list) or len(v) > n or any(not isinstance(x, str) or not 1 <= len(x) <= hi for x in v):
            errs.append(f"$.{k}: expected at most {n} strings of at most {hi} characters")
    src = doc.get("sources")
    if not isinstance(src, list) or not 1 <= len(src) <= 20:
        return errs + ["$.sources: expected 1 to 20 sources"]
    for i, x in enumerate(src):
        at = f"$.sources[{i}]"
        if not isinstance(x, dict) or set(x) != {"title", "url", "feed"}:
            errs.append(f"{at}: expected exactly title, url and feed")
            continue
        if not isinstance(x["url"], str) or not _URL.fullmatch(x["url"]):
            errs.append(f"{at}.url: expected an http(s) address")
        for k in ("title", "feed"):
            if not isinstance(x[k], str) or len(x[k]) > 200:
                errs.append(f"{at}.{k}: expected a string of at most 200 characters")
    return errs


def parse(content: bytes) -> dict:
    """The carrier's known fields, or HTTP 413/400: nothing is stored on a refusal."""
    if len(content) > MAX_BYTES:
        raise HTTPException(413, "a news carrier is at most 64 KiB")
    try:
        doc = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise HTTPException(400, "not UTF-8 JSON")
    bad = errors(doc)
    if bad:
        raise HTTPException(400, "not an hm-news/1 carrier: " + "; ".join(bad[:5]))
    return {k: doc[k] for k in _KEYS if k in doc}  # a key outside the list is ignored


def _text(news: dict) -> str:
    parts = [news["summary"]]
    if news.get("facts"):
        parts.append("\n".join("- " + f for f in news["facts"]))
    if news.get("who"):
        parts.append(", ".join(news["who"]))
    parts.append("\n".join(f"{s['title'] or s['feed']} ({s['feed']}): {s['url']}"
                           for s in news["sources"]))
    if news["machine_written"]:
        parts.append(MACHINE_NOTE)
    return "\n\n".join(parts)


def _apply(row: Event, news: dict) -> None:
    row.title = news["headline"]
    row.description = _text(news)
    row.location = news.get("where")
    row.dtstart = datetime.fromtimestamp(news["published"], timezone.utc)
    row.dtend = None
    row.all_day = False
    row.raw_payload = news


async def file_topic(session: AsyncSession, user: User, news: dict) -> tuple[Event, bool]:
    """The person's event for this topic, and whether it was written now. An equal or older
    `published` leaves the stored record alone. Caller commits."""
    row = (await session.execute(select(Event).where(
        Event.owner_id == user.id, Event.source_type == SourceType.UI,
        Event.source_ref == SOURCE_REF, Event.source_event_key == news["topic"]))).scalar_one_or_none()
    if row is None:
        row = Event(owner_id=user.id, source_type=SourceType.UI, source_ref=SOURCE_REF,
                    source_event_key=news["topic"], human_edited=False)
        _apply(row, news)
        session.add(row)
        await session.flush()
        return row, True
    if news["published"] <= int((row.raw_payload or {}).get("published", 0)):
        return row, False
    _apply(row, news)
    return row, True
