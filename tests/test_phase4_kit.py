"""hmbi#8 phase 4: kit conformance. The cached shell (service worker), the
router split, the wall's strings, and the Telegram poller in its own
container."""

import asyncio
import json
import os
import re
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from hmbi.config import settings
from hmbi.main import app

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "web" / "dist"
built = pytest.mark.skipif(not (DIST / "index.html").exists(), reason="SPA not built")


# --- the cached shell -------------------------------------------------------

@built
async def test_served_worker_carries_the_image_version(raw_client):
    # hmkit webapp.md §5: check the SERVED file. A placeholder reaching the
    # browser names the cache after itself, permanently.
    r = await raw_client.get("/sw.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    assert r.headers["cache-control"] == "no-cache"
    assert "__VERSION__" not in r.text
    assert f"const VERSION = '{settings.version}'" in r.text


def test_worker_never_caches_api():
    sw = (ROOT / "web" / "public" / "sw.js").read_text()
    # BASE + '/api/' since 1.4.0 (docs/architecture.md, "Mounting"): a bare
    # '/api/' literal is exactly what mount-check's js_check flags mounted.
    assert "url.pathname.startsWith(BASE + '/api/')" in sw
    assert ".addAll(" not in sw          # one 404 would discard the install
    assert "AbortController" in sw       # network-first needs a deadline


@built
def test_every_shell_asset_is_hashed_or_installed():
    # A file index.html loads that the worker neither caches on sight nor
    # installs is a page that throws on open with no signal.
    #
    # By BASENAME, not the full href: since 1.4.0 every root-relative path
    # in both files is `BASE + "/name"` (docs/architecture.md, "Mounting"), so
    # neither file ever contains the OTHER's exact literal string — the
    # basename is the one substring still common to both under any BASE.
    html = (DIST / "index.html").read_text()
    sw = (ROOT / "web" / "public" / "sw.js").read_text()
    for url in re.findall(r'(?:src|href)="([^"]+)"', html):
        if "/static/assets/" in url:
            continue
        name = url.rsplit("/", 1)[-1]
        assert f"'{name}'" in sw, f"{name} ({url}) is neither hashed nor in the install list"


async def test_offline_page_is_self_contained(raw_client):
    # No INLINE script (hmkit contract/spec.md §2 rule 1, docs/architecture.md,
    # "Mounting"): the one script moved to a same-origin static file, which
    # IS a "<script src=" reference now — the mount gate forbids the body,
    # not the tag.
    r = await raw_client.get("/offline")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "<script>" not in r.text and "<link" not in r.text
    assert "<script src=" in r.text
    assert 'href="/"' in r.text
    js = await raw_client.get("/offline.js")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]


@built
async def test_hashed_assets_are_immutable(raw_client):
    asset = next((DIST / "assets").iterdir()).name
    r = await raw_client.get(f"/static/assets/{asset}")
    assert r.status_code == 200
    assert "immutable" in r.headers["cache-control"]


# --- the wall ---------------------------------------------------------------

def test_wall_keys_in_every_locale():
    locales = {p.stem: json.loads(p.read_text()) for p in (ROOT / "web" / "src" / "locales").glob("*.json")}
    vue = (ROOT / "web" / "src" / "views" / "WallView.vue").read_text()
    keys = set(re.findall(r'"(wall\.[a-z_]+)"', vue))
    assert "wall.title_calendar" in keys and "wall.title_${" not in vue
    for lang, d in locales.items():
        assert keys <= d.keys(), f"{lang} lacks {keys - d.keys()}"



def test_german_says_du():
    """Every HM app addresses the reader as du; a machine translation defaults to Sie."""
    formal = re.compile(r"\b(Sie|Ihnen|Ihr|Ihre[nmrs]?)\b")
    de = json.loads((ROOT / "web" / "src" / "locales" / "de.json").read_text())
    sources = [json.dumps(json.loads(p.read_text()), ensure_ascii=False)
               for p in (ROOT / "hmbi" / "sources").glob("*/source.json")]
    assert not [k for k, v in de.items() if formal.search(v)]
    assert not [s for s in sources if formal.search(s)]

# --- the poller in its own container ---------------------------------------

async def test_web_process_does_not_poll_when_external(monkeypatch):
    from hmbi import telegram
    monkeypatch.setenv("HMBI_TELEGRAM_POLLER", "external")
    with patch.object(telegram, "TelegramPoller") as P, \
         patch("hmbi.runtime.get", return_value="123:abc"):
        assert await telegram.restart_poller() is False
        P.assert_not_called()


class _FakePoller:
    started = []

    def __init__(self, token, handler):
        self.token = token
        self.last_cycle = time.monotonic()

    async def start(self):
        _FakePoller.started.append(self.token)

    async def stop(self):
        pass


async def test_standalone_poller_follows_a_saved_token(tmp_path, monkeypatch):
    from hmbi import poller
    monkeypatch.setattr(poller, "HEARTBEAT", tmp_path / "alive")
    monkeypatch.setattr(poller, "CHECK_EVERY", 0.01)
    tokens = iter(["", "111:aaa", "111:aaa", "222:bbb"] + ["222:bbb"] * 50)
    _FakePoller.started = []
    stop = asyncio.Event()

    async def token():
        return next(tokens)

    with patch("hmbi.telegram.TelegramPoller", _FakePoller), \
         patch("hmbi.telegram.bot_token", side_effect=token), \
         patch("hmbi.telegram.note_bot", AsyncMock()), \
         patch.object(poller, "_wait_for_schema", AsyncMock()):
        task = asyncio.create_task(poller.run(stop))
        for _ in range(200):
            if len(_FakePoller.started) >= 2:
                break
            await asyncio.sleep(0.01)
        stop.set()
        await task
    assert _FakePoller.started == ["111:aaa", "222:bbb"]
    assert poller.alive()


def test_alive_is_false_for_a_stale_heartbeat(tmp_path, monkeypatch):
    from hmbi import poller
    hb = tmp_path / "alive"
    monkeypatch.setattr(poller, "HEARTBEAT", hb)
    assert not poller.alive()
    hb.touch()
    assert poller.alive()
    old = time.time() - poller.STALE_AFTER - 5
    os.utime(hb, (old, old))
    assert not poller.alive()
