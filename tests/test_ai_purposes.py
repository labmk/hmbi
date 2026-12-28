"""AI purposes, contract 1.6 (hmbi/purposes.py, vendor/hmkit/contract/spec.md §10,
HMC#53 S8b Part E step 3): HMbi declares `text.extract`; HMC's Models holds the backend and
model, the app pulls it with its other settings (hmbi/runtime.py), and every ingest obeys it."""
import sys
from pathlib import Path

import pytest

import hmbi.ingest as ingest
import hmbi.runtime as runtime
from hmbi import purposes

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vendor" / "hmkit" / "tools"))
import hmcontract as hc  # noqa: E402

FULL = {"backend": "ollama", "model": "qwen3:30b-a3b-instruct-2507-q4_K_M",
        "endpoint": "http://10.0.0.5:11434"}


@pytest.fixture(autouse=True)
def _no_purpose_left_behind():
    """HMC's copy is shared by the whole suite: drop the purpose after each test, so a held value
    cannot steer another test's ingest."""
    yield
    runtime.use({})


@pytest.fixture
def seen(monkeypatch):
    """What the extraction was asked with, instead of asking a model."""
    calls = []

    async def fake(provider, text, tz=None, now=None, image=None):
        calls.append({"provider": provider})
        return []
    monkeypatch.setattr(ingest, "extract", fake)
    return calls


def push(value):
    """HMC holds `value` for the purpose."""
    runtime.use({"ai_extract": value})


async def upload(client, provider=None):
    data = {"provider": provider} if provider else {}
    return await client.post("/api/upload/document", data=data,
                             files={"file": ("letter.txt", b"Parents' evening on 3 March at 18:00", "text/plain")})


async def test_document_declares_text_extract_and_its_one_setting(raw_client):
    from hmbi.main import INSTANCE_SETTINGS
    doc = (await raw_client.get("/.well-known/hm-app.json")).json()
    assert doc["ai"] == {"purposes": ["text.extract"], "gateway": True}
    assert hc.validate(doc) == []
    assert hc.settings_errors({"schema": "hm-settings/1", "settings": doc["settings"]}) == []
    purpose = [s for s in INSTANCE_SETTINGS if s["type"] == "purpose"]
    assert [(s["key"], s["ref"]) for s in purpose] == [("ai_extract", "ai/text.extract")]
    assert purpose[0]["choices"] == ["ollama", "openai", "anthropic", "gemini"]
    # nobody holds it yet: the app's own default, which is what it does
    assert purposes.held() is None


async def test_a_held_value_is_obeyed(client, seen):
    push(FULL)
    assert purposes.held() == FULL
    r = await upload(client)
    assert r.status_code == 200
    assert seen == [{"provider": "ollama"}]
    # the form offers the held backend only, and says who chose it
    p = (await client.get("/api/ingest/providers")).json()
    assert [o["name"] for o in p["options"]] == ["ollama"] and p["default"] == "ollama"
    assert p["held"] == {"backend": "ollama", "model": FULL["model"]} and p["off"] is False
    # a request for another provider is refused, not silently swapped
    assert (await upload(client, "openai")).status_code == 403


def test_a_value_that_is_not_a_purpose_is_not_held():
    for value in ({"backend": "x-unknown", "model": "m"}, "ollama", {"backend": "ollama", "temperature": 1},
                  {"backend": "ollama", "endpoint": "file:///etc"}):
        push(value)
        assert purposes.held() is None, value


def test_a_short_value_is_completed_and_a_cloud_endpoint_dropped():
    push({"backend": "openai", "endpoint": "https://elsewhere.example"})
    assert purposes.held() == {"backend": "openai", "model": "gpt-5-mini", "endpoint": None}


async def test_none_turns_reading_off_and_the_app_stays_healthy(client, raw_client, seen):
    push({"backend": "none"})
    assert purposes.held() == {"backend": "none", "model": None, "endpoint": None}
    assert (await raw_client.get("/api/healthz")).status_code == 200
    r = await upload(client)
    assert r.status_code == 200 and r.json()["model"] == "off" and r.json()["count"] == 0
    assert seen == []
    p = (await client.get("/api/ingest/providers")).json()
    assert p["options"] == [] and p["off"] is True


async def test_hosted_off_in_administration_still_wins_over_a_held_cloud_model(client, seen, monkeypatch):
    from hmbi import policy
    real = policy.get
    monkeypatch.setattr(policy, "get", lambda k: False if k == "hosted_llm_allowed" else real(k))
    push({"backend": "openai", "model": "gpt-5-mini"})
    r = await upload(client)
    assert r.json()["model"] == "unconfigured" and seen == []
    assert (await client.get("/api/ingest/providers")).json()["options"] == []


async def test_no_held_value_reads_locally_and_nobody_chooses_a_model(client, seen):
    await upload(client)
    assert seen[-1]["provider"] == "ollama"
    # the per-person provider and model routes went in 2.04.0: the household's purpose is the one answer
    for method in ("get", "put"):
        assert (await getattr(client, method)("/api/llm/settings")).status_code in (404, 405)
