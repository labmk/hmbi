"""Guards against two frontend regressions, both real:

- `v-html` over user data (item.title in SearchPopup) was a stored XSS
  (2026-09-23) — search results render titles as markup instead of text.
- a hand-built `Authorization: Bearer` header / an `hmbi_token` read from
  localStorage is the pre-1.0.0 auth model. The credential moved to a
  server-side session in an HttpOnly `hmbi_session` cookie the JS never
  touches; a reintroduced token is a sign someone routed around the cookie.

Walks web/src and fails on any occurrence outside the one file that still
says "hmbi_token" on purpose: storage.ts (the one-time cleanup list — moved
there from session.ts/main.ts in 1.4.0 so the key literal appears as a loop
variable, never a call-site literal `hmkit/tools/mount-check` would flag).
"""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "web" / "src"

# Only this file may mention the legacy token, and only to remove it.
LEGACY_TOKEN_ALLOWED = {"storage.ts"}


def _source_files():
    for path in SRC.rglob("*"):
        if path.is_file() and path.suffix in (".vue", ".ts"):
            yield path


# Icon.vue renders a glyph from a constant table (vendor/icons.js + icons.ts),
# never anything a user typed; test_stage_c.py pins that its only input is the
# name looked up in that table.
V_HTML_ALLOWED = {"Icon.vue"}


def test_no_v_html():
    hits = []
    for path in _source_files():
        if path.name in V_HTML_ALLOWED:
            continue
        if "v-html" in path.read_text(encoding="utf-8"):
            hits.append(str(path.relative_to(SRC)))
    assert not hits, f"v-html found (stored XSS risk): {hits}"


def test_no_legacy_token_outside_session_files():
    hits = []
    for path in _source_files():
        if path.name in LEGACY_TOKEN_ALLOWED:
            continue
        if "hmbi_token" in path.read_text(encoding="utf-8"):
            hits.append(str(path.relative_to(SRC)))
    assert not hits, f"hmbi_token (pre-1.0.0 localStorage token) found: {hits}"


def test_no_hand_built_bearer_header():
    hits = []
    for path in _source_files():
        if "Bearer" in path.read_text(encoding="utf-8"):
            hits.append(str(path.relative_to(SRC)))
    assert not hits, f"Authorization: Bearer header found (auth is now the session cookie): {hits}"


def test_edit_forms_prefill_the_wall_clock_not_the_instant():
    """hmbi#124: EventFormView and TaskFormView sliced `dtstart`/`dtend`/`due_date`
    (UTC) into the datetime input; the write reads a naive value as local time,
    so saving any other edit moved the untouched time by the zone's offset.
    The API sends `start_local`, `end_local` and `due_local` for the form."""
    utc_prefill = re.compile(r"\b(event\.dtstart|event\.dtend|task\.due_date)\s*\?\s*\1\.slice")
    hits = [f"{p.name}: {m.group(0)}" for p in _source_files()
            for m in utc_prefill.finditer(p.read_text(encoding="utf-8"))]
    assert not hits, hits
