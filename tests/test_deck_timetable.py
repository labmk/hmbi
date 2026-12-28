"""A timetable slide inside a PDF deck becomes a weekly schedule (1.27.0): the
grid is read from where the words stand, with no model, and the rest of the
deck still goes to the model. The deck is synthetic: the real one names
children."""

from unittest.mock import patch

import pytest
from sqlalchemy import select

from tests.conftest import reset_policy
from tests.hmc import gateway
from hmbi.database import get_session
from hmbi.ingest import ingest_document, read_pdf
from hmbi.models import Proposal, SourceType, User

HEADER = [(52, "Zeit"), (199, "Montag"), (313, "Dienstag"), (427, "Mittwoch"),
          (541, "Donnerstag"), (712, "Freitag")]
# Each cell's words as (x, text); a column's words are centred under a
# left-aligned header, "Reli/" "Eth" is one word drawn in two runs.
ROWS = [
    [(52, "8.00 "), (80, "–"), (90, "8.45"), (242, "GU"), (349, "Sport"), (470, "GU"),
     (588, "GU"), (711, "GU/D+")],
    [(52, "8.45 "), (80, "-"), (87, "9.30"), (242, "GU"), (349, "Sport"), (470, "GU"),
     (582, "WUG"), (711, "GU/D+")],
    [(52, "9.45 "), (80, "–"), (90, "10.30"), (226, "Reli/"), (256, "Eth"), (351, "Chor"),
     (470, "GU"), (588, "GU"), (723, "GU")],
    [(52, "11.30 "), (87, "–"), (97, "12.15"), (242, "D+"), (356, "GU"), (470, "GU"),
     (561, "Chor alleine"), (721, "GU")],
    [(52, "12.15 "), (87, "–"), (97, "13.00"), (356, "GU")],
]


def _esc(text: str) -> bytes:
    raw = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return raw.encode("cp1252")


def _page(words: list[tuple[float, float, str]]) -> bytes:
    return b"\n".join(b"BT /F1 14 Tf 1 0 0 1 %d %d Tm (%s) Tj ET" % (x, y, _esc(t))
                      for x, y, t in words)


def _pdf(pages: list[bytes]) -> bytes:
    """A minimal PDF, one Helvetica text stream per page."""
    n = len(pages)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode()]
    font = 3 + 2 * n
    for i, stream in enumerate(pages):
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 960 540] /Contents {4 + 2 * i}"
                    f" 0 R /Resources << /Font << /F1 {font} 0 R >> >> >>".encode())
        objs.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, obj)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def _timetable_page() -> bytes:
    words = [(73, 447, "Stundenplan")] + [(x, 383, t) for x, t in HEADER]
    for n, row in enumerate(ROWS):
        words += [(x, 342 - 41 * n, t) for x, t in row]
    return _page(words)


def _deck() -> bytes:
    return _pdf([_page([(73, 447, "Herzlich willkommen")]), _timetable_page(),
                 _page([(73, 447, "Termine"), (73, 400, "16.11. Elternsprechabend")])])


@pytest.fixture(autouse=True)
def _policy_reset():
    reset_policy()
    yield
    reset_policy()


async def _user(email: str) -> User:
    async with get_session() as s:
        u = User(username=email.split("@")[0], email=email,
                 display_name="Deck", role="user")
        s.add(u)
        await s.commit()
        await s.refresh(u)
        return u


def test_the_timetable_slide_is_read_as_a_grid_and_left_out_of_the_text():
    text, tables = read_pdf(_deck())
    assert "Stundenplan" not in text and "Montag" not in text
    assert "Herzlich" in text and "Elternsprechabend" in text
    [grid] = tables
    assert grid["columns"] == [t for _, t in HEADER]
    assert grid["rows"][2][1:] == ["Reli/Eth", "Chor", "GU", "GU", "GU"]
    assert grid["rows"][3][4] == "Chor alleine"
    assert grid["rows"][4][1:] == ["", "GU", "", "", ""]  # Tuesday's alone, not Monday's


def test_weekday_words_without_times_are_no_timetable():
    _, tables = read_pdf(_pdf([_page([(52, 383, "Montag"), (199, 383, "Dienstag"),
                                      (313, 383, "Mittwoch"), (52, 342, "Sport"),
                                      (199, 342, "Chor")])]))
    assert tables == []


@pytest.mark.asyncio
async def test_a_deck_gives_weekly_lessons_and_the_models_dates():
    u = await _user("deck@example.com")
    gate = gateway('{"items": [{"type": "event", "title": "Elternsprechabend",'
                   ' "dtstart": "2026-11-16T00:00", "all_day": true}]}')
    with patch("hmbi.llm.gateway", return_value=gate):
        async with get_session() as s:
            items = await ingest_document(s, u, "elternabend.pdf", _deck(), "application/pdf",
                                          SourceType.UI, provider="ollama")
    assert "Montag" not in gate.calls[0]["input"]["prompt"]
    weekly = [i for i in items if i.get("rrule")]
    assert len(weekly) == 15 and all(i["provider"] == "pdf" for i in weekly)
    assert {(i["rrule"][-2:], i["dtstart"][11:], i["dtend"][11:], i["title"])
            for i in weekly if i["rrule"].endswith("TU")} == {
        ("TU", "08:00", "09:30", "Sport"), ("TU", "09:45", "10:30", "Chor"),
        ("TU", "11:30", "13:00", "GU")}
    assert any(i["title"] == "Elternsprechabend" for i in items)


@pytest.mark.asyncio
async def test_a_timetable_alone_needs_no_model():
    u = await _user("alone@example.com")
    with patch("hmbi.llm.gateway", side_effect=AssertionError("model asked")):
        async with get_session() as s:
            items = await ingest_document(s, u, "plan.pdf", _pdf([_timetable_page()]),
                                          "application/pdf", SourceType.UI, provider="ollama")
    assert len(items) == 15
    async with get_session() as s:
        n = len((await s.execute(select(Proposal).where(Proposal.owner_id == u.id))).all())
    assert n == 15
