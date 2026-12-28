"""Schedule extraction: one call through HMC's gateway, errors that say so (1.1.0).

What the 1.0.0 clients got wrong, and the rule that replaced each:

- Every failure returned []. A model that was down, a wrong key and a
  timeout all read as "nothing found in this document", so a person was told
  their school letter held no dates. Now a failed call raises LLMUnavailable,
  it is logged, and every channel says "model unavailable".
- One item that failed validation dropped the whole answer. Now it drops only
  itself.
- Ollama in JSON mode answers with an OBJECT, never a bare array, so
  `{"items": [...]}` (or `{"events": [...]}`) was read as one item with no
  title and discarded. Every answer goes through `unwrap()`.
- The model was never told what day it was or which zone the family lives
  in, so "next Tuesday at 18:00" had nothing to resolve against. The prompt
  now carries the reference date and zone, and asks for LOCAL wall clocks
  plus an IANA zone; the server makes the instant (hmbi.timeutil.to_utc).

THE APP HOLDS NO PROVIDER CODE AND NO KEY (contract 2.19, 2.20). It names the purpose
`text.extract` and a job; HMC picks the model, holds the key, climbs its ladder when an answer is
unusable and meters the call. The app climbs further (`gateway().climb`) only when an answer
passes JSON but fails its own check: nothing usable in the items it holds. Why: a second,
app-side provider path would be a second place for a key and a second answer to "which model".
"""

import asyncio
import hashlib
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Optional

from pydantic import BaseModel, Field, ValidationError, field_validator

from hmbi import hmai, home
from hmbi.config import settings
from hmbi.recurrence import BadRule, check_rrule
from hmbi.timeutil import valid_zone, zone

logger = logging.getLogger(__name__)

PURPOSE = "text.extract"
LOCAL = "ollama"
HOSTED = frozenset({"openai", "anthropic", "gemini"})
MAX_ITEMS = 50


class LLMUnavailable(Exception):
    """The model could not be asked, or its answer could not be read.
    `state` is "off" (the purpose is off in HMC), "unconfigured" (HMC refused the app or holds
    no key) or "unreachable" (asked, and it failed): hmkit blocks/llm.md, say which."""

    def __init__(self, message: str, state: str = "unreachable"):
        super().__init__(message)
        self.state = state


def gateway() -> hmai.Gateway:
    """HMC's gateway for this app: HMBI_HMC_URL and HMBI_HMC_APP_KEY, the values hmstate reads.
    Built per call: it holds nothing, and a test replaces this function. Both values are required
    to start (hmbi/runtime.py), so a missing one here is a test or a broken pod: said as what it is."""
    try:
        return hmai.from_env("HMBI")
    except KeyError as e:
        raise LLMUnavailable(f"{e.args[0]} is not set: no way to reach HMC's gateway", "unconfigured") from None


def job_id(*parts: bytes | str) -> str:
    """The work item's id on HMC's meter: a hash of what is read, so a person's "read again" is the
    same job (contract 2.19: at most 128 characters)."""
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode() if isinstance(part, str) else part)
        h.update(b"\0")
    return h.hexdigest()


def failure(e: hmai.Error) -> LLMUnavailable:
    """What a gateway error is called here: the states the channels already say."""
    if isinstance(e, hmai.NoModel):
        return LLMUnavailable("reading documents is off in HMC's Models", "off")
    if isinstance(e, hmai.Refused):
        logger.warning("HMC's gateway refused the app: %s", e)
        return LLMUnavailable(f"HMC refused the call: {e}", "unconfigured")
    logger.warning("model call through HMC failed: %s: %s", type(e).__name__, e)
    return LLMUnavailable(f"the model did not answer: {e}")


async def ask(input: dict, job: str, check) -> dict:
    """One call through the ladder (hmai.Gateway.climb), on a thread: the client blocks. The
    accepted answer, or LLMUnavailable. `check(answer)` is "" to accept, else a few words naming
    what is wrong, and HMC is asked again one rung up."""
    try:
        got = await asyncio.to_thread(gateway().climb, PURPOSE, input, job, check)
    except hmai.Error as e:
        raise failure(e) from None
    if got["answer"] is None:
        logger.warning("model answer not accepted: %s", got["why"])
        raise LLMUnavailable(f"the model's answer was not usable: {got['why']}")
    return got["answer"]


# ---------------------------------------------------------------- the item

class ExtractedItem(BaseModel):
    """One thing a model found. Times are local wall clocks in `timezone`."""
    type: str
    title: str = Field(min_length=1, max_length=500)
    description: Optional[str] = Field(None, max_length=10000)
    location: Optional[str] = Field(None, max_length=500)
    dtstart: Optional[str] = None
    dtend: Optional[str] = None
    due_date: Optional[str] = None
    timezone: str = ""
    all_day: bool = False
    rrule: Optional[str] = None
    lesson: bool = False            # set by timetable_items only: a model's own is dropped (_unmarked)
    date_text: Optional[str] = None  # the document's words for the day (on_their_weekdays)
    confidence: int = Field(80, ge=0, le=100)

    @field_validator("type")
    @classmethod
    def _type(cls, v: str) -> str:
        v = (v or "").strip().lower()
        if v not in ("event", "task"):
            raise ValueError("type must be event or task")
        return v

    @field_validator("dtstart", "dtend", "due_date")
    @classmethod
    def _wall(cls, v):
        """A local wall clock "YYYY-MM-DDTHH:MM". An offset the model added
        anyway is dropped with the time kept as written: the prompt asked for
        local time, and a model that appends "Z" to 18:00 means 18:00."""
        if v in (None, ""):
            return None
        try:
            dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(f"not a date: {v}")
        return dt.replace(tzinfo=None).isoformat(timespec="minutes")

    @field_validator("rrule")
    @classmethod
    def _rrule(cls, v):
        try:
            return check_rrule(v)
        except BadRule:
            return None  # the item is still worth reviewing without its rule


def _timetable(content: str) -> Optional[dict]:
    """The transcribed grid, when the model answered with one."""
    try:
        data = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip()))
    except json.JSONDecodeError:
        return None
    table = data.get("timetable") if isinstance(data, dict) else None
    return table if isinstance(table, dict) else None


def unwrap(content: str) -> list:
    """The list of items in a model's answer: a bare array, or an object
    holding one under any key, or a single item object. Code fences are
    stripped; anything else is LLMUnavailable."""
    text = content.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if fence:
        text = fence.group(1)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise LLMUnavailable("the model's answer is not JSON") from None
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        if "title" in data and "type" in data:
            return [data]
        for v in data.values():
            if isinstance(v, list):
                return v
        return []
    raise LLMUnavailable("the model's answer is not a list")


# ---------------------------------------------------------------- timetables
# A model reading a timetable photo into events got the grid wrong in every
# run (gpt-4.1-mini, 2026-11-15: a lesson merged across another subject, a
# day ending in a row that was empty), while transcribing the same picture as
# a table was exact in three runs of three. So the model transcribes and this
# code builds the weekly events.

_DAYS = {"mo": 0, "di": 1, "tu": 1, "mi": 2, "we": 2, "do": 3, "th": 3, "fr": 4,
         "sa": 5, "so": 6, "su": 6, "пн": 0, "по": 0, "вт": 1, "ср": 2, "чт": 3,
         "че": 3, "пт": 4, "пя": 4, "сб": 5, "су": 5, "вс": 6, "во": 6}
_BYDAY = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
_SPAN = re.compile(r"(\d{1,2})[.:h](\d{2})\s*[-–—]\s*(\d{1,2})[.:h](\d{2})")
MERGE_GAP = 20  # minutes: a break between two periods of one subject


def _weekday(header) -> Optional[int]:
    return _DAYS.get(str(header or "").strip().lower()[:2])


def _span(cell) -> Optional[tuple[int, int]]:
    m = _SPAN.search(str(cell or ""))
    if not m:
        return None
    h1, m1, h2, m2 = map(int, m.groups())
    if h1 > 23 or h2 > 23 or m1 > 59 or m2 > 59 or h2 * 60 + m2 <= h1 * 60 + m1:
        return None
    return h1 * 60 + m1, h2 * 60 + m2


def timetable_items(table: dict, tz: str, now: datetime) -> list[dict]:
    """Weekly events from a transcribed grid: one per lesson, adjacent periods
    of one subject merged, the first on that weekday on or after today, no
    end (the review card sets one)."""
    columns = table.get("columns") or []
    rows = [r for r in table.get("rows") or [] if isinstance(r, list)]
    days = {i: d for i, h in enumerate(columns) if (d := _weekday(h)) is not None}
    timecol = next((i for i in range(len(columns)) if i not in days
                    and any(_span(r[i]) for r in rows if i < len(r))), None)
    if not days or timecol is None:
        return []
    today = now.astimezone(zone(tz)).date()
    out = []
    for col, day in days.items():
        first = today + timedelta(days=(day - today.weekday()) % 7)
        lessons, lesson = [], None
        for row in rows:
            span = _span(row[timecol]) if timecol < len(row) else None
            if span is None:
                continue
            subject = str(row[col] or "") if col < len(row) else ""
            subject = re.sub(r"\s*/\s*", "/", " ".join(subject.split()))  # "Eth/ Reli"
            if lesson and subject == lesson[0] and span[0] - lesson[2] <= MERGE_GAP:
                lesson[2] = span[1]
                continue
            lesson = [subject, span[0], span[1]] if subject else None
            if lesson:
                lessons.append(lesson)
        for title, start, end in lessons:
            out.append({"type": "event", "title": title, "timezone": tz, "confidence": 90,
                        "dtstart": f"{first}T{start // 60:02d}:{start % 60:02d}",
                        "dtend": f"{first}T{end // 60:02d}:{end % 60:02d}",
                        "rrule": f"FREQ=WEEKLY;BYDAY={_BYDAY[day]}", "lesson": True})
    return out


# ---------------------------------------------------------------- weekdays
# A small model gets the day a weekday falls on wrong and says so with full confidence. Copying the
# word is something it does well, so it quotes and this code counts the days.

_DAY_NAMES = (("montag", "monday", "понедельник"), ("dienstag", "tuesday", "вторник"),
              ("mittwoch", "wednesday", "среда", "среду", "среды"), ("donnerstag", "thursday", "четверг"),
              ("freitag", "friday", "пятница", "пятницу", "пятницы"),
              ("samstag", "sonnabend", "saturday", "суббота", "субботу", "субботы"),
              ("sonntag", "sunday", "воскресенье", "воскресенья"))
_DAY_OF = {name: n for n, names in enumerate(_DAY_NAMES) for name in names}
_DAY_WORD = re.compile(r"\b(" + "|".join(_DAY_OF) + r")\b", re.I)
_MONTH = (r"(?:jan|feb|mär|mar|apr|mai|may|jun|jul|aug|sep|okt|oct|nov|dez|dec"
          r"|янв|фев|мар|апр|мая|июн|июл|авг|сен|окт|ноя|дек)")
_PRINTED = re.compile(r"\b\d{4}-\d\d-\d\d\b"
                      r"|(?<![\d.:])(?:0?[1-9]|[12]\d|3[01])\s?[./]\s?(?:0?[1-9]|1[0-2])(?!\d)(?!\s*(?:uhr|h\b|[-–]\s*\d))"
                      rf"|\b\d{{1,2}}(?:\.|st|nd|rd|th)?\s+{_MONTH}|\b{_MONTH}\w*\.?\s+\d{{1,2}}\b", re.I)


def _named_day(words: str) -> Optional[int]:
    """The one weekday these words name; None for none, several, or a printed date, which decides."""
    days = {_DAY_OF[w.lower()] for w in _DAY_WORD.findall(words or "")}
    return days.pop() if len(days) == 1 and not _PRINTED.search(words) else None


def on_their_weekdays(items: list[dict], text: str, now: datetime) -> list[dict]:
    """Each item moved to the weekday its document names, when the model put it on another: the
    nearest such day that is not past. `text` stands in for a missing quote when it holds one item."""
    for item in items:
        quote = item.pop("date_text", None)
        if item.get("rrule"):
            continue
        day = _named_day(quote if quote else text if len(items) == 1 else "")
        key = "dtstart" if item["type"] == "event" else "due_date"
        if day is None or not item.get(key):
            continue
        at = datetime.fromisoformat(item[key])
        ahead = (day - at.weekday()) % 7
        if not ahead:
            continue
        today = now.astimezone(zone(item["timezone"])).date()
        back = at + timedelta(days=ahead - 7)
        moved = back if 7 - ahead < ahead and back.date() >= today else at + timedelta(days=ahead)
        logger.info("extracted item moved %+d days to the weekday the document names", (moved - at).days)
        for k in (key, "dtend"):
            if item.get(k):
                item[k] = (datetime.fromisoformat(item[k]) + (moved - at)).isoformat(timespec="minutes")
    return items


def _unmarked(raw: list) -> list:
    """A model's items without `lesson`: only a transcribed timetable makes one."""
    return [{k: v for k, v in o.items() if k != "lesson"} if isinstance(o, dict) else o for o in raw]


def validate(raw: list, default_tz: str) -> list[dict]:
    """Each valid item as a dict; an invalid one is logged and dropped alone."""
    out = []
    for n, obj in enumerate(raw[:MAX_ITEMS]):
        if not isinstance(obj, dict):
            continue
        try:
            item = ExtractedItem(**obj)
        except ValidationError as e:
            logger.info("extracted item %d dropped: %s", n, e.errors()[0].get("msg"))
            continue
        if item.type == "event" and not item.dtstart:
            logger.info("extracted item %d dropped: an event without a start", n)
            continue
        d = item.model_dump()
        if d["date_text"] is None:
            del d["date_text"]
        d["timezone"] = item.timezone if valid_zone(item.timezone or "") else default_tz
        out.append(d)
    return out


# ---------------------------------------------------------------- the prompt

KIND_HINTS = {
    "travel_confirmation": "Travel confirmation: one event per leg or stay; booking numbers in the description; the local time of each place.",
    "school_schedule": "School note or timetable: homework is a task with a due_date; a lesson is an event; a standing weekly lesson gets an rrule.",
    "sports_schedule": "Sports schedule: trainings and matches are events with the venue as location; a weekly training gets an rrule.",
    "appointment": "Appointment notice: one event, who or what in the title.",
    "recurring_rule": "A standing commitment: give the first occurrence and an RFC 5545 rrule.",
}


def classify_kind_locally(text: str) -> str:
    """Keyword classification, no model (blocks/llm.md: deterministic first)."""
    t = text.lower()
    if any(w in t for w in ("flight", "ticket", "boarding", "gate", "reservation", "booked")):
        return "travel_confirmation"
    if any(w in t for w in ("timetable", "homework", "lesson", "exam", "teacher", "school",
                            "stundenplan", "hausaufgabe", "schule", "расписание")):
        return "school_schedule"
    if any(w in t for w in ("training", "match", "fixture", "tournament", "coach")):
        return "sports_schedule"
    if any(w in t for w in ("appointment", "doctor", "dentist", "consultation")):
        return "appointment"
    if any(w in t for w in ("every monday", "every week", "weekly", "every day", "regularly")):
        return "recurring_rule"
    return "other"


def system_prompt(tz: str, now: datetime) -> str:
    local = now.astimezone(zone(tz))
    days = ", ".join(f"{local + timedelta(days=n):%a %Y-%m-%d}" for n in range(1, 15))
    return f"""You extract calendar events and tasks from a document.
Today is {local.strftime('%A %Y-%m-%d')}, local time {local.strftime('%H:%M')}, time zone {tz}.
The next days: {days}.
Resolve relative dates ("next Tuesday", "tomorrow") against today.
{home.prompt_line()}
Answer with JSON only: {{"items": [ ... ]}}. Each item:
- type: "event" (has a start time or date) or "task" (something to do, maybe by a date)
- title: short, in the document's language
- description, location: string or null
- dtstart, dtend (events), due_date (tasks): LOCAL wall clock "YYYY-MM-DDTHH:MM", no offset, or null
- timezone: IANA zone of those times; {tz} unless the document names another place's time
- date_text: the document's own words for that day, copied exactly ("Mittwoch", "Do 24.12.", "tomorrow"), or null
- all_day: true when only a date is given (use T00:00)
- rrule: RFC 5545 rule without "RRULE:" if it repeats (DAILY, WEEKLY, MONTHLY or YEARLY), else null
- confidence: 0-100

A weekly timetable (weekdays across, times down, a subject in each cell) is
not read into items. Answer {{"timetable": {{"columns": [each header, left to
right], "rows": [[each cell, left to right], ...]}}}} instead: every row and
column transcribed exactly, "" for an empty cell, nothing merged or
interpreted.

Nothing to extract: {{"items": []}}. No explanations."""


def user_prompt(text: str) -> str:
    kind = classify_kind_locally(text)
    hint = f"Hint: {KIND_HINTS[kind]}\n\n" if kind in KIND_HINTS else ""
    return f"{hint}Document:\n{text}"


IMAGE_PROMPT = "Document: the attached picture. Read it as it is laid out; a table is read by its rows and columns."


def sees_images(provider: str) -> bool:
    """A hosted backend takes the picture itself; a local one is read through OCR instead: a text
    model there answers an image with nothing."""
    return provider in HOSTED


# ---------------------------------------------------------------- the call

async def extract(provider: str, text: str, tz: Optional[str] = None, now: Optional[datetime] = None,
                  image: Optional[tuple[bytes, str]] = None) -> list[dict]:
    """Items found in `text` by one gateway call. Raises LLMUnavailable; never answers [] for a
    failure. Each item carries `provider` and `extracted_by` (the model), taken from the answer's
    `model` (`backend/model`), which the review card shows; `provider` is the held backend when
    the answer names none. `image` (bytes, media type) is sent as the document itself to a
    backend that sees_images(); `text` is then ignored."""
    from hmbi.timeutil import utcnow
    tz = tz or settings.tz
    now = now or utcnow()
    if image is not None and not sees_images(provider):
        raise LLMUnavailable(f"{provider} does not read pictures", "unconfigured")
    user = IMAGE_PROMPT if image is not None else user_prompt(text)
    inp = {"system": system_prompt(tz, now), "prompt": user, "format": "json"}
    if image is not None:
        inp["images"] = [image[0]]
    found: dict = {}

    def check(r: dict) -> str:
        content = r.get("output") or ""
        try:
            table = _timetable(content)
            raw = None if table is not None else unwrap(content)
        except LLMUnavailable as e:
            return str(e)
        items = (validate(timetable_items(table, tz, now), tz) if table is not None
                 else on_their_weekdays(validate(_unmarked(raw), tz), "" if image is not None else text, now))
        if raw and not items:
            return "no item passed validation"   # the model found something, none of it usable
        found["items"] = items
        return ""

    answer = await ask(inp, job_id(PURPOSE, image[0] if image is not None else text), check)
    backend, _, name = (answer.get("model") or "").partition("/")
    for item in found["items"]:
        item["provider"] = backend if name else provider
        item["extracted_by"] = name or backend or provider
    return found["items"]
