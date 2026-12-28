"""Stage C (1.2.0): UI and kit fit.

Each test names the defect it keeps from coming back.
"""

import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "web" / "src"
DIST = ROOT / "web" / "dist"
KIT = Path(os.environ.get("HMKIT_ROOT", ROOT.parent / "hmkit"))
built = pytest.mark.skipif(not (DIST / "index.html").exists(), reason="frontend not built")

PLURAL = (".zero", ".one", ".two", ".few", ".many", ".other")


def _src():
    for p in SRC.rglob("*"):
        if p.is_file() and p.suffix in (".vue", ".ts") and "vendor" not in p.parts:
            yield p


# --- the connection light's probe --------------------------------------------

async def test_ping_is_public_capped_and_uncached(raw_client):
    r = await raw_client.get("/api/ping")
    assert r.status_code == 200 and r.content == b""
    assert "no-store" in r.headers["cache-control"]
    r = await raw_client.get("/api/ping?bytes=10000000")
    assert len(r.content) == 64 * 1024, "an uncapped size parameter is a free amplifier"


# --- the manifest and icons answered with index.html until 1.2.0 ------------

@built
@pytest.mark.parametrize("path,ctype", [
    ("/favicon.svg", "image/svg+xml"),
    ("/icon-192.png", "image/png"),
    ("/icon-512.png", "image/png"),
])
async def test_root_files_are_themselves(raw_client, path, ctype):
    r = await raw_client.get(path)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith(ctype)
    assert "no-cache" in r.headers["cache-control"]


@built
async def test_manifest_follows_accept_language_with_hashed_icons(raw_client):
    # hmbi#18: the manifest was English for everyone and its icons unhashed,
    # so Android kept the old artwork by URL through every re-install.
    r = await raw_client.get("/manifest.webmanifest", headers={"Accept-Language": "de-DE,de;q=0.9,en;q=0.5"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    assert "no-cache" in r.headers["cache-control"] and "Accept-Language" in r.headers["vary"]
    m = r.json()
    assert m["lang"] == "de"
    srcs = [i["src"] for i in m["icons"]]
    assert all(re.fullmatch(r"/icon-\d+\.[0-9a-f]{10}\.png", s) for s in srcs), srcs
    icon = await raw_client.get(srcs[0])
    assert icon.status_code == 200 and "immutable" in icon.headers["cache-control"]
    assert (await raw_client.get("/icon-192.0000000000.png")).status_code == 404
    r = await raw_client.get("/manifest.webmanifest", headers={"Accept-Language": "fr, ru;q=0.8"})
    assert r.json()["lang"] == "ru"
    assert (await raw_client.get("/manifest.webmanifest")).json()["lang"] == "en"


@built
def test_head_block():
    html = (DIST / "index.html").read_text()
    assert "viewport-fit=cover" in html
    assert 'name="color-scheme" content="light dark"' in html
    m = re.search(r'rel="apple-touch-icon" sizes="180x180" href="([^"]+)"', html)
    # "in", not startswith: the built artifact still carries the
    # "/__HMBI_BASE__" placeholder (docs/architecture.md, "Mounting") ahead of it.
    assert m and "/static/assets/icon-180-" in m.group(1), "iOS caches the icon by URL: hash it"


def test_icons_are_not_blank():
    # The 0.x icons were a flat red square: one colour, no artwork.
    from PIL import Image
    im = Image.open(ROOT / "web" / "public" / "icon-192.png").convert("RGB")
    assert len(im.getcolors(1 << 16) or []) > 2


# --- licence -----------------------------------------------------------------

def test_license_is_mit_and_ships():
    # One licence across every HM repository (hmkit blocks/oss.md). The source link is a courtesy.
    assert (ROOT / "LICENSE").read_text().startswith("MIT License")
    assert re.search(r"^COPY .*LICENSE", (ROOT / "Dockerfile").read_text(), re.M)
    # Sign-in is HMC's page now (hmbi#109); the one screen of ours a person sees without access
    # keeps the link.
    page = (SRC / "views" / "NoAccessView.vue").read_text()
    assert "github.com/labmk/hmbi" in page, "the source link stays on the no-access screen"
    assert "MIT" in page and "AGPL" not in page


# --- translations ------------------------------------------------------------

def _base(k):
    for s in PLURAL:
        if k.endswith(s):
            return k[: -len(s)]
    return k


def test_locales_have_the_same_keys():
    sets = {l: {_base(k) for k in json.loads((SRC / "locales" / f"{l}.json").read_text())}
            for l in ("en", "ru", "de")}
    for l in ("ru", "de"):
        assert sets[l] == sets["en"], (l, sorted(sets["en"] ^ sets[l])[:20])


def test_every_used_key_exists():
    en = {_base(k) for k in json.loads((SRC / "locales" / "en.json").read_text())}
    missing = set()
    for p in _src():
        s = p.read_text()
        for k in re.findall(r"""\bt[n]?\(\s*["']([a-z0-9_.]+)["']""", s):
            if k not in en:
                missing.add((p.name, k))
    assert not missing, sorted(missing)


# --- the kit fit -------------------------------------------------------------

EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿←-⇿]")


def test_no_emoji_glyphs():
    hits = [(p.name, m.group(0)) for p in _src() for m in EMOJI.finditer(p.read_text())]
    assert not hits, hits


def test_local_glyphs_do_not_shadow_the_kit():
    kit = set(re.findall(r"^\s{2}([a-z]+):", (SRC / "vendor" / "icons.js").read_text(), re.M))
    local = set(re.findall(r"^\s{2}([a-z]+):", (SRC / "icons.ts").read_text(), re.M))
    assert kit and local and not (kit & local), kit & local


def test_icon_renders_only_table_glyphs():
    icon = (SRC / "components" / "Icon.vue").read_text()
    assert 'v-html="svg"' in icon and "glyph(props.name" in icon


@pytest.mark.skipif(not KIT.exists(), reason="hmkit clone not present")
@pytest.mark.parametrize("vendored,canonical", [
    ("styles/tokens.css", "design/tokens.css"),
    ("vendor/primitives.css", "design/primitives.css"),
    ("vendor/netdot.js", "ui/netdot.js"),
    ("vendor/netdot.css", "ui/netdot.css"),
    ("vendor/icons.js", "ui/icons.js"),
])
def test_vendored_byte_identical(vendored, canonical):
    assert (SRC / vendored).read_bytes() == (KIT / canonical).read_bytes()


def test_no_hand_made_buttons_or_folds():
    # The kit's primitives own these now; a scoped copy is how they drift.
    rule = re.compile(r"^\s*\.(btn-primary|btn-secondary|btn-sm|foldsec|fold-body|fold-sub)\b[^\n]*\{", re.M)
    hits = [p.name for p in _src() if p.suffix == ".vue" and rule.search(p.read_text())]
    assert not hits, hits


def test_inputs_floor_is_16px():
    assert "input, select, textarea { font-size: max(16px, 1em) !important; }" in (
        SRC / "styles" / "main.css").read_text()



# --- the account menu (hmkit blocks/ui.md, 3.03.0; App settings 7.04.0) -------------------

def test_account_menu_is_five_rows_and_settings_is_account():
    # Why: the menu is the same rows in every app. HMC's page is the first line of Account,
    # not a menu row, and the old Settings address redirects so bookmarks keep working. App
    # settings is HMC's page for hmbi, drawn for admins only (HMC refuses it to anyone else).
    menu = (SRC / "components" / "UserMenu.vue").read_text()
    assert len(re.findall(r'class="item[ "][^>]*role="menuitem"', menu)) == 5
    assert re.search(r'v-if="user\?\.role === \'admin\'"[^>]*href="/_hmc/registry/hmbi"', menu)
    assert 'href="/_hmc/account"' not in menu and "/settings" not in menu
    assert 'go(\'/account\')' in menu and "location.reload()" in menu and "/_hmc/logout" in menu
    router = (SRC / "router" / "index.ts").read_text()
    assert 'path: "/account"' in router and 'path: "/settings", redirect: "/account"' in router
    assert 'href="/_hmc/account"' in (SRC / "views" / "AccountView.vue").read_text()
