"""Base-path mounting (hmkit contract/spec.md §2, docs/architecture.md, "Mounting").

HMC may serve this app under a name prefix instead of at the origin's root, so
every route it declares stays reachable at a name that never collides with
another app on the same shared origin. `HMBI_BASE_PATH`, default `/`.
Accepts `/` or `/<name>` matching `^/[a-z][a-z0-9]{1,23}$`; anything else
refuses startup naming the variable — a malformed base is a misconfiguration
that must fail loudly at start, not serve 404s until somebody notices.
Ported from hmtrip's `app/mount.py`, same shape so a
person who has read one reads the other for free.

`BASE` is `""` for `/` and `/<name>` otherwise, so `url(p) = BASE + p` is
exactly `p` when standalone. **Every root-relative URL the app emits goes
through `url()`** — explicit, not an output rewriter, because a rewriter
misses JS, JSON and headers silently, and `url()` is grep-able so a test can
prove its absence.
"""
from __future__ import annotations

import html
import os
import re
import sys

_PATTERN = re.compile(r"^/[a-z][a-z0-9]{1,23}$")


def _base_path() -> str:
    raw = os.environ.get("HMBI_BASE_PATH", "/")
    if raw == "/":
        return ""
    if not _PATTERN.match(raw):
        sys.exit(
            "HMBI_BASE_PATH must be \"/\" or \"/<name>\" matching "
            f"^/[a-z][a-z0-9]{{1,23}}$ (hmkit contract/spec.md §2), got {raw!r}"
        )
    return raw


# Computed once at import, like every other environment-read constant here
# (hmbi.config.settings) — tests that need a different value monkeypatch the
# environment and `importlib.reload(mount)`.
BASE = _base_path()
# Everything the app names itself by (contract 2.23 §2 rule 8: the contract's `app`, the token's
# apps entry, the HMC app key's name, hm:// uris, browser storage and cache names) is NAME, never
# a literal, so a second install under `/hmbi2` is its own app. "hmbi" standalone.
NAME = BASE.lstrip("/") or "hmbi"
# What a person sees for this install, in the web manifest (`HMBI_DISPLAY_NAME`, set by HMC).
DISPLAY = os.environ.get("HMBI_DISPLAY_NAME", "").strip() or "HMbi"


def base() -> str:
    """`BASE`, through a function rather than a bare import — a bare
    `from .mount import BASE` copies today's value and goes stale across a
    test's `importlib.reload(mount)`, where a function stays live because its
    own `__globals__` is this module's (reloaded) namespace."""
    return BASE


def url(p: str) -> str:
    """`BASE + p` for a root-relative `p`.

    Every emitted root-relative URL goes through this: HTML
    href/src/action, every `RedirectResponse`, `Location` headers, the
    manifest's icon URLs, and anything else the server writes into a
    response body.
    """
    assert p.startswith("/"), f"url() takes a root-relative path, got {p!r}"
    return BASE + p


class MountMiddleware:
    """Outermost ASGI middleware; a no-op with BASE empty.

    With a non-empty BASE: `BASE` alone redirects 308 to `BASE/`, and `/`
    302 to `BASE/`; `BASE/...` is served with the prefix stripped from
    `scope["path"]` (and `scope["root_path"]` set to `BASE`), so every route
    underneath sees the same path it would standalone; anything else is 404
    — HMC is the only thing that may put another app's traffic on this
    origin, and it always addresses this app under `BASE`.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if not BASE or scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        if path == BASE:
            await _redirect(send, BASE + "/")
            return
        if path == "/":
            # Only the app's own hostname ever sends "/" here: on HMC's
            # origin Traefik gives "/" to HMC. So the LAN break-glass
            # address keeps working while mounted. 302, not 308: unenroll
            # takes the base path away again.
            await _redirect(send, BASE + "/", 302)
            return
        if path.startswith(BASE + "/"):
            scope = dict(scope)
            scope["path"] = path[len(BASE):]
            scope["root_path"] = scope.get("root_path", "") + BASE
            await self.app(scope, receive, send)
            return
        await _not_found(send)


async def _redirect(send, location: str, status: int = 308) -> None:
    await send({"type": "http.response.start", "status": status,
               "headers": [(b"location", location.encode())]})
    await send({"type": "http.response.body", "body": b""})


async def _not_found(send) -> None:
    await send({"type": "http.response.start", "status": 404,
               "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"not found"})


# --- served asset substitution (docs/architecture.md, "Mounting") ---------------
#
# One image is built once, with the frontend base baked in as the literal
# placeholder below (Vite `base`, web/src/base.ts). The server substitutes it
# for the real BASE — "" standalone, "/hmbi" mounted — in every text asset it
# serves, so the same `web/dist` answers correctly at "/" and at "/hmbi/".
# Memoised per file: the bytes on disk never change once the image is built,
# so the substitution runs once per process, not once per request.

PLACEHOLDER = "/__HMBI_BASE__"
# The install's name (`NAME`), for the browser storage and cache names (web/src/base.ts, sw.js).
NAME_PLACEHOLDER = "__HMBI_NAME__"
# The install's display name (`DISPLAY`), the page title in index.html (contract 2.23 §9).
DISPLAY_PLACEHOLDER = "__HMBI_DISPLAY__"
_SUBST_SUFFIXES = (".js", ".css", ".html", ".webmanifest")
_served_cache: dict[str, bytes] = {}


def served_bytes(path: str) -> bytes | None:
    """The bytes hmbi serves for a file under `web/dist`, `PLACEHOLDER`
    substituted for `BASE` when the extension is one that can carry it.
    `None` if the file does not exist. Not thread-safe against a concurrent
    first read of the SAME path — worst case is redundant work, never a
    wrong answer, since every reader computes the identical bytes."""
    cached = _served_cache.get(path)
    if cached is not None:
        return cached
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as f:
        raw = f.read()
    if path.endswith(_SUBST_SUFFIXES):
        text = raw.decode("utf-8").replace(PLACEHOLDER, BASE).replace(NAME_PLACEHOLDER, NAME)
        if path.endswith(".html"):
            text = text.replace(DISPLAY_PLACEHOLDER, html.escape(DISPLAY))
        raw = text.encode("utf-8")
    _served_cache[path] = raw
    return raw
