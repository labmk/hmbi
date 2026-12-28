"""One ingest pipeline for every channel (rework stage B, 1.1.0).

Upload, Telegram and the watched folder all call `ingest_document` (bytes
with a name) or `ingest_text`; a link is fetched and then goes the same way.
Up to 1.0.0 each channel had its own copy of "read this, extract, save", and
they had drifted: the folder never checked the provider policy, Telegram
dropped a photo's caption, and all three turned a model failure into "nothing
found".

The outcome of an ingest is one of three things, never confused:
- proposals were queued (the list of what was queued);
- the document holds nothing with a date ([]);
- the model could not be asked (LLMUnavailable, raised to the channel, which
  says so to the person: `model: unreachable` on upload, a reply on Telegram, a retry for
  the folder).

Nothing here writes an event or a task. blocks/llm.md: the model proposes,
a person accepts (hmbi/api/review.py).
"""

import io
import json
import logging
from pathlib import Path
from typing import Optional

from bs4 import BeautifulSoup
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi import policy, purposes
from hmbi.config import settings
from hmbi.llm import (HOSTED, LOCAL, LLMUnavailable, extract, sees_images,
                      timetable_items, validate)
from hmbi.models import Proposal, SourceType
from hmbi.netguard import BlockedURL, fetch_public
from hmbi.timeutil import utcnow

logger = logging.getLogger(__name__)

MAX_TEXT = 15000
MAX_PDF_PAGES = 50
ICS_EXT = {".ics", ".ical"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tiff", ".tif", ".heic", ".heif", ".webp", ".bmp"}
TEXT_EXT = {".txt", ".md"}
HTML_EXT = {".html", ".htm"}

# Decompression bombs: a 40-megapixel ceiling is a phone photo with room to
# spare. Pillow's own default is ~179 MP (review 2026-09-23).
try:
    from PIL import Image as _Image
    _Image.MAX_IMAGE_PIXELS = 40_000_000
except ImportError:
    pass


class ProviderRefused(Exception):
    """A hosted provider was asked for while hosted models are switched off."""


class Unreadable(Exception):
    """The file is of a kind this app does not read."""


# ---------------------------------------------------------------- provider

async def resolve_provider(session: AsyncSession, user, requested: Optional[str], *, strict: bool = False) -> str:
    """The one provider this ingest runs on. No chain, no fallback.

    An explicit request (the upload form) for a hosted model while hosted
    models are off is REFUSED: the form should not have offered it. With no
    request the household's `text.extract` purpose decides (HMC's Models), and
    until HMC has answered it is local, which is the direction where nothing
    leaves the house. Nobody has a provider of their own (2.04.0), so there is
    no stored default left to fall back from; `strict` and `user` stay so the
    callers do not change.
    """
    explicit = requested not in (None, "", "auto")
    held = purposes.held()
    if held is not None:
        return _held_provider(held, requested if explicit else None)
    if not explicit:
        return LOCAL
    name = requested
    if name != LOCAL and name not in HOSTED:
        raise ProviderRefused(f"unknown provider: {name}")
    if name in HOSTED and not policy.get("hosted_llm_allowed"):
        raise ProviderRefused("hosted models are switched off in HMC's settings")
    return name


def _held_provider(held: dict, requested: Optional[str]) -> str:
    """The provider while HMC holds `text.extract` (hmbi/purposes.py): the
    household's choice for everyone, `none` as reading off, and hosted models
    off in HMC's settings still refusing a cloud backend."""
    name = held["backend"]
    if name == "none":
        raise LLMUnavailable("reading documents is off in HMC's Models", "off")
    if requested is not None and requested != name:
        raise ProviderRefused(f"the model is chosen in HMC's Models: {name}")
    if name in HOSTED and not policy.get("hosted_llm_allowed"):
        raise LLMUnavailable("hosted models are switched off in HMC's settings", "unconfigured")
    return name


# ---------------------------------------------------------------- reading


def read_pdf(data: bytes) -> tuple[str, list[dict]]:
    """The text of at most 50 pages or MAX_TEXT characters, and the weekly
    timetables among those pages as transcribed grids (llm.timetable_items).
    A timetable page is left out of the text: read as text its columns are
    lost (a parents' evening deck, 2026-11-15: Tuesday's last lesson moved to
    Monday), and the model would make it into one week of dated lessons."""
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    text, tables = "", []
    for n, page in enumerate(reader.pages):
        if n >= MAX_PDF_PAGES or len(text) > MAX_TEXT:
            break
        grid = page_timetable(page)
        if grid is not None:
            tables.append(grid)
        else:
            text += (page.extract_text() or "") + "\n"
    return text[:MAX_TEXT], tables


def page_timetable(page) -> Optional[dict]:
    """A page's weekly timetable from where its words stand, or None. The
    header row names three or more weekdays; every word below it belongs to
    the column whose header centre is nearest its own. A slide's table is
    text with positions, so this needs no model and reads it exactly."""
    from hmbi.llm import _span, _weekday
    words = []

    def visit(t, cm, tm, _font, size):
        if t.strip():
            x = cm[0] * tm[4] + cm[2] * tm[5] + cm[4]
            y = cm[1] * tm[4] + cm[3] * tm[5] + cm[5]
            em = abs((size or 10) * (tm[0] or 1) * (cm[0] or 1))
            words.append((y, x, t, em))
    try:
        page.extract_text(visitor_text=visit)
    except Exception:  # pypdf on a malformed page: read it as text instead
        return None
    lines: list[list] = []
    for w in sorted(words, key=lambda w: -w[0]):
        if lines and abs(lines[-1][0][0] - w[0]) <= w[3] * 0.5:
            lines[-1].append(w)
        else:
            lines.append([w])
    for i, line in enumerate(lines):
        line.sort(key=lambda w: w[1])
        if sum(_weekday(w[2]) is not None and len(w[2].strip()) > 1 for w in line) < 3:
            continue
        centres = [x + len(t.strip()) * em / 4 for _, x, t, em in line]
        rows = []
        for below in lines[i + 1:]:
            cells: list[list] = [[] for _ in line]
            for w in sorted(below, key=lambda w: w[1]):
                mid = w[1] + len(w[2].strip()) * w[3] / 4
                cells[min(range(len(line)), key=lambda c: abs(centres[c] - mid))].append(w)
            rows.append([_join(c) for c in cells])
        if sum(any(_span(c) for c in r) for r in rows) < 2:
            return None
        return {"columns": [" ".join(w[2].split()) for w in line], "rows": rows}
    return None


def _join(words: list) -> str:
    """One cell's words in reading order; a word that starts where the one
    before it ends ("Reli/" "Eth") joins without a space."""
    out, end = "", None
    for _, x, t, em in words:
        t = t.strip()  # pypdf pads a run it thinks follows a gap
        if out and end is not None and x - end > em * 0.25:
            out += " "
        out += t
        end = x + len(t) * em / 2
    return " ".join(out.split())


def text_from_html(html: str) -> str:
    """Visible text, with any schema.org Event JSON-LD put first."""
    soup = BeautifulSoup(html, "html.parser")
    structured = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        for obj in data if isinstance(data, list) else [data]:
            if isinstance(obj, dict) and obj.get("@type") in ("Event", "Schedule"):
                structured.append(json.dumps(obj, ensure_ascii=False))
    for tag in soup(["script", "style", "nav", "footer", "header"]):
        tag.decompose()
    text = soup.get_text(separator="\n", strip=True)
    return "\n\n".join([*structured, text])[:MAX_TEXT]


def text_from_image(data: bytes) -> str:
    """OCR in English, German and Russian. Tesseract missing is Unreadable,
    not an empty page. The binary counts too: up to 1.25 the image had the
    Python wrapper and no tesseract, and every photo was a 500."""
    try:
        from PIL import Image
        import pytesseract
    except ImportError:
        raise Unreadable("OCR is not installed") from None
    image = Image.open(io.BytesIO(data)).convert("L")
    try:
        return pytesseract.image_to_string(image, lang="eng+deu+rus")[:MAX_TEXT]
    except pytesseract.TesseractNotFoundError:
        raise Unreadable("OCR is not installed") from None


VISION_EDGE = 2048


def picture_for_model(data: bytes) -> tuple[bytes, str]:
    """A photo as a model is sent it: upright, at most VISION_EDGE pixels on
    the long edge, JPEG. A 12-megapixel phone photo is 4 MB and over
    Anthropic's 5 MB once base64; the grid of a timetable reads the same."""
    from PIL import Image, ImageOps
    try:
        image = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    except Exception:
        raise Unreadable("not a picture HMbi can open") from None
    image.thumbnail((VISION_EDGE, VISION_EDGE))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    return out.getvalue(), "image/jpeg"


def kind_of(filename: str, content_type: str = "") -> str:
    ext = Path(filename or "").suffix.lower()
    ct = (content_type or "").lower()
    if ext in ICS_EXT or "calendar" in ct:
        return "ics"
    if ext == ".pdf" or "pdf" in ct:
        return "pdf"
    if ext in IMAGE_EXT or ct.startswith("image/"):
        return "image"
    if ext in HTML_EXT or "html" in ct:
        return "html"
    if ext in TEXT_EXT or ct.startswith("text/"):
        return "text"
    raise Unreadable(f"not a kind of file HMbi reads: {Path(filename or '').suffix or ct or 'unknown'}")


# ---------------------------------------------------------------- proposals

_ITEM_FIELDS = ("title", "description", "location", "dtstart", "dtend", "timezone",
                "due_date", "rrule", "exdates", "rdates", "all_day", "lesson", "closing", "confidence",
                "uid", "recurrence_id")


async def save_extracted_item(session: AsyncSession, user, item: dict,
                              source_type: SourceType, source_ref: Optional[str]) -> Optional[Proposal]:
    """Queue one item for review (caller commits). Times in `item` are local
    wall clocks in item["timezone"], which is what the review form edits."""
    kind = "event" if item.get("type") == "event" else "task"
    if kind == "event" and not item.get("dtstart"):
        return None
    fields = {k: item.get(k) for k in _ITEM_FIELDS}
    fields["title"] = (fields.get("title") or "Untitled")[:500]
    fields["timezone"] = fields.get("timezone") or settings.tz
    p = Proposal(owner_id=user.id, kind=kind, status="pending", item=fields,
                 raw_payload=item, provider=item.get("provider") or LOCAL,
                 model=item.get("extracted_by"), source_type=source_type,
                 source_ref=(source_ref or "")[:255] or None)
    session.add(p)
    return p


# ---------------------------------------------------------------- ingest

async def ingest_text(session: AsyncSession, user, text: str, source_type: SourceType,
                      source_ref: Optional[str], provider: Optional[str] = None,
                      image: Optional[tuple[bytes, str]] = None,
                      tables: Optional[list[dict]] = None) -> list[dict]:
    """Extract from text (or a picture, for a model that sees one) and queue
    what was found. Commits. Raises LLMUnavailable or ProviderRefused.

    `tables` are timetables a PDF carried as positioned text (read_pdf):
    built into weekly events by code, saved with what the model finds in the
    rest. The model is asked first, so a failure saves neither and a retry
    does not queue the timetable twice."""
    items = []
    if image is not None or text.strip():
        name = await resolve_provider(session, user, provider)
        items = await extract(name, text[:MAX_TEXT], image=image)
    for table in tables or []:
        for item in validate(timetable_items(table, settings.tz, utcnow()), settings.tz):
            items.append({**item, "provider": "pdf", "extracted_by": "timetable"})
    out = []
    for item in items:
        if await save_extracted_item(session, user, item, source_type, source_ref):
            out.append(item)
    await session.commit()
    return out


async def ingest_document(session: AsyncSession, user, filename: str, content: bytes,
                          content_type: str, source_type: SourceType,
                          source_ref: Optional[str] = None,
                          provider: Optional[str] = None,
                          via: Optional[str] = None) -> list[dict]:
    """Any file from any channel. An .ics becomes proposals without a model;
    everything else is read to text and extracted. Commits.

    The file is recorded as a document first (hmbi/documents.py, contract
    1.8), committed before the model is asked: a model that is down leaves
    the document and its feed line, and the retry finds the same row."""
    from hmbi import documents
    from hmbi.ical import queue_calendar_for_review
    ref = source_ref or Path(filename or "").name or None
    kind = kind_of(filename, content_type)
    await documents.record(session, user, filename, content, content_type,
                           via or documents.VIA.get(source_type, "ui"), ref)
    await session.commit()
    if kind == "ics":
        out = await queue_calendar_for_review(session, content, user, source_type, ref)
        await session.commit()
        return out
    # The provider is resolved before reading, so a refused hosted provider
    # is an error even for a file whose text turns out to be empty.
    name = await resolve_provider(session, user, provider)
    if kind == "pdf":
        text, tables = read_pdf(content)
        if tables:
            return await ingest_text(session, user, text, source_type, ref, name, tables=tables)
    elif kind == "image" and sees_images(name):
        # The picture itself, not its OCR: a timetable's columns are its
        # meaning, and OCR reads it as one line of subjects.
        return await ingest_text(session, user, "", source_type, ref, name,
                                 image=picture_for_model(content))
    elif kind == "image":
        text = text_from_image(content)
    elif kind == "html":
        text = text_from_html(content.decode("utf-8", errors="replace"))
    else:
        text = content.decode("utf-8", errors="replace")
    return await ingest_text(session, user, text, source_type, ref, name)


async def ingest_url(session: AsyncSession, user, url: str, source_type: SourceType,
                     provider: Optional[str] = None) -> list[dict]:
    """Follow a link somebody sent and ingest what it points at. Only public
    addresses are fetched (hmbi/netguard.py). A link that cannot be fetched
    is logged and yields nothing: it is the page that failed, not the model."""
    try:
        r = await fetch_public(url)
    except BlockedURL as e:
        logger.warning("link not fetched: %s", e)
        return []
    except Exception as e:
        logger.warning("link fetch failed: %s", type(e).__name__)
        return []
    name = Path(r.url.split("?", 1)[0]).name or "page.html"
    ct = r.content_type or "text/html"
    try:
        return await ingest_document(session, user, name, r.content, ct, source_type, url[:255], provider)
    except Unreadable:
        return await ingest_document(session, user, "page.txt", r.content, "text/plain",
                                     source_type, url[:255], provider)
