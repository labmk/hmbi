"""The model is asked through HMC's gateway (contract 2.19, 2.20), never a provider: what the
app sends, what a refusal, a purpose that is off and an unusable answer become, and when the
ladder climbs. The stand-in is the real client's `climb` over a `run` that does not use a network
(tests/hmc.py)."""
import json

import pytest

from hmbi import hmai, llm
from tests.hmc import gateway
from unittest.mock import patch

ITEM = {"type": "task", "title": "Call the dentist"}


async def test_a_call_sends_purpose_job_and_input_to_the_gateway():
    gate = gateway(json.dumps({"items": [ITEM]}), model="openai/gpt-5-mini")
    with patch("hmbi.llm.gateway", return_value=gate):
        items = await llm.extract("openai", "Dentist on Friday at 9", tz="Europe/Berlin")
        again = await llm.extract("openai", "Dentist on Friday at 9", tz="Europe/Berlin")
    call = gate.calls[0]
    assert call["purpose"] == "text.extract" and call["rung"] == "basic"
    assert call["input"]["format"] == "json" and call["input"]["prompt"].endswith("Dentist on Friday at 9")
    assert "Europe/Berlin" in call["input"]["system"] and "images" not in call["input"]
    # the job names the work item: the same document read again is the same job, within 128 characters
    assert call["job"] == gate.calls[1]["job"] and 0 < len(call["job"]) <= 128
    assert (items[0]["provider"], items[0]["extracted_by"]) == ("openai", "gpt-5-mini") and again == items


async def test_a_purpose_that_is_off_reads_as_off_and_a_failure_as_unreachable():
    cases = [(hmai.NoModel("the purpose is off"), "off"), (hmai.Refused("bad key"), "unconfigured"),
             (hmai.Unavailable("HMC unreachable: refused"), "unreachable"),
             (hmai.LadderEnd("no rung left"), "unreachable"), (hmai.Unusable("cut at the limit"), "unreachable")]
    for error, state in cases:
        with patch("hmbi.llm.gateway", return_value=gateway(error)):
            with pytest.raises(llm.LLMUnavailable) as e:
                await llm.extract("ollama", "Dentist on Friday at 9")
        assert e.value.state == state, error


async def test_an_answer_the_app_cannot_use_climbs_one_rung_before_a_person_reads_it():
    answers = iter(['{"items": [{"type": "event", "title": "no start"}]}', json.dumps({"items": [ITEM]})])
    gate = gateway(lambda i: next(answers), nxt="advanced")
    with patch("hmbi.llm.gateway", return_value=gate):
        items = await llm.extract("ollama", "Dentist on Friday at 9")
    assert [c["rung"] for c in gate.calls] == ["basic", "next"] and items[0]["title"] == "Call the dentist"


async def test_an_answer_no_rung_makes_usable_is_unavailable_not_empty():
    gate = gateway('{"items": [{"type": "event", "title": "no start"}]}')
    with patch("hmbi.llm.gateway", return_value=gate):
        with pytest.raises(llm.LLMUnavailable):
            await llm.extract("ollama", "Dentist on Friday at 9")
    assert len(gate.calls) == 1


async def test_without_the_gateway_address_the_call_says_so(monkeypatch):
    monkeypatch.delenv("HMBI_HMC_URL", raising=False)
    with pytest.raises(llm.LLMUnavailable) as e:
        await llm.extract("ollama", "Dentist on Friday at 9")
    assert e.value.state == "unconfigured"
