"""hmbi main entry point."""

import base64
import hashlib
import json
import logging
import mimetypes
import os
import re
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
import hmbi.runtime as runtime
from hmbi import carried, mount, policy, purposes
from hmbi.config import settings, check_secret_key
from hmbi.database import init_db, close_db, health_check
from hmbi.api import sources as sources_api
from hmbi.api import sync as sync_api
from hmbi.api import (calendar, ical, telegram, caldav, auth, menu, review, backup,
                      settings as settings_api, items, reminders, search, export, routing,
                      views, widgets)
from hmbi.reminder import start_reminder_engine, stop_reminder_engine

logger = logging.getLogger(__package__)

async def _first_copy() -> None:
    """HMC's first copy has arrived: the people become rows and the bot starts if there is a token.
    Run on the loop, from the poll thread."""
    from hmbi.auth import sync_people
    from hmbi.database import db_session_factory
    from hmbi.telegram import restart_poller
    try:
        async with db_session_factory() as session:
            await sync_people(session, runtime.people())
        await restart_poller()
    except Exception:
        logger.exception("handling HMC's first copy failed")


async def _changed(before: dict, after: dict) -> None:
    """A new copy from HMC: what a save on the old admin pages did at once. The people rows follow
    HMC's list. (The bot token is no longer HMC's: saving it in Plugins restarts the poller, and
    the pod's poller container looks at the database, hmbi/poller.py.)"""
    from hmbi.auth import sync_people
    from hmbi.database import db_session_factory
    try:
        async with db_session_factory() as session:
            await sync_people(session, runtime.people())
        # What the old policy save did at once: with drop-ins turned off, stop the fetches
        # already running (hmbi/sources). Compared to the copy before, so a start is not a change.
        if before.get("source_dropins_allowed") is True and after.get("source_dropins_allowed") is not True:
            from hmbi.sources import stop_dropin_fetches
            stop_dropin_fetches()
    except Exception:
        logger.exception("handling a change from HMC failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    check_secret_key()
    await init_db()

    # Settings and people come from HMC (hmbi/runtime.py): the hooks first, then the pull, which
    # returns at once (HMC reads the document from the running app, so serving must not wait for
    # it). Without HMBI_HMC_URL and HMBI_HMC_APP_KEY this raises and the app does not start.
    import asyncio
    loop = asyncio.get_running_loop()
    runtime.on_first(lambda: asyncio.run_coroutine_threadsafe(_first_copy(), loop))
    runtime.on_change(lambda before, after: asyncio.run_coroutine_threadsafe(_changed(before, after), loop))
    runtime.start()

    # Telegram poller, restarted again whenever the token is saved. With
    # HMBI_TELEGRAM_POLLER=external (the pod) this is a no-op and the poller
    # runs in its own container: `python -m hmbi.poller`.
    from hmbi.telegram import restart_poller, stop_poller
    await restart_poller()

    # Start reminder engine
    await start_reminder_engine(check_interval=60)

    from hmbi import housekeeping
    await housekeeping.start()

    # Snapshots are on request only (contract 1.3, hmbi/snapshot.py); a
    # crash mid-copy leaves a .part that nothing else would ever remove.
    from hmbi.snapshot import clean_parts
    clean_parts()

    # Source plugins, CalDAV among them, each on its own interval (hmbi/sources)
    from hmbi import sources
    await sources.start_scheduler()

    # Documents staged on a phone, read into proposals off the request (hmbi/api/sync.py)
    from hmbi.jobs import run_worker
    _stage_stop = asyncio.Event()
    _stage_worker = asyncio.create_task(run_worker(sync_api.JOB, sync_api.run_document_job, _stage_stop))

    # Watched folder: a scan plus a job worker (hmbi/folder_watch.py)
    try:
        from hmbi.folder_watch import start_folder_watcher
        await start_folder_watcher()
    except Exception:
        logger.exception("folder watcher did not start")

    yield

    # Shutdown
    _stage_stop.set()
    await asyncio.gather(_stage_worker, return_exceptions=True)
    await stop_poller()
    await stop_reminder_engine()
    await housekeeping.stop()
    await sources.stop_scheduler()
    try:
        from hmbi.folder_watch import stop_folder_watcher
        await stop_folder_watcher()
    except Exception:
        logger.exception("folder watcher did not stop cleanly")
    await close_db()


# No /docs, /redoc or /openapi.json: they answered without a login and map the
# whole API for anyone who reaches the address (hmbi#8, phase 0).
app = FastAPI(
    title=settings.app_name,
    version=settings.version,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

# Include API routers
app.include_router(auth.router)
app.include_router(menu.router)
app.include_router(ical.router)
app.include_router(telegram.router)
app.include_router(caldav.router)
app.include_router(sources_api.router)
app.include_router(review.router)
app.include_router(backup.router)
app.include_router(routing.router)
# Before views: its POST items/document (New document, a staged file) is matched first.
app.include_router(sync_api.router)
app.include_router(views.router)
app.include_router(calendar.router)
app.include_router(widgets.router)
for _r in (settings_api, items, reminders, search, export):
    app.include_router(_r.router)

# Innermost (added first): a §16 `Idempotency-Key` replays the route's own answer, after every
# guard below has let the request through (hmbi/idempotency.py).
from hmbi.idempotency import IdempotencyMiddleware  # noqa: E402
app.add_middleware(IdempotencyMiddleware)

_DIST = "web/dist"


@app.get("/static/{path:path}", include_in_schema=False)
async def static_file(path: str):
    """The built frontend, `web/dist/**`, replacing Starlette's `StaticFiles`
    (mount only when the SPA has been built).

    Not a directory mount: a `.js`/`.css`/`.html`/`.webmanifest` file needs
    the build-time `/__HMBI_BASE__` placeholder substituted for the real
    mount BASE before it reaches a browser (`mount.served_bytes`,
    docs/architecture.md, "Mounting") — StaticFiles streams bytes off disk
    unchanged and cannot do that.
    """
    # normpath collapses "..", so a resolved path outside _DIST is caught by
    # the prefix check below rather than trusted.
    safe = os.path.normpath(os.path.join(_DIST, path))
    if safe != _DIST and not safe.startswith(_DIST + os.sep):
        return PlainTextResponse("not found", status_code=404)
    body = mount.served_bytes(safe)
    if body is None:
        return PlainTextResponse("not found", status_code=404)
    ctype = mimetypes.guess_type(safe)[0] or "application/octet-stream"
    return Response(body, media_type=ctype)


@app.get("/api/version")
async def version():
    """Unauthenticated version endpoint — must be readable when signing in is broken."""
    return {"app": settings.app_name, "version": settings.version,
            "source_dropins_allowed": policy.get("source_dropins_allowed") is True}


@app.get("/.well-known/hm-app.json", include_in_schema=False)
async def hm_app_contract():
    """hm-app contract 2.11 (hmkit contract/spec.md §1, §4, §8). Unauthenticated — HMC (and `contract-check`) must read
    this before anyone can sign in. Every URL relative to `base_path`."""
    return JSONResponse({
        # Contract 2.11 (hmkit 7.16.0): `profile: ["birth_date"]`, so HMC puts each household
        # person's birth date in the app state. Declaration only; the app does not store it yet.
        # Contract 2.2 (hmkit 7.03.0): `place: "status"` on hmbi's Status node, so HMC shows it in
        # its Status section.
        # Contract 2.1 (hmkit 7.02.0): `household` read for whom a connection concerns.
        # Contract 2.12 (hmkit 7.18.0): the menu's one `place: plugins` group is the app's own
        # Plugins card, and no settings item says `place: plugins` any more.
        # Contract 2.0 (HMC#527): HMC speaks one major, and an app declares it. What the
        # document carries: storage + admin.backup (hmbi/snapshot.py), the AI purposes
        # (hmbi/purposes.py), the routing routes, `badge` and `ingest.scan`
        # (hmbi/api/routing.py), `observability` (spec §12), `views` (spec §13,
        # hmbi/api/views.py), `settings` (hmbi#109: HMC stores every instance value and the app
        # pulls them, hmbi/runtime.py) and `menu` (HMC#557: the administration is HMC's to
        # draw, hmbi/api/menu.py; the app has no Administration page). The photo library, sync
        # board and receipts ask nothing of an app without them. The deploy label
        # (hm-deploy.json) keeps its own 1.N.
        # Contract 2.20: the AI purposes go through HMC's gateway (hmbi/llm.py, hmbi/hmai.py).
        # Contract 2.22: `widgets`, today's count and the next events (hmbi/api/widgets.py).
        # Contract 2.23: instance-clean, `app` and every self-name is the base path's (mount.NAME);
        # 2.24's Send to asks nothing of an app without `file`.
        # Contract 2.25: `sync`, the carried copy with a window on occurrences and staged files
        # (hmbi/carried.py, hmbi/stage.py, hmbi/api/sync.py), the write headers on every action
        # (hmbi/idempotency.py).
        # Contract 2.26: the calendar's list answers a date range (hmbi/api/calendar.py `_between`).
        "contract": "2.36",
        "profile": ["birth_date"],
        "app": mount.NAME,
        "name": settings.app_name,
        "version": settings.version,
        "base_path": mount.BASE or "/",
        # hashed (hmkit 6.02.2): HMC's tile and the phone cache the icon by URL,
        # so a redrawn icon only shows once its path moves. Unbuilt: the plain name.
        "icon": f"icon-192.{h}.png" if (h := _icon_hash("icon-192.png")) else "icon-192.png",
        "health": "api/healthz",
        # Always: hmbi runs only under HMC (hmbi#109), which signs everyone in and holds the settings.
        "managed_by": "hmc",
        "anonymous": False,
        "sso": {"accepts": "hm-access/1"},
        "settings": instance_settings(),
        # HMC's token carries the level: no `admin.users` (removed in contract 2.0).
        "admin": {"backup": "api/admin/hmc/backup"},
        # Everything durable (spec §8). No `config`: runtime settings are HMC's
        # (hmbi/runtime.py). The `incoming` deploy-label volume is durable without a key:
        # HMC keeps it at <root>/data/hmbi/incoming, inside what it backs up.
        "storage": {"data": "/data/hmbi/data", "snapshots": "/data/hmbi/data/backups"},
        # The poller is live (hmbi/telegram.py); it has no HMC setting: the token is the app's
        # own (Plugins, Telegram).
        "bots": [{"id": "telegram", "settings": []}],
        # 1.6 §10: the jobs a model does here, each with one `purpose` setting
        # in `settings`. No `ocr`: Tesseract stays until measured (purposes.py).
        # `gateway`: a model is asked through HMC (POST /_hmc/ai/run), which holds the keys.
        "ai": {"purposes": [purposes.PURPOSE], "gateway": True},
        # 1.8 §11: HMC's upload point, its search box and its receipts.
        **routing.declaration(),
        "observability": {"metrics": "metrics", "series": OBS_SERIES},
        "views": "api/hm/views",
        "sync": carried.declaration(),
        "widgets": "api/hm/widgets",
        "menu": "api/menu",
        # Contract 2.14: each Telegram chat waiting for an admin's approval (hmbi/api/menu.py).
        "attention": "api/menu/attention",
    })


# The instance settings HMC stores and the app pulls (contract 2.0, hmbi/runtime.py). `ref` names
# the kind of thing HMC may fill a key from; a secret is held in memory only. Deploy-layer items
# the schema used to list (base path, managed by, proxies, data directory) are not settings.
INSTANCE_SETTINGS = [
    {"key": "theme", "layer": "instance", "type": "enum", "choices": list(runtime.THEMES),
     "default": "auto", "ref": "hm/theme", "label": "Theme",
     "help": "auto follows the device", "group": "look"},
    {"key": "timezone", "layer": "instance", "type": "string", "default": "UTC",
     "ref": "hm/timezone", "label": "Time zone",
     "help": "The zone dates and reminders are reckoned in, as an IANA name such as Europe/Paris.",
     "group": "look"},
    {"key": "home", "layer": "instance", "type": "location", "ref": "hm/location",
     "label": "Home", "help": "Where the household lives, from HMC. Names the town in the "
     "extraction prompt; its region picks the school holidays.", "group": "ai"},
    # contract 1.6 §10: one setting per declared AI purpose (hmbi/purposes.py)
    purposes.schema_entry(),
    # The household policy (hmbi/policy.py), set in HMC since 2.04.0. Household decisions are
    # HMC's, so the Administration page that held them shows them read-only.
    {"key": "hosted_llm_allowed", "layer": "instance", "type": "bool", "default": False,
     "label": "Hosted models allowed",
     "help": "Whether OpenAI, Anthropic or Gemini may read a family document at all. A key "
     "in HMC is not consent: with this off the reader runs locally only.", "group": "ai"},
    {"key": "source_dropins_allowed", "layer": "instance", "type": "bool", "default": False,
     "label": "Source drop-ins allowed",
     "help": "Whether code a person puts in data/sources may be imported and run.",
     "group": "sources"},
    # An enum, the choices filled from HMC's people when the document is read
    # (`instance_settings`). `none` is always there: an enum needs a choice, and the document may
    # be read before HMC has listed anyone.
    {"key": "folder_owner", "layer": "instance", "type": "enum", "choices": [policy.NOBODY],
     "default": policy.NOBODY, "choices_labels": {policy.NOBODY: "Nobody"},
     "label": "Watched folder owner",
     "help": "Who owns a file dropped in the root of the watched folder. Nobody leaves it where it "
     "is; a file in a subfolder goes to the person it is named for.", "group": "sources"},
]


def instance_settings() -> list[dict]:
    """INSTANCE_SETTINGS with the folder owner's choices filled from HMC's people (those with a
    level in hmbi, named by handle and labelled by their name), read when the document is. HMC
    reads the document at an Update, so a person added since appears at the next one."""
    people = {h: p.get("display") or h for p in runtime.people()
              if (h := str(p.get("handle") or "").strip()) and h != policy.NOBODY
              and p.get("level") in ("user", "admin")}
    owner = {"choices": [policy.NOBODY, *people], "choices_labels": {policy.NOBODY: "Nobody", **people}}
    return [{**s, **owner} if s["key"] == "folder_owner" else s for s in INSTANCE_SETTINGS]


# Contract 1.10 §12: the families worth a panel; the meaning is the panel's title.
OBS_SERIES = [{"name": n, "meaning": m} for n, m in (
    ("hmbi_build_info", "Running version"),
    ("hmbi_users_total", "Accounts"),
    ("hmbi_events_total", "Calendar events"),
    ("hmbi_tasks_open", "Open tasks"),
    ("hmbi_tasks_total", "Tasks, done included"),
    ("hmbi_reminders_enabled", "Reminders on"),
    ("hmbi_db_bytes", "Database size"),
    ("hmbi_snapshot_age_seconds", "Newest snapshot age"),
    ("hmbi_reminder_tick_age_seconds", "Since the last reminder pass"),
    ("hmbi_snapshot_failed_total", "Snapshot failures"),
)]


@app.get("/api/ping")
async def ping(bytes: int = 0):
    """The connection light's probe (hmkit ui/netdot.js). Unauthenticated and
    content-free, so the light works before anyone is signed in; `bytes` returns
    that many zeros for a throughput estimate, capped at 64 KB because an
    uncapped size parameter is a free amplifier. Under /api/ so the service
    worker never answers it from a cache."""
    size = max(0, min(int(bytes or 0), 64 * 1024))
    return Response(b"0" * size, media_type="application/octet-stream",
                    headers={"Cache-Control": "no-store", "Timing-Allow-Origin": "*"})


# Files the browser and iOS ask for at the ROOT. Until 1.2.0 every one of
# these fell through to the SPA fallback and came back as index.html with a
# 200: the manifest, the favicon and the home-screen icon were all an HTML
# page, so the installed app had no icon and no manifest at all.
_ROOT_FILES = {
    "favicon.svg": "image/svg+xml",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
}


def _root_file(name: str):
    path = os.path.join("web/dist", name)
    if not os.path.exists(path):
        return PlainTextResponse("not found", status_code=404)
    # no-cache, not immutable: these names never change, so the browser must
    # ask each time or a new icon is never seen (hmkit design/webapp.md §3).
    return FileResponse(path, media_type=_ROOT_FILES[name], headers={"Cache-Control": "no-cache"})


for _name in _ROOT_FILES:
    app.add_api_route(f"/{_name}", (lambda n: lambda: _root_file(n))(_name),
                      methods=["GET"], include_in_schema=False)


# The manifest is built per request (hmkit design/webapp.md §3, hmbi#18):
# its icon URLs carry a content hash, because Android caches a home-screen
# icon by URL just as iOS does, so a stable name kept the old artwork through
# every re-install; and its language follows Accept-Language, because the
# name and description are read once, at install, before anyone signs in.
# The unhashed /icon-*.png stay, no-cache, for installs made before this.
_MANIFEST_TEXT = {
    "en": "Family daily-planning assistant",
    "de": "Tagesplaner für die Familie",
    "ru": "Семейный планировщик дня",
}
_ICON_NAMES = ("icon-192.png", "icon-512.png")


def _icon_hash(name: str) -> str | None:
    try:
        with open(os.path.join("web/dist", name), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:10]
    except OSError:
        return None


def _manifest_lang(header: str) -> str:
    """The first supported language in Accept-Language, by q, else English."""
    ranked = []
    for i, part in enumerate(header.split(",")):
        tag, _, params = part.strip().partition(";")
        q = 1.0
        if params.strip().startswith("q="):
            try:
                q = float(params.strip()[2:])
            except ValueError:
                q = 0.0
        ranked.append((-q, i, tag.strip().lower().split("-")[0]))
    for _, _, lang in sorted(ranked):
        if lang in _MANIFEST_TEXT:
            return lang
    return "en"


@app.get("/manifest.webmanifest", include_in_schema=False)
async def manifest(request: Request):
    path = os.path.join("web/dist", "manifest.webmanifest")
    raw = mount.served_bytes(path)
    if raw is None:
        return PlainTextResponse("not found", status_code=404)
    m = json.loads(raw)
    lang = _manifest_lang(request.headers.get("accept-language", ""))
    m["lang"] = lang
    m["description"] = _MANIFEST_TEXT[lang]
    m["name"] = m["short_name"] = mount.DISPLAY
    for icon in m.get("icons", []):
        # basename, not lstrip("/"): mounted, src already carries BASE (e.g.
        # "/hmbi/icon-192.png"), and lstrip would leave "hmbi/icon-192.png".
        name = os.path.basename(icon["src"])
        h = _icon_hash(name) if name in _ICON_NAMES else None
        if h:
            icon["src"] = mount.url(f"/{name[:-4]}.{h}.png")
    # no-cache, or a new icon URL inside it is never seen.
    return Response(json.dumps(m, ensure_ascii=False), media_type="application/manifest+json",
                    headers={"Cache-Control": "no-cache", "Vary": "Accept-Language"})


@app.get("/icon-{size}.{digest}.png", include_in_schema=False)
async def hashed_icon(size: str, digest: str):
    name = f"icon-{size}.png"
    if name not in _ICON_NAMES or _icon_hash(name) != digest:
        return PlainTextResponse("not found", status_code=404)
    # immutable: the hash is what moves.
    return FileResponse(os.path.join("web/dist", name), media_type="image/png",
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/api/health")
async def health():
    """Deep health: touches the database. 503 when it cannot, because the
    blackbox probe reads the status code, and a 200 saying "degraded" in the
    body is a probe that cannot fail."""
    healthy = await health_check()
    if not healthy:
        return JSONResponse({"status": "degraded", "database": "unreachable"}, status_code=503)
    return {"status": "ok", "database": "connected"}


@app.get("/api/healthz")
async def healthz():
    """Liveness probe — same as health for now."""
    healthy = await health_check()
    if not healthy:
        return PlainTextResponse("degraded", status_code=503)
    return PlainTextResponse("ok")


@app.get("/metrics")
async def metrics(request: Request):
    """Prometheus text format, for a private caller or a bearer token.

    404 otherwise, not 401: the route's existence is none of the internet's
    business, and it keeps working the same way once a tunnel is added.
    """
    from hmbi import database, metrics as m
    if not m.allowed(request):
        return PlainTextResponse("not found", status_code=404)
    async with database.async_session_maker() as session:
        body = m.render(await m.collect(session))
    return PlainTextResponse(body, media_type="text/plain; version=0.0.4")


_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


@app.middleware("http")
async def csrf_guard(request: Request, call_next):
    """Every state-changing /api request must carry `X-Requested-With: hmbi`.

    HMC's `hm_access` is a cookie, and a browser attaches cookies to a
    form another site submits. It cannot attach a custom header to a
    cross-site request without a CORS preflight, which this app never
    answers, so the header proves the request came from our own pages.
    SameSite=Lax is the first fence; this is the one that does not depend on
    the browser's reading of "site".
    """
    # A Bearer token with no cookie carries no ambient credential a form on
    # another site could ride along — nothing to forge, so nothing to prove
    # (hmkit contract/spec.md §3, docs/architecture.md, "Mounting"). A cookie is
    # still gated on the header even when a Bearer header is ALSO present:
    # only "Bearer and no cookie at all" is exempt.
    auth_header = request.headers.get("authorization", "")
    bearer_only = auth_header[:7].lower() == "bearer " and not request.cookies
    # The contract 1.8 routes (hmbi/api/routing.py) with no cookie at all: no
    # ambient credential either, and a stranger must get §11's 401 from the
    # route, not this guard's 403.
    # The 1.13 views writes likewise (hmbi/api/views.py), and §16's staged files (hmbi/api/sync.py).
    routing_bare = ((request.url.path in routing.PATHS
                     or request.url.path.startswith((views.PREFIX, sync_api.STAGE)))
                    and not request.cookies)
    if (request.method in _UNSAFE and request.url.path.startswith("/api/")
            and not bearer_only and not routing_bare
            and request.headers.get("x-requested-with") != mount.NAME):
        return JSONResponse({"detail": "missing X-Requested-With header"}, status_code=403)
    return await call_next(request)


# One policy for the app. No inline script anywhere, including /offline
# (hmkit contract/spec.md §2 rule 1, docs/architecture.md, "Mounting" — its one
# script moved to static/offline.js); inline style stays allowed because Vue
# binds style attributes. connect-src 'self': the page talks to its own API
# and nothing else. frame-ancestors 'none': nobody frames the admin pages.
_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; "
        "manifest-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'")


@app.middleware("http")
async def response_headers(request: Request, call_next):
    """Security and cache headers on every answer.

    Set here, at the origin, and not only at Traefik: a Cloudflare tunnel
    reaches the app without passing Traefik, so a header that only the proxy
    adds is one the internet never gets (review 2026-09-23).

    Hashed bundles are immutable; the document is always revalidated.
    Without that the shell rests on the browser's heuristic cache rather than
    on the service worker (the hmtree lesson in hmkit design/webapp.md §5).
    """
    response = await call_next(request)
    path = request.url.path
    h = response.headers
    h.setdefault("Content-Security-Policy", _CSP)
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "same-origin")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if path.startswith("/static/assets/") and response.status_code == 200:
        h["Cache-Control"] = "public, max-age=31536000, immutable"
    elif path.startswith("/static/") and response.status_code == 200:
        # Unhashed files beside the bundles (the manifest, icons, sw.js).
        h.setdefault("Cache-Control", "no-cache")
    elif path.startswith("/api/"):
        h.setdefault("Cache-Control", "no-store")
    elif h.get("content-type", "").startswith("text/html"):
        h.setdefault("Cache-Control", "no-cache")
    return response


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    """A 500 says that something failed, not what: exception text named
    files, hosts and library internals (review 2026-09-23). The log has it."""
    logger.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "Internal error"}, status_code=500)


@app.get("/sw.js")
async def service_worker():
    """The service worker, served from the root so its scope is the whole app.

    `__VERSION__` becomes the version in the image, so every release renames
    the caches and nobody bumps a counter; `__HMBI_BASE__` becomes `BASE`
    (docs/architecture.md, "Mounting"), same as every other served asset. no-cache:
    the browser must ask for this file every time, or a bad worker can never
    be replaced. `Service-Worker-Allowed` is BASE-relative — mounted, the
    worker's own scope is `BASE/`, not the whole origin (spec §2 rule 5).
    """
    path = "web/dist/sw.js"
    raw = mount.served_bytes(path)
    if raw is None:
        return PlainTextResponse("not found", status_code=404)
    body = raw.decode("utf-8").replace("__VERSION__", settings.version)
    return Response(body, media_type="application/javascript",
                    headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": mount.url("/")})


# The offline page's one script, external (hmkit contract/spec.md §2 rule 1,
# docs/architecture.md, "Mounting"): a `<script>` body, however small, is an
# inline script, and the mount gate forbids "'unsafe-inline'" everywhere,
# `/offline` included. `hmbi:locale` — the browser-storage prefix (decision
# 4) — not the pre-1.4.0 `hmbi_locale`.
_OFFLINE_JS = """var T={ru:["Нет связи. Календарь появится, когда соединение вернётся.","Повторить"],
de:["Keine Verbindung. Der Kalender ist wieder da, sobald die Verbindung steht.","Erneut versuchen"]};
var l=(localStorage.getItem("hmbi:locale")||navigator.language||"en").slice(0,2);
if(T[l]){document.documentElement.lang=l;document.getElementById("m").textContent=T[l][0];
document.getElementById("r").textContent=T[l][1];}
"""


@app.get("/offline.js", include_in_schema=False)
async def offline_script():
    return Response(_OFFLINE_JS, media_type="application/javascript", headers={"Cache-Control": "no-cache"})


def _offline_html() -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>HMbi</title>
<style>
:root{{color-scheme:light dark;--bg:#f7f8f9;--text:#191919;--muted:#4d4d4d;--accent:#ff543a;--ink:#0b0b0b}}
@media (prefers-color-scheme:dark){{:root{{--bg:#141414;--text:#e8e8e8;--muted:#a8a8a8}}}}
body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:var(--bg);color:var(--text);font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,system-ui,sans-serif;
padding:16px;box-sizing:border-box;text-align:center}}
h1{{font:600 20px "SF Mono",ui-monospace,monospace;margin:0 0 8px}}p{{color:var(--muted);margin:0 0 24px}}
a{{display:inline-block;min-height:44px;line-height:44px;padding:0 20px;border-radius:8px;
background:var(--accent);color:var(--ink);font-weight:600;text-decoration:none}}
</style></head><body><main>
<h1>HMbi</h1><p id="m">You are offline. Your calendar will be here when the connection is back.</p>
<a id="r" href="{mount.url('/')}">Try again</a></main>
<script src="{mount.url('/offline.js')}"></script></body></html>"""


OFFLINE_HTML = _offline_html()


@app.get("/offline", response_class=HTMLResponse)
async def offline_page():
    """What the service worker shows when there is no network and no cached
    shell. Self-contained beyond its one same-origin script: no stylesheet or
    other fetch it would have to make."""
    return HTMLResponse(OFFLINE_HTML)


@app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def api_not_found(rest: str):
    """An unknown API path is a 404, not the app's HTML with a 200: a
    mistyped call then looked like it worked (review 2026-09-23)."""
    return JSONResponse({"detail": "Not found"}, status_code=404)


@app.get("/{full_path:path}")
async def spa_fallback(full_path: str):
    """Serve SPA for all non-API routes. `served_bytes`, not `FileResponse`:
    index.html carries the same `/__HMBI_BASE__` build placeholder as every
    other asset (docs/architecture.md, "Mounting")."""
    body = mount.served_bytes("web/dist/index.html")
    if body is not None:
        return HTMLResponse(body)
    return JSONResponse({"error": "frontend not built"})


def main():
    import uvicorn
    # The app's own loggers (hmbi.*) had no handler, so INFO lines such as a
    # finished snapshot or a schema migration were dropped.
    # ...and every line goes through the scrubber: httpx logged the Telegram
    # bot token in each request URL (hmbi#8, phase 3).
    from hmbi.logscrub import install
    install(logging.INFO)
    uvicorn.run(
        "hmbi.main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        workers=1,
        proxy_headers=True,
        forwarded_allow_ips=",".join(settings.trusted_proxies),
        # uvicorn's own log config gives uvicorn.access a handler of its own
        # that does not propagate, so the access line (path AND query) never
        # passed the scrubber. A display key rides in `?key=` (hmbi#101):
        # with no config here, uvicorn's loggers propagate to root's
        # scrubbing handler installed above.
        log_config=None,
    )


if __name__ == "__main__":
    main()


# Outermost: strips BASE off the incoming path before FastAPI ever routes it,
# so every route above is written exactly as it would be standalone
# (hmkit contract/spec.md §2, docs/architecture.md, "Mounting"). MUST be the last
# thing done to `app` — anything after this reassignment no longer has
# FastAPI's `.get`/`.include_router`/`.openapi()`/etc, only the plain ASGI
# callable below. `fastapi_app` keeps the unwrapped instance reachable for
# whatever needs FastAPI's own introspection (tests/test_wan_routes.py and
# tests/test_phase4_kit.py walk `.openapi()["paths"]` for the full route
# inventory — same pattern as hmtrip's `app/web.py`).
fastapi_app = app
app = mount.MountMiddleware(app)
