"""The household's time zone (hm/timezone): held by HMC it replaces the environment's
zone everywhere `settings.tz` is read; absent, the environment's stays."""
import sys
from pathlib import Path

import pytest

import hmbi.runtime as runtime
from hmbi.config import settings

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vendor" / "hmkit" / "tools"))
import hmcontract as hc  # noqa: E402


@pytest.fixture(autouse=True)
def _no_zone_left_behind():
    """HMC's copy is shared by the whole suite: drop the zone after each test, so a held zone
    cannot shift another test's dates."""
    yield
    runtime.use({})


def test_the_document_declares_the_zone_and_validates():
    from hmbi.main import INSTANCE_SETTINGS
    assert hc.settings_errors({"schema": "hm-settings/1", "settings": INSTANCE_SETTINGS}) == []
    entry = [s for s in INSTANCE_SETTINGS if s["key"] == "timezone"]
    assert len(entry) == 1 and entry[0]["ref"] == "hm/timezone" and entry[0]["type"] == "string"


def test_a_held_zone_is_the_zone_in_force():
    before = settings.tz
    runtime.use({"timezone": "Asia/Yerevan"})
    assert settings.tz == "Asia/Yerevan" and runtime.timezone() == "Asia/Yerevan"
    runtime.use({})
    assert settings.tz == before


def test_a_zone_that_is_not_one_leaves_the_environments():
    before = settings.tz
    for bad in ("Mars/Olympus", 1, None):
        runtime.use({"timezone": bad})
        assert settings.tz == before
