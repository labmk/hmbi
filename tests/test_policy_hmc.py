"""The household policy and the settings that left the app (2.04.0, HMC managed-only-plan phase 4b).

Hosted models allowed, source drop-ins allowed and the watched-folder owner are declared settings
HMC holds (hmbi/policy.py); the per-person model
choice, the display-key table and the in-app backup panel are gone."""
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from hmbi import migrations, policy, runtime
from hmbi.database import get_session
from hmbi.models import UserSetting
from tests.conftest import hold_policy, make_user, reset_policy

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vendor" / "hmkit" / "tools"))
import hmcontract as hc  # noqa: E402


@pytest.fixture(autouse=True)
def _policy_reset():
    reset_policy()
    yield
    runtime.use({})


async def test_the_document_declares_the_policy_and_validates(raw_client):
    doc = (await raw_client.get("/.well-known/hm-app.json")).json()
    assert hc.settings_errors({"schema": "hm-settings/1", "settings": doc["settings"]}) == []
    by_key = {s["key"]: s for s in doc["settings"]}
    for key in ("hosted_llm_allowed", "source_dropins_allowed"):
        assert by_key[key]["type"] == "bool" and by_key[key]["default"] is False
    # no empty enum: "none" is always a choice, so a document read before HMC lists anyone is valid
    assert by_key["folder_owner"]["type"] == "enum" and by_key["folder_owner"]["choices"] == ["none"]
    assert by_key["folder_owner"]["default"] == "none"


async def test_the_folder_owner_choices_are_hmcs_people(raw_client):
    people = [{"handle": "anna", "display": "Anna L.", "level": "admin"},
              {"handle": "bo", "display": "", "level": "user"},
              {"handle": "gone", "display": "Gone", "level": "none"}]
    runtime.use({}, people=people)
    doc = (await raw_client.get("/.well-known/hm-app.json")).json()
    owner = next(s for s in doc["settings"] if s["key"] == "folder_owner")
    assert owner["choices"] == ["none", "anna", "bo"]      # a person with no level is not offered
    assert owner["choices_labels"] == {"none": "Nobody", "anna": "Anna L.", "bo": "bo"}
    assert hc.settings_errors({"schema": "hm-settings/1", "settings": doc["settings"]}) == []


def test_before_hmc_answers_everything_is_off():
    runtime.use({})
    assert policy.snapshot() == {"hosted_llm_allowed": False, "source_dropins_allowed": False,
                                 "folder_owner": None}
    hold_policy(hosted_llm_allowed=True, source_dropins_allowed=True, folder_owner="anna")
    assert policy.snapshot() == {"hosted_llm_allowed": True, "source_dropins_allowed": True,
                                 "folder_owner": "anna"}


async def test_the_routes_that_wrote_settings_here_are_gone(client):
    for method, path in (("post", "/api/telegram/set-token"), ("put", "/api/llm/settings"),
                         ("get", "/api/llm/settings"), ("put", "/api/admin/policy"),
                         ("get", "/api/settings/display-tokens")):
        res = await getattr(client, method)(path, **({} if method == "get" else {"json": {}}))
        assert res.status_code in (404, 405), (method, path, res.status_code)
    # the people list and the token check are the app's menu since 2.05.0 (tests/test_menu.py)


# ---- the schema ---------------------------------------------------------------

def test_the_migration_drops_display_tokens_and_the_per_person_model_rows():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE display_tokens (id INTEGER)")
    conn.execute("CREATE TABLE user_settings (id INTEGER PRIMARY KEY, key TEXT)")
    for key in ("llm_provider", "llm_model_openai", "llm_modelX", "language", "instance_policy"):
        conn.execute("INSERT INTO user_settings (key) VALUES (?)", (key,))
    migrations._m12_settings_to_hmc(conn)
    assert conn.execute("SELECT count(*) FROM sqlite_master WHERE name='display_tokens'").fetchone()[0] == 0
    # only the two per-person keys go; the policy row waits for its hand-over
    assert [r[0] for r in conn.execute("SELECT key FROM user_settings ORDER BY id")] == [
        "llm_modelX", "language", "instance_policy"]


async def test_turning_dropins_off_in_hmc_stops_the_fetches_already_running(monkeypatch):
    from hmbi import sources
    from hmbi.main import _changed
    stopped = []
    monkeypatch.setattr(sources, "stop_dropin_fetches", lambda: stopped.append(1))
    await _changed({"source_dropins_allowed": True}, {"source_dropins_allowed": False})
    assert stopped == [1]
    await _changed({}, {"source_dropins_allowed": False})        # a start is not a change
    await _changed({"source_dropins_allowed": True}, {"source_dropins_allowed": True})
    assert stopped == [1]
