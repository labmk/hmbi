"""Test configuration and fixtures.

Base-path transparency (hmkit contract/spec.md §2, docs/architecture.md,
"Mounting"): CI runs this WHOLE suite a second time with `HMBI_BASE_PATH=/hmbi`
set for the whole process. Every `AsyncClient` request/response pair is
rewritten transparently below — the base is added to an outgoing
root-relative path and stripped again from `Location`, `Set-Cookie: Path=`
and a textual response body — so a test written before mounting existed
still sends "/api/..." and still reads back "/api/..." in whatever comes
back, while the app underneath is genuinely exercised mounted the whole
time. A no-op standalone. Ported from hmtrip's `tests/conftest.py`, same
mechanism, adapted from `starlette.testclient.TestClient` (sync) to
`httpx.AsyncClient` (async), since this suite awaits every call.

Snapshotted once, at import — not read live off `hmbi.mount.BASE` — since
`tests/test_mount_s3.py` deliberately mutates that value mid-session
(`importlib.reload`) to exercise a mounted deployment ALONGSIDE the rest of
the (standalone) suite in one pytest invocation; its own tests build their
own "/hmbi/..." literals and check the real prefixed behaviour directly.
"""

import pytest
import sys
import os
import tempfile
import re
from pathlib import Path

# Support two layouts: checkout (tests beside hmbi/) and image (tests at /app/tests)
for base in [os.path.dirname(__file__), "/app"]:
    hmbi_path = os.path.join(base, "hmbi")
    if os.path.isdir(hmbi_path):
        sys.path.insert(0, base)
        break

os.environ.setdefault("HMBI_ALLOW_WEAK_KEY", "1")
# Kept originals (hmbi/documents.py) go to a throwaway directory, never the host's data volume.
import tempfile  # noqa: E402
# Set, not a default: a parallel worker inherits the first process's environment, and two sharing a
# folder delete each other's files.
os.environ["DOCUMENTS_DIR"] = tempfile.mkdtemp(prefix="hmbi-docs-")

import httpx

# hmbi runs only under HMC (hmbi#109): HMC's token is the only way in and the app refuses to
# start without its keys, and its settings are HMC's copy (hmbi/runtime.py). The suite holds a
# throwaway key and a fixed stand-in, both set before a test module imports the app. A test that
# wants a value calls `runtime.use({...})`.
from tests import hmc as _hmc  # noqa: E402

_hmc.install_env()

from hmbi import runtime as _runtime  # noqa: E402

_runtime.use({})

from hmbi.main import app
from hmbi.config import settings
from hmbi.database import init_db, close_db, reconfigure_database

_PROCESS_BASE = os.environ.get("HMBI_BASE_PATH", "/")
_PROCESS_BASE = "" if _PROCESS_BASE == "/" else _PROCESS_BASE

_TEXTUAL = ("text/html", "application/json", "application/manifest+json",
           "text/javascript", "application/javascript")

_orig_request = httpx.AsyncClient.request


def _strip(text: str) -> str:
    # A mount is a URL prefix, not an arbitrary substring of response data.
    # Keep hm://hmbi/document/1 and /data/hmbi/data intact: corrupting either
    # made correct mounted contract responses fail the routing/storage checks.
    return re.sub(r"(?<![\w/])" + re.escape(_PROCESS_BASE + "/"), "/", text) if _PROCESS_BASE else text


async def _based_request(self, method, url, *args, **kwargs):
    extensions = kwargs.get("extensions") or {}
    # Per-call (extensions={"no_base_prefix": True}) or per-client
    # (client._no_base_prefix = True, for tests/test_mount_s3.py's own
    # fixture, which manages `hmbi.mount.BASE` itself and wants the REAL
    # mounted request/response, not this proxy's illusion of standalone).
    skip = extensions.get("no_base_prefix") or getattr(self, "_no_base_prefix", False)
    if (not skip and _PROCESS_BASE and isinstance(url, str) and url.startswith("/")
            and url != _PROCESS_BASE and not url.startswith(_PROCESS_BASE + "/")):
        url = _PROCESS_BASE + url
    response = await _orig_request(self, method, url, *args, **kwargs)
    if skip or not _PROCESS_BASE:
        return response
    new_headers = []
    for k, v in response.headers.multi_items():
        lk = k.lower()
        if lk == "location":
            v = _strip(v)
        elif lk == "set-cookie":
            v = v.replace(f"Path={_PROCESS_BASE}/", "Path=/")
        new_headers.append((k, v))
    response.headers = httpx.Headers(new_headers)
    ct = (response.headers.get("content-type") or "").split(";")[0].strip()
    if ct in _TEXTUAL and response.content:
        # httpx caches `.text` into `_text` on first read, separately from
        # `_content` — setting only the latter left the cached (unstripped)
        # `.text` behind for anything that reads it after this point.
        stripped = _strip(response.text)
        response._content = stripped.encode(response.encoding or "utf-8")
        response._text = stripped
    return response


httpx.AsyncClient.request = _based_request

# The first person: an HMC admin whose row the suite makes once, and whose token the `client`
# fixture mints afresh (it lives 15 minutes, a session of tests longer).
ADMIN_SUB = "test"
# Every state-changing /api request needs it (hmbi/main.py csrf_guard).
CSRF = {"X-Requested-With": "hmbi"}


async def make_user(sub: str, level: str = "user", display: str | None = None, email: str | None = None):
    """The row behind HMC person `sub` (what their first request would make), returned."""
    from hmbi.auth import for_person
    from hmbi.database import get_session
    async with get_session() as session:
        return await for_person(session, sub, level, display or sub, email)


def hold_policy(**values) -> None:
    """HMC holds these household settings (hosted_llm_allowed, source_dropins_allowed,
    folder_owner), added to whatever else the copy holds. The policy is HMC's since 2.04.0
    (hmbi/policy.py), so a test sets it the way HMC would, not by a route or a row."""
    from hmbi import runtime
    held = runtime.STATE
    runtime.use({**(dict(held.settings) if held is not None else {}), **values},
                list(held.people) if held is not None else [])


def reset_policy() -> None:
    """HMC holds no household policy: every key is its default (everything off)."""
    from hmbi import policy, runtime
    held = runtime.STATE
    if held is not None:
        runtime.use({k: v for k, v in held.settings.items() if k not in policy.DEFAULTS}, list(held.people))


def client_as(sub: str = ADMIN_SUB, level: str | None = "admin"):
    """An async client signed in as HMC person `sub` (None: a token with no hmbi entry)."""
    from httpx import ASGITransport, AsyncClient
    c = AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=CSRF)
    return _hmc.sign_in(c, sub, level)


@pytest.fixture(scope="session", autouse=True)
async def test_db():
    """Create a temporary database for tests, isolated from the production DB."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        test_db_path = f.name

    test_db_url = f"sqlite+aiosqlite:///{test_db_path}"

    # Override settings and reconfigure the module-level engine/session
    original_db_url = settings.database_url
    settings.database_url = test_db_url
    await close_db()
    reconfigure_database(test_db_url)

    await init_db()
    await make_user(ADMIN_SUB, "admin", "Test User", "test@example.com")

    yield

    # Cleanup
    await close_db()
    try:
        os.unlink(test_db_path)
    except Exception:
        pass

    settings.database_url = original_db_url
    reconfigure_database(original_db_url)


@pytest.fixture
def client():
    """Async test client, signed in as the HMC admin."""
    return client_as()


@pytest.fixture
def raw_client():
    """Async test client WITHOUT a token (for the signed-out tests)."""
    from httpx import ASGITransport, AsyncClient
    transport = ASGITransport(app=app)
    return AsyncClient(transport=transport, base_url="http://test", headers=CSRF)
