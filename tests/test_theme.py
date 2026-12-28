"""The instance theme (hm/theme): an enum HMC holds and the app pulls (hmbi/runtime.py). The
page applies it once signed in."""
import sys
from pathlib import Path

import pytest

import hmbi.runtime as runtime

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vendor" / "hmkit" / "tools"))
import hmcontract as hc  # noqa: E402


@pytest.fixture(autouse=True)
def _no_theme_left_behind():
    """HMC's copy is shared by the whole suite: drop the theme after each test, so a held theme
    cannot leak into another test."""
    yield
    runtime.use({})


def test_the_document_declares_theme_and_validates():
    from hmbi.main import INSTANCE_SETTINGS
    assert hc.settings_errors({"schema": "hm-settings/1", "settings": INSTANCE_SETTINGS}) == []
    entry = [s for s in INSTANCE_SETTINGS if s["key"] == "theme"]
    assert len(entry) == 1 and entry[0]["ref"] == "hm/theme" and entry[0]["type"] == "enum"
    assert entry[0]["choices"] == ["auto", "light", "dark"] and entry[0]["default"] == "auto"


def test_a_held_theme_is_in_force_and_an_unknown_one_is_auto():
    assert runtime.theme() == "auto"
    runtime.use({"theme": "dark"})
    assert runtime.theme() == "dark"
    for bad in ("tron", "neon", 1, None):
        runtime.use({"theme": bad})
        assert runtime.theme() == "auto"


async def test_me_carries_the_theme_to_every_page(client):
    runtime.use({"theme": "dark"})
    assert (await client.get("/api/auth/me")).json()["theme"] == "dark"


async def test_nothing_writes_the_theme_here(client):
    assert (await client.put("/api/admin/theme", json={"theme": "dark"})).status_code in (404, 405)
    assert runtime.theme() == "auto"
