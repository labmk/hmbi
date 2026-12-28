"""PNG export of the wall dashboard: an SVG drawn here, rasterised by resvg.

There is no browser in this path. Chromium plus Playwright were ~0.5 GB of a
1.4 GB image for one picture, and a browser is the wrong tool for text that
arrives from Telegram, uploads, the watched folder and LLM extraction: every
string here is attacker-controllable. resvg parses SVG only, runs no script
and fetches nothing, so the escaping below is the whole attack surface
(hmbi#8, option C).
"""

import asyncio
import base64
import html as _html
import io
import logging
import re
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from hmbi.config import settings
from hmbi.database import get_session
from hmbi.models import Event, Task, User

logger = logging.getLogger(__name__)

# XML 1.0 refuses these even when escaped; one in a title would fail the parse
# and drop the export to the plain fallback.
_XML_INVALID = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


def _esc(value) -> str:
    """Escape a value for SVG text. Titles are attacker-controllable."""
    text = _XML_INVALID.sub("", "" if value is None else str(value))
    return _html.escape(text, quote=True)


# A wall display is at most 4K; anything larger is a render-cost attack, not a view.
MIN_WIDTH, MAX_WIDTH = 320, 3840
MIN_HEIGHT, MAX_HEIGHT = 240, 2160
VIEWS = ("calendar", "timeline", "school", "reminders", "workweek", "days", "month", "year")
DAY_SPANS = (1, 3, 5, 7)  # `days=` of view=days; 5 is the work week
MAX_ROWS = 10
RESVG_TIMEOUT = 20  # seconds

BG, CARD, LINE, TEXT, MUTED = "#1a1a1a", "#1f1f1f", "#333333", "#f5f5f5", "#737373"
ACCENT, OK = "#d32f2f", "#2e7d32"
FONT = "DejaVu Sans, Liberation Sans, sans-serif"

# `bwr` is for a three-colour e-paper tag (hmbi#101, the hmaut garden display):
# exactly black, white and red, no grey and no antialias, because the tag's
# dither turns a grey edge into a speckled one and small text stops reading.
PALETTES = {
    "dark": {"bg": BG, "card": CARD, "line": LINE, "text": TEXT, "muted": MUTED,
             "accent": ACCENT, "ok": OK},
    "bwr": {"bg": "#ffffff", "card": "#ffffff", "line": "#000000", "text": "#000000",
            "muted": "#000000", "accent": "#ff0000", "ok": "#000000"},
}
_BWR = ((255, 255, 255), (0, 0, 0), (255, 0, 0))


def clamp_size(width: int, height: int) -> tuple[int, int]:
    """Clamp an export size into the supported range."""
    return (min(max(int(width), MIN_WIDTH), MAX_WIDTH),
            min(max(int(height), MIN_HEIGHT), MAX_HEIGHT))


@dataclass
class Section:
    heading: str
    empty: str
    colour: str  # a palette role: "accent" or "ok"
    rows: list[tuple[str, str]] = field(default_factory=list)  # (title, right-hand text)


@dataclass
class WallData:
    view: str
    generated: str
    sections: list[Section]


WALL_DAYS = 14


async def get_wall_data(view: str = "calendar", user_id: int = 1, tz: str | None = None) -> WallData:
    """What the wall shows, in the viewer's zone: the next occurrences in
    start order (recurring events expanded), open tasks by due date, and the
    reminders of the last and next 24 hours.

    Up to 1.0.0 it listed event ROWS in insertion order with their UTC
    wall clock, so a weekly training showed its first-ever date and every
    time was an hour or two off."""
    from sqlalchemy import or_, select
    from hmbi.models import ReminderSend
    from hmbi import lessons
    from hmbi.timeutil import as_utc, to_local, utcnow, valid_zone

    tz = tz if tz and valid_zone(tz) else settings.tz
    now = utcnow()
    horizon = now + timedelta(days=WALL_DAYS)
    upcoming, tasks, sends = [], [], []
    async with get_session() as session:
        if await session.get(User, user_id):
            rows = (await session.execute(select(Event).where(
                Event.owner_id == user_id, Event.cancelled.is_(False),
                or_(Event.rrule.isnot(None), Event.rdates.isnot(None),
                    (Event.dtstart < horizon) & (Event.dtstart >= now - timedelta(days=31)))
            ))).scalars().all()
            closed = await lessons.closings(session, user_id)
            for e in rows:
                length = (as_utc(e.dtend) - as_utc(e.dtstart)) if e.dtend else timedelta(0)
                for occ, shown in lessons.expand(e, now - length, horizon, closed):
                    if shown is e or occ + (as_utc(shown.dtend) - as_utc(e.dtstart)) > now:
                        upcoming.append((occ, shown))  # starts from now - length: ongoing ones count
            upcoming.sort(key=lambda t: t[0])
            tasks = (await session.execute(select(Task).where(
                Task.owner_id == user_id, Task.completed.is_(False))
                .order_by(Task.due_date.is_(None), Task.due_date))).scalars().all()
            sends = (await session.execute(select(ReminderSend).where(
                ReminderSend.owner_id == user_id, ReminderSend.dismissed_at.is_(None),
                ReminderSend.fire_at >= now - timedelta(hours=24),
                ReminderSend.fire_at < now + timedelta(hours=24))
                .order_by(ReminderSend.fire_at))).scalars().all()

    return build_wall(view, upcoming, tasks, sends, tz, now)


def build_wall(view: str, upcoming: list, tasks: list, sends: list, tz: str, now: datetime) -> WallData:
    """The sections from loaded rows: (occurrence, event) pairs in order,
    open tasks, reminder sends. Pure, so the drawing is testable without a DB."""
    from hmbi.timeutil import to_local

    def when(dt, all_day=False) -> str:
        local = to_local(dt, tz)
        return local.strftime("%a %d.%m") if all_day else local.strftime("%a %d.%m %H:%M")

    return WallData(
        view=view,
        generated=to_local(now, tz).strftime("%Y-%m-%d %H:%M"),
        sections=[
            Section("Upcoming events", "No events", "accent",
                    [(e.title, when(occ, e.all_day)) for occ, e in upcoming[:MAX_ROWS]]),
            Section("Pending tasks", "No tasks", "ok",
                    [(t.title, f"Due {when(t.due_date)}" if t.due_date else "")
                     for t in tasks[:MAX_ROWS]]),
            Section("Reminders", "No reminders", "accent",
                    [(r.title, when(r.fire_at)) for r in sends[:MAX_ROWS]]),
        ],
    )


def _fit(text: str, px: float, size: float) -> str:
    """Truncate to roughly `px` wide. SVG has no wrapping; ~0.6em per glyph."""
    text = _XML_INVALID.sub("", str(text or "")).replace("\n", " ")
    budget = max(1, int(px / (size * 0.6)))
    return text if len(text) <= budget else text[: max(1, budget - 1)] + "…"


def _svg_open(width: int, height: int, palette: str) -> str:
    crisp = ' shape-rendering="crispEdges" text-rendering="optimizeSpeed"' if palette == "bwr" else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" font-family="{FONT}"{crisp}>')


def render_svg(data: WallData, width: int, height: int, palette: str = "dark") -> str:
    """Draw the dashboard as SVG. Pure: same data and size, same bytes."""
    P = PALETTES.get(palette, PALETTES["dark"])
    BG, CARD, LINE, TEXT, MUTED, ACCENT = (P[k] for k in ("bg", "card", "line", "text", "muted", "accent"))
    n = len(data.sections)
    cols = n if width >= 900 else 1
    # Scale against one 640px column, so a narrow stacked export is not drawn
    # at a third of the size its width allows.
    s = max(0.35, min(width / (640 * cols), height / 1080))
    pad = max(12.0, 32 * s)
    title_size, sub_size = 44 * s, 20 * s
    head_size, row_size = 28 * s, 22 * s
    row_h = row_size * 1.9

    out = [
        _svg_open(width, height, palette),
        f'<rect width="100%" height="100%" fill="{BG}"/>',
        f'<text x="{pad:.1f}" y="{pad + title_size:.1f}" font-size="{title_size:.1f}" '
        f'font-weight="700" fill="{ACCENT}">{_esc(_fit("HMbi · " + data.view.title(), width - 2 * pad, title_size))}</text>',
        f'<text x="{pad:.1f}" y="{pad + title_size + sub_size * 1.6:.1f}" font-size="{sub_size:.1f}" '
        f'fill="{MUTED}">Generated {_esc(data.generated)}</text>',
    ]

    top = pad + title_size + sub_size * 1.6 + pad
    gap = pad * 0.75
    card_w = (width - 2 * pad - gap * (cols - 1)) / cols
    rows_of_cards = -(-n // cols)
    card_h = (height - top - pad - gap * (rows_of_cards - 1)) / rows_of_cards

    for i, sec in enumerate(data.sections):
        x = pad + (i % cols) * (card_w + gap)
        y = top + (i // cols) * (card_h + gap)
        inner = pad * 0.75
        out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{card_w:.1f}" height="{card_h:.1f}" '
                   f'rx="{12 * s:.1f}" fill="{CARD}" stroke="{LINE}"/>')
        out.append(f'<text x="{x + inner:.1f}" y="{y + inner + head_size:.1f}" font-size="{head_size:.1f}" '
                   f'font-weight="700" fill="{ACCENT}">{_esc(_fit(sec.heading, card_w - 2 * inner, head_size))}</text>')

        body_top = y + inner + head_size + inner * 0.5
        fits = max(0, int((y + card_h - inner - body_top) // row_h))
        rows = sec.rows[:fits]
        if not rows:
            out.append(f'<text x="{x + card_w / 2:.1f}" y="{body_top + row_h:.1f}" font-size="{row_size:.1f}" '
                       f'text-anchor="middle" fill="{MUTED}">{_esc(sec.empty)}</text>')
            continue
        for j, (title, right) in enumerate(rows):
            base = body_top + j * row_h + row_size * 1.3
            right_w = len(right) * row_size * 0.6
            left_w = card_w - 2 * inner - right_w - (row_size if right else 0)
            out.append(f'<text x="{x + inner:.1f}" y="{base:.1f}" font-size="{row_size:.1f}" '
                       f'font-weight="600" fill="{TEXT}">{_esc(_fit(title, left_w, row_size))}</text>')
            if right:
                out.append(f'<text x="{x + card_w - inner:.1f}" y="{base:.1f}" font-size="{row_size:.1f}" '
                           f'text-anchor="end" fill="{P[sec.colour]}">{_esc(right)}</text>')
            if j < len(rows) - 1:
                ly = body_top + (j + 1) * row_h
                out.append(f'<line x1="{x + inner:.1f}" y1="{ly:.1f}" x2="{x + card_w - inner:.1f}" '
                           f'y2="{ly:.1f}" stroke="{LINE}"/>')

    out.append("</svg>")
    return "\n".join(out)


# ---- work week (hmbi#101) ---------------------------------------------------

WEEKDAYS = {
    "en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
    "de": ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"),
    "ru": ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"),
}
WEEK_WORD = {"en": "Week", "de": "KW", "ru": "Неделя"}
EMPTY_DAY = "–"


@dataclass
class WeekItem:
    time: str  # "" for an all-day item; "08:00–09:30" when the end is known
    title: str
    start: int | None = None  # minutes after local midnight; None all-day
    end: int | None = None    # None when unknown; 1440 when it runs past midnight


@dataclass
class WeekDay:
    label: str
    today: bool
    all_day: list[WeekItem] = field(default_factory=list)
    timed: list[WeekItem] = field(default_factory=list)


@dataclass
class WeekData:
    title: str
    generated: str
    days: list[WeekDay]


def week_monday(local_now: datetime):
    """Monday of the week the display should show: this week on Mon-Fri,
    next week from Saturday, so a weekend tag shows what is coming."""
    d = local_now.date()
    if d.weekday() >= 5:
        d += timedelta(days=7 - d.weekday())
    return d - timedelta(days=d.weekday())


def _time_range(local: datetime, e, tz: str) -> tuple[str, int | None]:
    """Start and end on the same local day as "08:00–09:30", else the start
    alone: the tag shows how long a slot is. Also the
    end in minutes after midnight for the time grid: 1440 past midnight."""
    from hmbi.timeutil import to_local
    start = local.strftime("%H:%M")
    dtstart, dtend = getattr(e, "dtstart", None), getattr(e, "dtend", None)
    if not dtstart or not dtend or dtend <= dtstart:
        return start, None
    end = to_local(local + (dtend - dtstart), tz)
    if end.date() != local.date():
        return start, 24 * 60
    return f"{start}–{end.strftime('%H:%M')}", end.hour * 60 + end.minute


def days_start(local_today, days: int):
    """First local date of a day span. 5 is the work week (this week on
    weekdays, next from Saturday: week_monday), 7 is the current ISO week
    Monday to Sunday, 1 and 3 start today."""
    if days == 5:
        return week_monday(datetime.combine(local_today, datetime.min.time()))
    if days == 7:
        return local_today - timedelta(days=local_today.weekday())
    return local_today


def _place(pairs: list, tz: str, first, n: int) -> tuple[list[list[WeekItem]], list[list[tuple[datetime, WeekItem]]]]:
    """Per day of the n from `first`: the all-day items and the timed ones
    (local start, item), unsorted. A timed item is placed by the viewer's zone,
    an all-day item by its own zone's date (the web calendar does the same,
    CalendarView.vue). Pure."""
    from hmbi.timeutil import to_local

    all_day: list[list[WeekItem]] = [[] for _ in range(n)]
    timed: list[list[tuple[datetime, WeekItem]]] = [[] for _ in range(n)]
    for occ, e in pairs:
        if e.all_day:
            local = None
            day = to_local(occ, getattr(e, "timezone", None) or tz).date()
        else:
            local = to_local(occ, tz)
            day = local.date()
        i = (day - first).days
        if not 0 <= i < n:
            continue
        if e.all_day:
            all_day[i].append(WeekItem("", e.title))
        else:
            text, end = _time_range(local, e, tz)
            timed[i].append((local, WeekItem(text, e.title, local.hour * 60 + local.minute, end)))
    for i in range(n):
        all_day[i].sort(key=lambda it: it.title.lower())
        timed[i].sort(key=lambda t: t[0])
    return all_day, timed


def _span_title(first, n: int, lang: str) -> str:
    """The title of a day span, in the work week's style: "Week 49 ·
    30.11.–04.12.2026" from a Monday, the date range otherwise, weekday and
    date for one day."""
    last = first + timedelta(days=n - 1)
    if n == 1:
        return f"{WEEKDAYS[lang][first.weekday()]} {first.strftime('%d.%m.%Y')}"
    span = f"{first.strftime('%d.%m.')}–{last.strftime('%d.%m.%Y')}"
    if first.weekday() == 0 and n in (5, 7):
        return f"{WEEK_WORD[lang]} {first.isocalendar()[1]} · {span}"
    return span


def build_days(pairs: list, tz: str, now: datetime, lang: str = "en", days: int = 5,
               first=None) -> WeekData:
    """`days` day columns from (occurrence, event) pairs, from `first` (a local
    date) or else where days_start puts the span. Pure: testable without a DB."""
    from hmbi.timeutil import to_local

    lang = lang if lang in WEEKDAYS else "en"
    local_now = to_local(now, tz)
    first = first or days_start(local_now.date(), days)
    out = []
    for i in range(days):
        d = first + timedelta(days=i)
        out.append(WeekDay(f"{WEEKDAYS[lang][d.weekday()]} {d.strftime('%d.%m')}", d == local_now.date()))
    all_day, timed = _place(pairs, tz, first, days)
    for i, day in enumerate(out):
        day.all_day = all_day[i]
        day.timed = [it for _, it in timed[i]]
    return WeekData(title=_span_title(first, days, lang),
                    generated=local_now.strftime("%d.%m. %H:%M"), days=out)


def build_week(pairs: list, tz: str, now: datetime, lang: str = "en") -> WeekData:
    """The work week: five day columns, Monday to Friday."""
    return build_days(pairs, tz, now, lang, 5)


MONTHS = {
    "en": ("January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"),
    "de": ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
           "September", "Oktober", "November", "Dezember"),
    "ru": ("Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август",
           "Сентябрь", "Октябрь", "Ноябрь", "Декабрь"),
}
INITIALS = {"en": "MTWTFSS", "de": "MDMDFSS", "ru": "ПВСЧПСВ"}


@dataclass
class MonthCell:
    day: date
    in_month: bool
    today: bool
    items: list[str] = field(default_factory=list)  # all-day titles, then "HH:MM title" by start


@dataclass
class MonthData:
    title: str
    generated: str
    weekdays: list[str]
    weeks: list[list[MonthCell]]   # 5 or 6 rows of 7, Monday first


def month_grid(local_today) -> tuple[date, int]:
    """The Monday the month's grid starts on and its number of week rows."""
    first = local_today.replace(day=1)
    start = first - timedelta(days=first.weekday())
    nxt = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return start, -(-((nxt - start).days) // 7)


def build_month(pairs: list, tz: str, now: datetime, lang: str = "en") -> MonthData:
    """The weeks covering the current local month. Pure."""
    from hmbi.timeutil import to_local

    lang = lang if lang in WEEKDAYS else "en"
    local_now = to_local(now, tz)
    today = local_now.date()
    start, rows = month_grid(today)
    all_day, timed = _place(pairs, tz, start, rows * 7)
    weeks = []
    for r in range(rows):
        row = []
        for c in range(7):
            i = r * 7 + c
            d = start + timedelta(days=i)
            items = [it.title for it in all_day[i]]
            items += [f"{loc.strftime('%H:%M')} {it.title}" for loc, it in timed[i]]
            row.append(MonthCell(d, d.month == today.month, d == today, items))
        weeks.append(row)
    return MonthData(f"{MONTHS[lang][today.month - 1]} {today.year}", local_now.strftime("%d.%m. %H:%M"),
                     list(WEEKDAYS[lang]), weeks)


@dataclass
class MiniMonth:
    name: str
    weeks: list[list[tuple[int, bool, bool] | None]]  # (day, has events, today); None pads


@dataclass
class YearData:
    title: str
    generated: str
    initials: str
    months: list[MiniMonth]


def build_year(pairs: list, tz: str, now: datetime, lang: str = "en") -> YearData:
    """The twelve months of the current local year; per day only whether it
    has an event. Pure."""
    import calendar
    from hmbi.timeutil import to_local

    lang = lang if lang in WEEKDAYS else "en"
    local_now = to_local(now, tz)
    today = local_now.date()
    jan1 = today.replace(month=1, day=1)
    n = 366 if calendar.isleap(today.year) else 365
    all_day, timed = _place(pairs, tz, jan1, n)
    months = []
    for m in range(1, 13):
        weeks = []
        for week in calendar.Calendar(0).monthdayscalendar(today.year, m):
            row = []
            for dom in week:
                if not dom:
                    row.append(None)
                    continue
                d = date(today.year, m, dom)
                i = (d - jan1).days
                row.append((dom, bool(all_day[i] or timed[i]), d == today))
            weeks.append(row)
        months.append(MiniMonth(MONTHS[lang][m - 1], weeks))
    return YearData(str(today.year), local_now.strftime("%d.%m. %H:%M"), INITIALS[lang], months)


async def _load_pairs(user_id: int, tz: str, lang: str | None, first, days: int) -> tuple[list, str]:
    """Every occurrence (expanded) that can land on the `days` local dates from
    `first`, and the language to draw in."""
    from sqlalchemy import or_, select
    from hmbi import lessons
    from datetime import time as _time
    from hmbi.timeutil import to_utc

    asked = lang
    lang = asked if asked in WEEKDAYS else "en"
    start = to_utc(datetime.combine(first, _time.min), tz)
    end = to_utc(datetime.combine(first + timedelta(days=days), _time.min), tz)
    # An all-day item is placed by its own zone's date, up to 14 hours off.
    lo, hi = start - timedelta(hours=14), end + timedelta(hours=14)
    pairs = []
    async with get_session() as session:
        user = await session.get(User, user_id)
        if user:
            lang = asked if asked in WEEKDAYS else (user.language or "en")
            rows = (await session.execute(select(Event).where(
                Event.owner_id == user_id, Event.cancelled.is_(False),
                or_(Event.rrule.isnot(None), Event.rdates.isnot(None),
                    (Event.dtstart < hi) & (Event.dtstart >= lo - timedelta(days=31)))
            ))).scalars().all()
            closed = await lessons.closings(session, user_id)
            for e in rows:
                pairs += lessons.expand(e, lo, hi, closed)
    return pairs, lang


def _local_today(tz: str | None):
    from hmbi.timeutil import to_local, utcnow, valid_zone

    tz = tz if tz and valid_zone(tz) else settings.tz
    now = utcnow()
    return tz, now, to_local(now, tz).date()


async def get_days_data(user_id: int, tz: str | None = None, lang: str | None = None, days: int = 5) -> WeekData:
    """The day span the display shows, every occurrence expanded."""
    tz, now, today = _local_today(tz)
    first = days_start(today, days)
    pairs, lang = await _load_pairs(user_id, tz, lang, first, days)
    return build_days(pairs, tz, now, lang, days, first)


async def get_month_data(user_id: int, tz: str | None = None, lang: str | None = None) -> MonthData:
    tz, now, today = _local_today(tz)
    start, rows = month_grid(today)
    pairs, lang = await _load_pairs(user_id, tz, lang, start, rows * 7)
    return build_month(pairs, tz, now, lang)


async def get_year_data(user_id: int, tz: str | None = None, lang: str | None = None) -> YearData:
    tz, now, today = _local_today(tz)
    jan1 = today.replace(month=1, day=1)
    pairs, lang = await _load_pairs(user_id, tz, lang, jan1, (today.replace(month=12, day=31) - jan1).days + 1)
    return build_year(pairs, tz, now, lang)


def _wrap(text: str, px: float, size: float, lines: int) -> list[str]:
    """Word-wrap into at most `lines` lines of ~`px`; the last one truncated."""
    text = _XML_INVALID.sub("", str(text or "")).replace("\n", " ").strip()
    budget = max(1, int(px / (size * 0.6)))
    out: list[str] = []
    words = text.split()
    while words and len(out) < lines:
        line = words.pop(0)
        if len(line) > budget:  # one word wider than the column: split it, marked
            words.insert(0, line[budget - 1:])
            line = line[:budget - 1] + "-"
        while words and len(line) + 1 + len(words[0]) <= budget:
            line += " " + words.pop(0)
        out.append(line)
    if words and out:
        out[-1] = _fit(out[-1] + " " + " ".join(words), px, size)
    return out or [""]


# ---- the work week as a time grid (hmaut#8) -----------
# A lesson's height is its length: a list made a day to 13:00 look shorter
# than one to 12:15 with more lessons. Lines are 1 px and never filled (thick
# lines side by side smear on e-paper); a lesson is a thin rule on its left
# with a tick at its start, hours are dotted rules that never cross text.

DEFAULT_MINUTES = 60   # a lesson without an end is drawn an hour long
MIN_SPAN = 4 * 60      # one short lesson does not fill the whole column
ALLDAY_ROWS = 2        # all-day items above the grid; more fold into "+N"


def _item_end(it: WeekItem) -> int:
    return it.end if it.end is not None else min(it.start + DEFAULT_MINUTES, 24 * 60)


def _week_span(days: list[WeekDay]) -> tuple[int, int] | None:
    """Whole hours from the week's first start to its last end."""
    items = [it for d in days for it in d.timed if it.start is not None]
    if not items:
        return None
    t0 = min(it.start for it in items) // 60 * 60
    t1 = -(-max(_item_end(it) for it in items) // 60) * 60
    t1 = max(t1, t0 + MIN_SPAN)
    if t1 > 24 * 60:
        t0, t1 = max(0, 24 * 60 - (t1 - t0)), 24 * 60
    return t0, t1


def _lanes(items: list[WeekItem]) -> list[tuple[WeekItem, int, int]]:
    """(item, lane, lanes) so overlapping items stand side by side."""
    placed: list[tuple[WeekItem, int, int]] = []
    group: list[tuple[WeekItem, int]] = []
    ends: list[int] = []
    group_end = -1
    for it in sorted(items, key=lambda i: (i.start, -_item_end(i))):
        s, e = it.start, max(_item_end(it), it.start + 1)
        if group and s >= group_end:
            placed += [(g, lane, len(ends)) for g, lane in group]
            group, ends, group_end = [], [], -1
        for lane, lane_end in enumerate(ends):
            if lane_end <= s:
                ends[lane] = e
                break
        else:
            ends.append(e)
            lane = len(ends) - 1
        group.append((it, lane))
        group_end = max(group_end, e)
    placed += [(g, lane, len(ends)) for g, lane in group]
    return placed


@dataclass
class _Block:
    item: WeekItem
    x0: float
    x1: float
    y0: float
    y1: float


@dataclass
class _WeekGeo:
    pad: float
    base: float
    small: float
    head: float
    title_size: float
    line_h: float
    small_h: float
    inner: float
    top: float
    head_h: float
    axis_x: float
    cols: list[tuple[float, float]]
    allday: list[list[tuple[str, float, float]]]   # per day: (text, y0, y1)
    grid: tuple[float, float]
    hours: list[tuple[int, float]]
    blocks: list[list[_Block]]


def _week_geo(data: WeekData, width: int, height: int) -> _WeekGeo:
    """Where everything goes; the SVG and the Pillow renderer both draw it. Pure."""
    pad = round(max(6.0, width / 107))
    # 13 px at the 560 px a framed 640 px tag leaves (inset 10,40): the size
    # the operator read on the tag, 2026-11-30.
    base = round(max(12.0, min(width / 42, height / 26)))
    small = max(11, round(base * 0.85))
    head, title_size = round(base * 1.05), round(base * 1.1)
    if len(data.days) > 5:  # seven columns: a day label must still fit its header
        head = max(10, round(head * 5.5 / len(data.days)))
    line_h, small_h = round(base * 1.2), round(small * 1.2)
    top = pad + title_size + round(pad * 0.9)
    head_h = round(head * 1.5)
    axis_x = pad + round(small * 1.6)          # room for "24"
    n = len(data.days)
    col_w = (width - pad - axis_x) / n
    inner = round(max(3.0, col_w * 0.04))
    cols = [(axis_x + i * col_w, axis_x + (i + 1) * col_w) for i in range(n)]
    rows = min(ALLDAY_ROWS, max((len(d.all_day) for d in data.days), default=0))
    row_h = line_h + inner
    allday: list[list[tuple[str, float, float]]] = []
    y = top + head_h + inner
    for d in data.days:
        titles = [it.title for it in d.all_day]
        if len(titles) > rows:
            titles = titles[:rows - 1] + [f"+{len(titles) - rows + 1}"]
        allday.append([(t, y + k * row_h, y + k * row_h + line_h) for k, t in enumerate(titles)])
    grid = (y + rows * row_h, height - pad)
    span = _week_span(data.days)
    hours: list[tuple[int, float]] = []
    blocks: list[list[_Block]] = [[] for _ in data.days]
    if span:
        t0, t1 = span
        scale = (grid[1] - grid[0]) / (t1 - t0)
        ty = lambda t: grid[0] + (t - t0) * scale  # noqa: E731
        hours = [(h, ty(h * 60)) for h in range(t0 // 60, t1 // 60 + 1)]
        for i, d in enumerate(data.days):
            a, b = cols[i][0] + inner + 3, cols[i][1] - inner
            for it, lane, lanes in _lanes([it for it in d.timed if it.start is not None]):
                lw = (b - a) / lanes
                y0 = ty(it.start) + 2
                y1 = max(y0 + 1, ty(_item_end(it)) - 2)
                blocks[i].append(_Block(it, a + lane * lw, a + (lane + 1) * lw - (inner if lane < lanes - 1 else 0), y0, y1))
    return _WeekGeo(pad, base, small, head, title_size, line_h, small_h, inner, top, head_h,
                    axis_x, cols, allday, grid, hours, blocks)


def _block_lines(g: _WeekGeo, blk: _Block, wrap) -> list[tuple[str, str]]:
    """(kind, text) lines a block shows: "time" then "title" lines when two
    fit, else one "one" line of start and title."""
    room = blk.y1 - blk.y0 - 2
    n = int((room - g.small_h) // g.line_h)
    if n >= 1:
        return [("time", blk.item.time)] + [("title", t) for t in wrap(blk.item.title, min(n, 3))]
    start = blk.item.time.split("–")[0]
    return [("one", f"{start} {blk.item.title}")]


def _text_h(g: _WeekGeo, lines) -> float:
    return sum(g.line_h if k == "title" else g.small_h for k, _ in lines)


def _dots(g: _WeekGeo, i: int, y: float, text_zones: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The x-range of hour `y` in column i, or none where it would cross text."""
    if any(z0 - 3 <= y <= z1 + 2 for z0, z1 in text_zones):
        return []
    return [(g.cols[i][0] + 2, g.cols[i][1] - 2)]


def render_week_svg(data: WeekData, width: int, height: int, palette: str = "dark") -> str:
    """The days as columns (five for the work week) on a shared time axis. Red
    is today's header only. Pure."""
    P = PALETTES.get(palette, PALETTES["dark"])
    g = _week_geo(data, width, height)
    out = [_svg_open(width, height, palette), f'<rect width="100%" height="100%" fill="{P["bg"]}"/>']
    out.append(f'<text x="{g.pad}" y="{g.pad + g.title_size}" font-size="{g.title_size}" '
               f'font-weight="700" fill="{P["text"]}">{_esc(_fit(data.title, width * 0.7, g.title_size))}</text>')
    out.append(f'<text x="{width - g.pad}" y="{g.pad + g.title_size}" font-size="{g.small}" '
               f'text-anchor="end" fill="{P["muted"]}">{_esc(data.generated)}</text>')
    line = lambda x1, y1, x2, y2, dash="": out.append(  # noqa: E731
        f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{P["line"]}"{dash}/>')
    text = lambda x, y, s, size, bold=False, fill=P["text"], extra="": out.append(  # noqa: E731
        f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}"{" font-weight=\"700\"" if bold else ""}'
        f'{extra} fill="{fill}">{_esc(s)}</text>')
    y_head = g.top + g.head_h
    for i, day in enumerate(data.days):
        x0, x1 = g.cols[i]
        w = x1 - x0 - 2 * g.inner
        colour = P["text"]
        if day.today:
            out.append(f'<rect x="{x0:.1f}" y="{g.top}" width="{x1 - x0:.1f}" height="{g.head_h}" fill="{P["accent"]}"/>')
            colour = P["bg"]
        text((x0 + x1) / 2, g.top + g.head_h / 2 + g.head * 0.36, _fit(day.label, w, g.head), g.head, True,
             colour, ' text-anchor="middle"')
        if i:
            line(x0, g.top, x0, height - g.pad)
        for t, a, b in g.allday[i]:
            out.append(f'<rect x="{x0 + g.inner:.1f}" y="{a:.1f}" width="{w:.1f}" height="{b - a:.1f}" '
                       f'fill="none" stroke="{P["line"]}"/>')
            text(x0 + g.inner + 3, b - g.base * 0.3, _fit(t, w - 6, g.base), g.base)
        if not g.allday[i] and not g.blocks[i]:
            text((x0 + x1) / 2, g.grid[0] + g.line_h * 1.2, EMPTY_DAY, g.base, False, P["muted"],
                 ' text-anchor="middle"')
    line(g.cols[0][0], y_head, g.cols[-1][1], y_head)
    zones = [[] for _ in data.days]
    for i, col in enumerate(g.blocks):
        for blk in col:
            lines = _block_lines(g, blk, lambda s, n: _wrap(s, blk.x1 - blk.x0 - 5, g.base, n))
            zones[i].append((blk.y0, blk.y0 + _text_h(g, lines)))
            line(blk.x0, blk.y0, blk.x0, blk.y1)
            line(blk.x0, blk.y0, blk.x0 + 5, blk.y0)
            y = blk.y0 + 1
            for kind, s in lines:
                h = g.line_h if kind == "title" else g.small_h
                size = g.base if kind == "title" else g.small
                text(blk.x0 + 4, y + h - (h - size) / 2 - size * 0.2,
                     _fit(s, blk.x1 - blk.x0 - 5, size), size, kind != "time")
                y += h
    for n, (h, y) in enumerate(g.hours):
        if n < len(g.hours) - 1:
            text(g.pad, y + g.small + 1, str(h), g.small)
        for i in range(len(data.days)):
            for a, b in _dots(g, i, y, zones[i]):
                line(a, y, b, y, ' stroke-dasharray="1 5"')
    out.append("</svg>")
    return "\n".join(out)


# The e-paper picture is drawn with Pillow, not resvg:
# resvg does not hint glyphs, so 14 px DejaVu with antialias off came out with
# 1 px and 2 px strokes side by side and broken curves. FreeType's hinter in
# 1-bit mode puts every stem on the pixel grid. Same layout as the SVG.
FONT_FILES = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")


def _font(bold: bool, size: int):
    from PIL import ImageFont
    try:
        return ImageFont.truetype(FONT_FILES[1 if bold else 0], size)
    except OSError:  # no DejaVu (a dev host, CI): Pillow's own font
        return ImageFont.load_default(size=size)


def _fit_px(draw, text: str, font, px: float) -> str:
    if draw.textlength(text, font=font) <= px:
        return text
    while text and draw.textlength(text + "…", font=font) > px:
        text = text[:-1]
    return text.rstrip() + "…"


def _wrap_px(draw, text: str, font, px: float, lines: int) -> list[str]:
    """Word-wrap by measured width into at most `lines` lines."""
    text = _XML_INVALID.sub("", str(text or "")).replace("\n", " ").strip()
    words, out = text.split(), []
    while words and len(out) < lines:
        line = words.pop(0)
        while draw.textlength(line, font=font) > px and len(line) > 1:  # split a long word
            cut = len(line) - 1
            while cut > 1 and draw.textlength(line[:cut] + "-", font=font) > px:
                cut -= 1
            words.insert(0, line[cut:])
            line = line[:cut] + "-"
        while words and draw.textlength(line + " " + words[0], font=font) <= px:
            line += " " + words.pop(0)
        out.append(line)
    if words and out:
        out[-1] = _fit_px(draw, out[-1] + " " + " ".join(words), font, px)
    return out or [""]


def render_week_png(data: WeekData, width: int, height: int, palette: str = "bwr") -> bytes:
    """The work week as render_week_svg lays it out, drawn by Pillow. For
    `bwr` the text is 1-bit and hinted, so the PNG holds only the tag's
    three colours without a snap. Pure."""
    from PIL import Image, ImageDraw

    P = PALETTES.get(palette, PALETTES["dark"])
    g = _week_geo(data, width, height)
    img = Image.new("RGB", (width, height), P["bg"])
    d = ImageDraw.Draw(img)
    if palette == "bwr":
        d.fontmode = "1"
    f, fb = _font(False, g.base), _font(True, g.base)
    fh, ft = _font(True, g.head), _font(True, g.title_size)
    fs, fsb = _font(False, g.small), _font(True, g.small)
    gen_w = d.textlength(data.generated, font=fs)
    d.text((width - g.pad - gen_w, g.pad + g.title_size - g.small), data.generated, font=fs, fill=P["muted"])
    d.text((g.pad, g.pad), _fit_px(d, data.title, ft, width - 3 * g.pad - gen_w), font=ft, fill=P["text"])
    r = round
    y_head = g.top + g.head_h
    for i, day in enumerate(data.days):
        x0, x1 = r(g.cols[i][0]), r(g.cols[i][1])
        w = x1 - x0 - 2 * g.inner
        colour = P["text"]
        if day.today:  # a red band with white text reads at a glance on the tag
            d.rectangle([x0, g.top, x1 - 1, y_head - 1], fill=P["accent"])
            colour = P["bg"]
        d.text(((x0 + x1) / 2, g.top + g.head_h / 2), _fit_px(d, day.label, fh, w), font=fh,
               fill=colour, anchor="mm")
        if i:
            d.line([x0, g.top, x0, height - g.pad], fill=P["line"])
        for t, a, b in g.allday[i]:
            d.rectangle([x0 + g.inner, r(a), x1 - g.inner, r(b)], outline=P["line"])
            d.text((x0 + g.inner + 3, r(a) + (b - a - g.base) / 2 - 1), _fit_px(d, t, f, w - 6), font=f,
                   fill=P["text"])
        if not g.allday[i] and not g.blocks[i]:
            d.text(((x0 + x1) / 2, g.grid[0] + g.line_h * 1.2), EMPTY_DAY, font=f, fill=P["muted"], anchor="mm")
    d.line([r(g.cols[0][0]), y_head, r(g.cols[-1][1]), y_head], fill=P["line"])
    zones = [[] for _ in data.days]
    for i, col in enumerate(g.blocks):
        for blk in col:
            bx, y0, y1 = r(blk.x0), r(blk.y0), r(blk.y1)
            tw = r(blk.x1) - bx - 5
            lines = _block_lines(g, blk, lambda s, n: _wrap_px(d, s, fb, tw, n))
            zones[i].append((blk.y0, blk.y0 + _text_h(g, lines)))
            d.line([bx, y0, bx, y1], fill=P["line"])
            d.line([bx, y0, bx + 5, y0], fill=P["line"])
            y = y0 + 1
            for kind, s in lines:
                h, font = (g.line_h, fb) if kind == "title" else (g.small_h, fsb if kind == "one" else fs)
                size = g.base if kind == "title" else g.small
                d.text((bx + 4, y + (h - size) // 2), _fit_px(d, s, font, tw), font=font, fill=P["text"])
                y += h
    for n, (h, y) in enumerate(g.hours):
        y = r(y)
        if n < len(g.hours) - 1:
            d.text((g.pad, y + 1), str(h), font=fs, fill=P["text"])
        for i in range(len(data.days)):
            for a, b in _dots(g, i, y, zones[i]):
                for x in range(r(a), r(b), 6):
                    d.point((x, y), fill=P["line"])
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ---- agenda, month and year (hmbi#114) --------------------------------------
# The same rules as the work week: 1 px lines, nothing filled but today's mark,
# Pillow for every palette. Where the drawing is narrow (a portrait tag) it
# gives up detail before it gives up legibility: a day that does not fit its
# items ends in "+N", a month cell too narrow for titles shows a count.

def _canvas(width: int, height: int, palette: str):
    from PIL import Image, ImageDraw

    P = PALETTES.get(palette, PALETTES["dark"])
    img = Image.new("RGB", (width, height), P["bg"])
    d = ImageDraw.Draw(img)
    if palette == "bwr":
        d.fontmode = "1"  # hinted 1-bit text: only black, white and red
    return img, d, P


def _save(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _head(d, P, title: str, generated: str, width: int, pad: int, size: int, small: int) -> int:
    """Title left, time of drawing right; returns the y below them."""
    ft, fs = _font(True, size), _font(False, small)
    gen_w = d.textlength(generated, font=fs)
    d.text((width - pad - gen_w, pad + size - small), generated, font=fs, fill=P["muted"])
    d.text((pad, pad), _fit_px(d, title, ft, width - 3 * pad - gen_w), font=ft, fill=P["text"])
    return pad + size + round(pad * 0.9)


def render_agenda_png(data: WeekData, width: int, height: int, palette: str = "bwr") -> bytes:
    """The days as an agenda for a portrait picture: one row per day, top to
    bottom, sharing the height. The label, then the all-day items framed, then
    one timed item per line as "08:00–09:30 Title". A row whose items do not
    fit ends in "+N". Today's label is the only red. Pure."""
    img, d, P = _canvas(width, height, palette)
    pad = round(max(6.0, width / 60))
    base = round(max(12.0, min(width / 28, height / 40)))
    small = max(11, round(base * 0.85))
    line_h = round(base * 1.3)
    f, fb, fs = _font(False, base), _font(True, base), _font(False, small)
    top = _head(d, P, data.title, data.generated, width, pad, round(base * 1.1), small)
    row_h = (height - pad - top) / len(data.days)
    indent = round(base * 0.6)
    for i, day in enumerate(data.days):
        y0 = top + i * row_h
        if i:
            d.line([pad, round(y0), width - pad, round(y0)], fill=P["line"])
        y = round(y0) + 3
        d.text((pad, y + line_h / 2), day.label, font=fb, anchor="lm",
               fill=P["accent"] if day.today else P["text"])
        entries = [("", it.title) for it in day.all_day] + [(it.time, it.title) for it in day.timed]
        if not entries:
            d.text((pad + d.textlength(day.label, font=fb) + base * 0.8, y + line_h / 2), EMPTY_DAY,
                   font=f, anchor="lm", fill=P["muted"])
            continue
        y += line_h
        cap = int((y0 + row_h - 2 - y) // line_h)
        shown, more = entries, 0
        if len(entries) > cap:
            if cap <= 0:  # no room under the label: the count sits beside it
                shown = []
                d.text((width - pad, y - line_h / 2), f"+{len(entries)}", font=fb, anchor="rm", fill=P["text"])
            else:
                shown = entries[:cap - 1]
                more = len(entries) - len(shown)
        x0, w = pad + indent, width - 2 * pad - indent
        for time, title in shown:
            mid = y + line_h / 2
            if not time:
                d.rectangle([x0, y, x0 + w, y + line_h - 2], outline=P["line"])
                d.text((x0 + 3, mid - 1), _fit_px(d, title, f, w - 6), font=f, anchor="lm", fill=P["text"])
            else:
                d.text((x0, mid), time, font=f, anchor="lm", fill=P["text"])
                tx = x0 + d.textlength(time + " ", font=f)
                d.text((tx, mid), _fit_px(d, title, fb, width - pad - tx), font=fb, anchor="lm", fill=P["text"])
            y += line_h
        if more:
            d.text((x0, y + line_h / 2), f"+{more}", font=fb, anchor="lm", fill=P["text"])
    return _save(img)


def render_month_png(data: MonthData, width: int, height: int, palette: str = "bwr") -> bytes:
    """A month as a grid of weeks, Monday first, either orientation. Each cell
    holds the day number and as many titles as fit, the last line "+N" when
    more. A cell narrower than about eight small characters shows only the
    count. Today's number is the only red. Pure."""
    img, d, P = _canvas(width, height, palette)
    pad = round(max(6.0, width / 107))
    base = round(max(12.0, min(width / 42, height / 26)))
    sm = max(11, round(min(width / 58, height / 34)))
    f, fb, fsb = _font(False, sm), _font(True, base), _font(True, sm)
    top = _head(d, P, data.title, data.generated, width, pad, round(base * 1.1), sm)
    rows = len(data.weeks)
    head_h = round(sm * 1.7)
    x0, x1, y0, y1 = pad, width - pad, top + head_h, height - pad
    cw, rh = (x1 - x0) / 7, (y1 - y0) / rows
    line_h = round(sm * 1.25)
    count_only = cw < 8 * sm
    for c, name in enumerate(data.weekdays):
        d.text((x0 + (c + 0.5) * cw, top + head_h / 2), _fit_px(d, name, fsb, cw - 2), font=fsb,
               anchor="mm", fill=P["text"])
    d.rectangle([x0, top, x1, y1], outline=P["line"])
    d.line([x0, round(y0), x1, round(y0)], fill=P["line"])
    for c in range(1, 7):
        d.line([round(x0 + c * cw), top, round(x0 + c * cw), y1], fill=P["line"])
    for r in range(1, rows):
        d.line([x0, round(y0 + r * rh), x1, round(y0 + r * rh)], fill=P["line"])
    for r, week in enumerate(data.weeks):
        for c, cell in enumerate(week):
            cx, cy = x0 + c * cw, y0 + r * rh
            num = str(cell.day.day)
            if not cell.in_month:  # smaller and lighter; bwr has no grey, so only smaller
                d.text((cx + 3, cy + 2), num, font=_font(False, max(9, sm - 2)), fill=P["muted"])
                continue
            d.text((cx + 3, cy + 2), num, font=fsb, fill=P["accent"] if cell.today else P["text"])
            if not cell.items:
                continue
            y = cy + 2 + round(sm * 1.3)
            n = int((cy + rh - 2 - y) // line_h)
            if count_only or n < 1:
                d.text((cx + cw / 2, (y + cy + rh) / 2), str(len(cell.items)), font=fb, anchor="mm",
                       fill=P["text"])
                continue
            shown = cell.items
            if len(shown) > n:
                shown = shown[:n - 1] + [f"+{len(shown) - n + 1}"]
            for t in shown:
                d.text((cx + 3, y + line_h / 2), _fit_px(d, t, f, cw - 6), font=f, anchor="lm", fill=P["text"])
                y += line_h
    return _save(img)


def render_year_png(data: YearData, width: int, height: int, palette: str = "bwr") -> bytes:
    """Twelve mini months, 4 x 3 landscape or 3 x 4 portrait. A day with an
    event is bold and underlined, so it survives a one-colour tag; today is
    red. Pure."""
    img, d, P = _canvas(width, height, palette)
    cols, rows = (3, 4) if height > width else (4, 3)
    pad = round(max(6.0, width / 107))
    base = round(max(12.0, min(width / 42, height / 26)))
    top = _head(d, P, data.title, data.generated, width, pad, round(base * 1.1), max(11, round(base * 0.85)))
    cw, ch = (width - 2 * pad) / cols, (height - pad - top) / rows
    gap = max(4.0, cw * 0.07)
    colw = (cw - gap) / 7
    row_h = (ch - gap) / 8  # the name, the initials, six weeks
    size = max(8, int(min(row_h / 1.15, colw / 1.55)))  # two digits need ~1.3 em
    f, fb = _font(False, size), _font(True, size)
    for m, month in enumerate(data.months):
        mx, my = pad + (m % cols) * cw, top + (m // cols) * ch
        d.text((mx + 1, my + row_h / 2), _fit_px(d, month.name, fb, cw - gap), font=fb, anchor="lm",
               fill=P["text"])
        for c, ch_ in enumerate(data.initials):
            d.text((mx + (c + 0.5) * colw, my + row_h * 1.5), ch_, font=f, anchor="mm", fill=P["muted"])
        for r, week in enumerate(month.weeks):
            cy = my + row_h * (2.5 + r)
            for c, cell in enumerate(week):
                if cell is None:
                    continue
                dom, busy, today = cell
                font = fb if busy or today else f
                fill = P["accent"] if today else P["text"]
                pos = (mx + (c + 0.5) * colw, cy)
                d.text(pos, str(dom), font=font, anchor="mm", fill=fill)
                if busy:
                    box = d.textbbox(pos, str(dom), font=font, anchor="mm")
                    d.line([box[0], box[3] + 1, box[2] - 1, box[3] + 1], fill=fill)
    return _save(img)


def to_bwr(png: bytes) -> bytes:
    """Snap every pixel to black, white or red. resvg's crispEdges and
    optimizeSpeed remove most antialias; this removes the rest, so the PNG
    holds exactly the tag's three colours."""
    from PIL import Image

    img = Image.open(io.BytesIO(png)).convert("RGB")
    pal = Image.new("P", (1, 1))
    pal.putpalette([c for rgb in _BWR for c in rgb] + [0] * (768 - 9))
    out = img.quantize(palette=pal, dither=Image.Dither.NONE).convert("RGB")
    buf = io.BytesIO()
    out.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


async def rasterise(svg: str) -> bytes:
    """SVG -> PNG with the resvg binary, stdin to stdout.

    `--resources-dir` points at an empty directory so a relative href could
    not reach the filesystem even if one got past the escaping.
    """
    with tempfile.TemporaryDirectory() as empty:
        proc = await asyncio.create_subprocess_exec(
            settings.resvg_path, "--resources-dir", empty, "-", "-c",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(svg.encode("utf-8")), RESVG_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise RuntimeError("resvg timed out")
    if proc.returncode != 0 or not out.startswith(b"\x89PNG"):
        raise RuntimeError(f"resvg failed ({proc.returncode}): {err.decode(errors='replace')[:200]}")
    return out


def _week_listing(view: str, week: WeekData) -> WallData:
    """The days as plain rows, for the Pillow fallback when drawing fails."""
    return WallData(view, week.generated, [
        Section(d.label, EMPTY_DAY, "accent",
                [(it.title, it.time) for it in d.all_day + d.timed]) for d in week.days])


def day_span(view: str, days: int | None) -> int:
    """Days drawn by a day view: the work week is 5, `days` else, 5 when missing."""
    return 5 if view == "workweek" else (days if days in DAY_SPANS else 5)


async def load_view_data(view: str, user_id: int, tz: str | None, lang: str | None,
                         days: int | None) -> "WallData | WeekData | MonthData | YearData":
    """The data a view draws. The one place that says which builder a view
    uses, so the picture and its freshness (`export_info`) cannot disagree."""
    if view == "month":
        return await get_month_data(user_id, tz, lang)
    if view == "year":
        return await get_year_data(user_id, tz, lang)
    if view in ("workweek", "days"):
        return await get_days_data(user_id, tz, lang, day_span(view, days))
    return await get_wall_data(view, user_id, tz)


async def export_info(
    view: str = "calendar",
    width: int = 1920,
    height: int = 1080,
    user_id: int = 1,
    tz: str | None = None,
    palette: str = "dark",
    lang: str | None = None,
    inset: tuple[int, int, int, int] = (0, 0, 0, 0),
    days: int | None = None,
) -> dict:
    """Whether the picture `export_png` would draw has changed, without drawing it.

    `digest` is the sha256 of the view's data (the `generated` clock text
    left out: it changes every call) with the options that shape the
    picture. Today's marker is in the data, so a new day changes it and a
    save that changed nothing shown does not. `updated_at` is the owner's
    latest calendar write (any non-cancelled event, shown or not), a hint
    for a human; the digest is what decides. `valid_until` is the next
    local midnight, when the today marker moves."""
    import hashlib
    import json
    from dataclasses import asdict
    from datetime import time as _time
    from sqlalchemy import func, select
    from hmbi.timeutil import as_utc, to_local, utcnow, valid_zone, zone

    if view not in VIEWS:
        view = "calendar"
    if palette not in PALETTES:
        palette = "dark"
    width, height = clamp_size(width, height)
    tz = tz if tz and valid_zone(tz) else settings.tz
    resolved_days = day_span(view, days) if view in ("workweek", "days") else None

    shown = asdict(await load_view_data(view, user_id, tz, lang, days))
    shown.pop("generated", None)
    canon = json.dumps(
        {"data": shown, "view": view, "days": resolved_days, "width": width, "height": height,
         "palette": palette, "lang": lang if lang in WEEKDAYS else None, "inset": list(inset)},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)

    async with get_session() as session:
        latest = (await session.execute(select(func.max(Event.updated_at)).where(
            Event.owner_id == user_id, Event.cancelled.is_(False)))).scalar()
    now = utcnow()
    local = to_local(now, tz)
    midnight = datetime.combine(local.date() + timedelta(days=1), _time.min, tzinfo=zone(tz))
    return {
        "view": view,
        "digest": hashlib.sha256(canon.encode()).hexdigest(),
        "updated_at": as_utc(latest).strftime("%Y-%m-%dT%H:%M:%SZ") if latest else None,
        "age_s": max(0, int((now - as_utc(latest)).total_seconds())) if latest else None,
        "valid_until": midnight.isoformat(),
    }


async def export_png(
    view: str = "calendar",
    width: int = 1920,
    height: int = 1080,
    user_id: int = 1,
    tz: str | None = None,
    palette: str = "dark",
    lang: str | None = None,
    inset: tuple[int, int, int, int] = (0, 0, 0, 0),
    days: int | None = None,
) -> bytes:
    """Export a wall dashboard view as PNG.

    `inset` (top, right, bottom, left px) leaves a blank border: the view is
    drawn smaller and centred on a canvas of the asked size, so a frame's
    mat over a tag's edges hides nothing (hmaut#8).

    `view=days` takes `days` (1, 3, 5, 7; 5 when missing); `month` and `year`
    take none. The orientation follows the size: taller than wide is
    portrait, so a day span becomes an agenda and the year three columns.

    SVG + resvg first; if the binary is missing or fails, a plain Pillow
    rendering of the same data, so the endpoint always returns an image.
    """
    if view not in VIEWS:
        view = "calendar"
    if palette not in PALETTES:
        palette = "dark"
    width, height = clamp_size(width, height)
    if any(inset):
        top, right, bottom, left = inset
        png = await export_png(view, width - left - right, height - top - bottom,
                               user_id, tz, palette, lang, days=days)
        return pad_png(png, width, height, top, left, palette)
    if view in ("month", "year"):
        try:
            data = await load_view_data(view, user_id, tz, lang, days)
            if view == "month":
                return render_month_png(data, width, height, palette)
            return render_year_png(data, width, height, palette)
        except Exception as e:
            logger.warning("%s Pillow render failed: %s", view, e)
            return _tiny_png()
    if view in ("workweek", "days"):
        week = await load_view_data(view, user_id, tz, lang, days)
        if view == "days" and height > width:
            try:
                return render_agenda_png(week, width, height, palette)
            except Exception as e:
                logger.warning("agenda Pillow render failed: %s, falling back to a list", e)
                return _pillow_png(_week_listing(view, week), width, height, palette)
        if palette == "bwr":
            try:
                return render_week_png(week, width, height, palette)
            except Exception as e:
                logger.warning("work week Pillow render failed: %s, falling back to SVG", e)
        svg = render_week_svg(week, width, height, palette)
        data = _week_listing(view, week)
    else:
        data = await load_view_data(view, user_id, tz, lang, days)
        svg = render_svg(data, width, height, palette)

    try:
        png = await rasterise(svg)
    except Exception as e:
        logger.warning("SVG export failed: %s, falling back to Pillow", e)
        try:
            png = _pillow_png(data, width, height, palette)
        except Exception as e:
            logger.warning("Pillow export failed: %s", e)
            return _tiny_png()
    if palette == "bwr":
        try:
            return to_bwr(png)
        except Exception as e:
            logger.warning("bwr snap failed: %s", e)
    return png


def parse_inset(raw: str | None, width: int, height: int) -> tuple[int, int, int, int]:
    """CSS-style `T`, `V,H` or `T,R,B,L` in px, each 0..200. The drawn area
    keeps the export minimum, else ValueError."""
    if not raw:
        return (0, 0, 0, 0)
    parts = [int(p) for p in raw.split(",")]
    if len(parts) == 1:
        parts *= 4
    elif len(parts) == 2:
        parts = parts * 2
    elif len(parts) != 4:
        raise ValueError("inset takes 1, 2 or 4 numbers")
    if any(p < 0 or p > 200 for p in parts):
        raise ValueError("inset is 0..200 px")
    t, r, b, l = parts
    if width - l - r < MIN_WIDTH or height - t - b < MIN_HEIGHT:
        raise ValueError("inset leaves too little to draw")
    return (t, r, b, l)


def pad_png(png: bytes, width: int, height: int, top: int, left: int, palette: str) -> bytes:
    """`png` placed at (left, top) on a canvas of the palette's background."""
    from PIL import Image

    P = PALETTES.get(palette, PALETTES["dark"])
    out = Image.new("RGB", (width, height), P["bg"])
    out.paste(Image.open(io.BytesIO(png)).convert("RGB"), (left, top))
    buf = io.BytesIO()
    out.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _pillow_png(data: WallData, width: int, height: int, palette: str = "dark") -> bytes:
    """Plain text listing of the same data, for when resvg is unavailable."""
    from PIL import Image, ImageDraw, ImageFont

    P = PALETTES.get(palette, PALETTES["dark"])
    img = Image.new("RGB", (width, height), color=P["bg"])
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=28)
    except TypeError:
        font = ImageFont.load_default()
    lines = [f"HMbi - {data.view.title()}", f"Generated {data.generated}", ""]
    for sec in data.sections:
        lines.append(sec.heading)
        lines += [f"  {t}  {r}".rstrip() for t, r in sec.rows] or [f"  {sec.empty}"]
        lines.append("")
    y = 32
    for line in lines:
        if y > height - 40:
            break
        draw.text((32, y), _XML_INVALID.sub("", line)[:160], fill=P["text"], font=font)
        y += 40
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _tiny_png() -> bytes:
    """1x1 transparent PNG as an absolute last resort."""
    return base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
        "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    )


async def export_png_base64(
    view: str = "calendar",
    width: int = 1920,
    height: int = 1080,
    user_id: int = 1,
    tz: str | None = None,
) -> str:
    """Export a wall dashboard view as base64 PNG."""
    return base64.b64encode(await export_png(view, width, height, user_id, tz)).decode("utf-8")
