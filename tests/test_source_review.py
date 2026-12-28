"""Synthetic list-only letter to explicit, pending-only proposals and calendar entries.

No vendor/model network. Only the model answer is stubbed; the HMC resolver,
revision/evidence/provenance checks, real routes and SQLite acceptance run normally.
"""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete, select

from hmbi import llm, policy, purposes, source_ai, source_review, sources
from hmbi.database import get_session
from hmbi.models import Event, Proposal, SourceConfig, SourceMessage, SourceOperation, User
from hmbi.sources.schulmanager import ModuleUnavailable, letter_message
from tests.conftest import reset_policy

FIXTURE = json.loads((Path(__file__).parent / "fixtures/source_review.json").read_text())
HELD = {"backend": "ollama", "model": "synthetic-review-reader", "endpoint": "http://reader.invalid"}


def answer(payload):
    text = next(p["text"] for p in payload["parts"] if p["id"] == source_review.PERSON_PART)
    return source_ai.Answer(proposals=[source_ai.Change(
        action="create", target=None, patch=source_ai.Patch(**item), uncertainties=[],
        evidence=[source_ai.Evidence(message_id=payload["id"], revision=payload["revision_token"],
            part_id=source_review.PERSON_PART, start=0, end=len(text), quote=text,
            supports=["action", *item])]) for item in FIXTURE["items"]])


@pytest.fixture
async def letter(monkeypatch):
    reset_policy()
    monkeypatch.setattr(purposes, "held", lambda: HELD)
    msg = letter_message(FIXTURE["letter"], ZoneInfo("Europe/Berlin"), list_only=True)
    async with get_session() as session:
        owner = (await session.execute(select(User).where(User.email == "test@example.com"))).scalar_one()
        sc = SourceConfig(owner_id=owner.id, source_type=sources.get("schulmanager").source_type,
                          config_key="schulmanager", display_name="Schulmanager Online", ai_enabled=True)
        session.add(sc)
        await session.flush()
        session.add(SourceMessage(config_id=sc.id, message_id=msg.id, revision_order=msg.revision_order,
            revision_token=msg.revision_token, input_hash=source_ai.revision_digest(msg.canonical()),
            payload=msg.canonical(), status="review", error="detail_refused"))
        await session.commit()
        state = SimpleNamespace(cid=sc.id, owner=owner.id, msg=msg, calls=[],
                                path=f"/api/source-messages/{sc.id}/{msg.id}",
                                body={"revision": msg.revision_token})
    async def fake(config, payload):
        state.calls.append((config, payload))
        return answer(payload)
    monkeypatch.setattr(source_ai, "extract", fake)
    yield state
    async with get_session() as session:
        await session.execute(delete(SourceConfig).where(SourceConfig.id == state.cid))
        await session.execute(delete(Event).where(Event.source_ref == f"schulmanager:{state.cid}"))
    reset_policy()


async def paste(client, letter, text=None):
    return await client.put(letter.path + "/text", json={**letter.body, "text": text if text is not None else FIXTURE["text"]})


async def proposals(client, letter):
    return sorted([p for p in (await client.get("/api/proposals")).json()
                   if p["source_ref"] == f"schulmanager:{letter.cid}"], key=lambda p: p["id"])


async def own_events(letter):
    async with get_session() as session:
        return (await session.execute(select(Event).where(Event.source_ref == f"schulmanager:{letter.cid}"))).scalars().all()


async def test_list_paste_two_dates_generate_accept_dismiss_and_counts(client, letter):
    before = (await client.get("/api/proposals/count")).json()
    cards = (await client.get("/api/source-messages")).json()
    card = next(x for x in cards if x["config_id"] == letter.cid)
    assert card["title"] == FIXTURE["letter"]["title"] and card["source"] == "Schulmanager Online"
    assert card["body_unavailable"] and card["reason"] == "detail_refused" and not card["can_generate"]
    assert card["ai_provider"]["model"] == HELD["model"]
    assert (await client.post(letter.path + "/generate", json=letter.body)).status_code == 422
    assert not letter.calls
    assert (await paste(client, letter)).status_code == 200
    assert not letter.calls and not await own_events(letter)
    result = await client.post(letter.path + "/generate", json=letter.body)
    assert result.status_code == 200, result.text
    assert result.json()["count"] == 2
    assert letter.calls[0][0] == (HELD["backend"], HELD["model"])
    assert not await own_events(letter)
    pending = await proposals(client, letter)
    assert len(pending) == 2 and all(p["status"] == "pending" for p in pending)
    assert all(p["evidence"][0]["part_id"] == source_review.PERSON_PART for p in pending)
    counts = (await client.get("/api/proposals/count")).json()
    assert counts["total"] == before["total"] + 2
    source = next(s for s in (await client.get("/api/sources")).json()["sources"] if s["source"]["id"] == "schulmanager")
    assert source["review_count"] == 3
    assert (await client.post(f'/api/proposals/{pending[0]["id"]}/accept')).status_code == 200
    assert (await client.post(f'/api/proposals/{pending[0]["id"]}/accept')).status_code == 409
    events = await own_events(letter)
    assert len(events) == 1 and events[0].human_edited
    assert events[0].dtstart.hour == 13  # 14:00 Europe/Berlin, winter offset
    assert (await client.post(letter.path + "/dismiss", json=letter.body)).status_code == 200
    assert not any(x["config_id"] == letter.cid for x in (await client.get("/api/source-messages")).json())
    assert await proposals(client, letter) == []
    counts = (await client.get("/api/proposals/count")).json()
    assert counts["total"] == before["total"] - 1
    assert len(await own_events(letter)) == 1
    history = (await client.get("/api/source-operations")).json()
    assert any(op["event_id"] == events[0].id and op["evidence"][0]["source_text"] == FIXTURE["text"] for op in history)


async def test_repeated_generation_and_both_accepts_create_distinct_events(client, letter):
    await paste(client, letter)
    await client.post(letter.path + "/generate", json=letter.body)
    await paste(client, letter)  # saving the same evidence must not reset deduplication
    repeated = await client.post(letter.path + "/generate", json=letter.body)
    assert repeated.status_code == 200 and repeated.json()["duplicate"]
    assert len(letter.calls) == 1
    for p in await proposals(client, letter):
        result = await client.post(f'/api/proposals/{p["id"]}/accept')
        assert result.status_code == 200, result.text
    events = await own_events(letter)
    assert len(events) == 2 and len({e.dtstart for e in events}) == 2


async def test_concurrent_accept_creates_one_event(client, letter):
    await paste(client, letter)
    await client.post(letter.path + "/generate", json=letter.body)
    pending = await proposals(client, letter)
    url = f'/api/proposals/{pending[0]["id"]}/accept'
    responses = await asyncio.gather(client.post(url), client.post(url))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert len(await own_events(letter)) == 1


@pytest.mark.parametrize("protected", ["structured", "personal"])
async def test_manual_generation_cannot_override_protected_event(client, letter, monkeypatch, protected):
    await paste(client, letter)
    async with get_session() as session:
        head = await session.get(SourceMessage, (letter.cid, letter.msg.id))
        head.payload = {**head.payload, "source_event_refs": ["protected"]}
        event = Event(owner_id=letter.owner, title="Protected synthetic lesson",
            source_type=sources.get("schulmanager").source_type, source_ref=f"schulmanager:{letter.cid}",
            source_origin="structured" if protected == "structured" else "message",
            source_event_key="protected", human_edited=protected == "personal",
            dtstart=letter.msg.sent_at, timezone="Europe/Berlin", all_day=False)
        session.add(event)
        await session.commit()
    async def update(config, payload):
        result = answer(payload)
        result.proposals = result.proposals[:1]
        result.proposals[0].action = "update"
        result.proposals[0].target = "protected"
        result.proposals[0].evidence[0].supports.append("target")
        return result
    monkeypatch.setattr(source_ai, "extract", update)
    assert (await client.post(letter.path + "/generate", json=letter.body)).status_code == 200
    pending = await proposals(client, letter)
    assert pending[0]["item"]["reason"] == ("structured_owned" if protected == "structured" else "human_edited")
    assert (await client.post(f'/api/proposals/{pending[0]["id"]}/accept')).status_code == 409
    assert (await own_events(letter))[0].title == "Protected synthetic lesson"


async def test_dismissed_revision_stays_hidden_equal_sync_newer_revision_reappears(client, letter):
    await client.post(letter.path + "/dismiss", json=letter.body)
    async with get_session() as session:
        await source_ai.process_message(session, sources.get("schulmanager"), letter.cid, letter.msg, True)
    assert not any(x["config_id"] == letter.cid for x in (await client.get("/api/source-messages")).json())
    later = letter.msg.model_copy(update={"revision_order": letter.msg.revision_order + 2, "revision_token": "later"})
    async with get_session() as session:
        await source_ai.process_message(session, sources.get("schulmanager"), letter.cid, later, True)
    assert any(x["config_id"] == letter.cid for x in (await client.get("/api/source-messages")).json())
    assert (await paste(client, letter)).status_code == 409


async def test_personal_evidence_preserves_vendor_hash_and_invalidates_pending(client, letter):
    await paste(client, letter)
    await client.post(letter.path + "/generate", json=letter.body)
    pending = await proposals(client, letter)
    await paste(client, letter, FIXTURE["text"] + " Additional personal context.")
    assert await proposals(client, letter) == []
    assert (await client.post(f'/api/proposals/{pending[0]["id"]}/accept')).status_code == 409
    async with get_session() as session:
        head = await session.get(SourceMessage, (letter.cid, letter.msg.id))
        assert head.input_hash == source_ai.revision_digest(letter.msg.canonical())
        assert head.payload["complete"] is False and head.revision_token == letter.msg.revision_token
    await client.post(letter.path + "/generate", json=letter.body)
    assert len(letter.calls) == 2 and len(await proposals(client, letter)) == 2


@pytest.mark.parametrize("backend", ["none", "openai"])
async def test_hmc_off_and_hosted_policy_block_manual_generation(client, letter, monkeypatch, backend):
    await paste(client, letter)
    monkeypatch.setattr(purposes, "held", lambda: {**HELD, "backend": backend})
    monkeypatch.setattr(policy, "get", lambda key: False)
    response = await client.post(letter.path + "/generate", json=letter.body)
    assert response.status_code == 409 and response.json()["detail"] == "review.model_unavailable"
    assert not letter.calls and not await own_events(letter)


async def test_retry_refusal_retains_text_recovery_stays_pending(client, letter, monkeypatch):
    await paste(client, letter)
    async def refused(*args):
        raise ModuleUnavailable()
    monkeypatch.setattr(source_review, "read_detail", refused)
    result = await client.post(letter.path + "/retry", json=letter.body)
    assert result.status_code == 409 and result.json()["detail"] == "review.detail_refused"
    assert not letter.calls
    recovered = letter_message({**FIXTURE["letter"], "text": FIXTURE["text"]}, ZoneInfo("Europe/Berlin"))
    async def available(*args):
        return recovered
    monkeypatch.setattr(source_review, "read_detail", available)
    result = await client.post(letter.path + "/retry", json=letter.body)
    assert result.status_code == 200, result.text
    assert not result.json()["body_unavailable"] and result.json()["can_generate"]
    assert not letter.calls and not await own_events(letter)
    assert (await client.get("/api/source-messages")).json()


async def test_cross_owner_and_unauthenticated_actions_are_rejected(client, raw_client, letter):
    async with get_session() as session:
        other = User(username="review-other", display_name="Synthetic other")
        session.add(other)
        await session.flush()
        sc = SourceConfig(owner_id=other.id, source_type=sources.get("schulmanager").source_type,
                          config_key="schulmanager", display_name="Private synthetic")
        session.add(sc)
        await session.flush()
        session.add(SourceMessage(config_id=sc.id, message_id=letter.msg.id,
            revision_order=1, revision_token="private", input_hash="private", payload={}, status="review"))
        await session.commit()
        other_id, other_cid = other.id, sc.id
    try:
        assert not any(x["config_id"] == other_cid for x in (await client.get("/api/source-messages")).json())
        for action in ("retry", "generate", "dismiss"):
            assert (await raw_client.post(letter.path + "/" + action, json=letter.body)).status_code == 401
            path = f"/api/source-messages/{other_cid}/{letter.msg.id}/{action}"
            assert (await client.post(path, json={"revision": "private"})).status_code == 404
        assert (await client.put(f"/api/source-messages/{other_cid}/{letter.msg.id}/text", json={"revision": "private", "text": "private"})).status_code == 404
    finally:
        async with get_session() as session:
            await session.execute(delete(SourceConfig).where(SourceConfig.id == other_cid))
            await session.execute(delete(User).where(User.id == other_id))


@pytest.mark.parametrize("mutation", ["text", "dismiss", "revision", "provider", "remove"])
async def test_inflight_extraction_cannot_queue_after_change(client, letter, monkeypatch, mutation):
    await paste(client, letter)
    started, release = asyncio.Event(), asyncio.Event()
    async def slow(config, payload):
        started.set()
        await release.wait()
        return answer(payload)
    monkeypatch.setattr(source_ai, "extract", slow)
    task = asyncio.create_task(client.post(letter.path + "/generate", json=letter.body))
    await asyncio.wait_for(started.wait(), 5)
    try:
        if mutation == "text":
            await paste(client, letter, "New person-supplied evidence.")
        elif mutation == "dismiss":
            await client.post(letter.path + "/dismiss", json=letter.body)
        elif mutation == "provider":
            monkeypatch.setattr(purposes, "held", lambda: {**HELD, "model": "different"})
        else:
            async with get_session() as session:
                if mutation == "revision":
                    head = await session.get(SourceMessage, (letter.cid, letter.msg.id))
                    head.revision_token = "newer"
                else:
                    await session.execute(delete(SourceConfig).where(SourceConfig.id == letter.cid))
        release.set()
        result = await asyncio.wait_for(task, 5)
        assert result.status_code in (404, 409), result.text
        async with get_session() as session:
            pending = await session.scalar(select(Proposal.id).where(
                Proposal.source_ref == f"schulmanager:{letter.cid}", Proposal.status == "pending"))
        assert pending is None and not await own_events(letter)
    finally:
        release.set()
        if not task.done():
            await task


async def test_concurrent_generation_claims_one_model_call(client, letter, monkeypatch):
    await paste(client, letter)
    started, release = asyncio.Event(), asyncio.Event()
    async def slow(config, payload):
        letter.calls.append(payload)
        started.set()
        await release.wait()
        return answer(payload)
    monkeypatch.setattr(source_ai, "extract", slow)
    task = asyncio.create_task(client.post(letter.path + "/generate", json=letter.body))
    await asyncio.wait_for(started.wait(), 5)
    duplicate = await client.post(letter.path + "/generate", json=letter.body)
    release.set()
    assert duplicate.status_code == 409
    assert (await asyncio.wait_for(task, 5)).status_code == 200
    assert len(letter.calls) == 1 and len(await proposals(client, letter)) == 2


async def test_invalid_evidence_and_model_failure_can_retry_without_events(client, letter, monkeypatch):
    await paste(client, letter)
    async def invalid(config, payload):
        value = answer(payload)
        value.proposals[0].evidence[0].quote = "not in the saved text"
        return value
    monkeypatch.setattr(source_ai, "extract", invalid)
    result = await client.post(letter.path + "/generate", json=letter.body)
    assert result.status_code == 502 and not await proposals(client, letter)
    async def failed(*args):
        raise llm.LLMUnavailable("synthetic failure")
    monkeypatch.setattr(source_ai, "extract", failed)
    assert (await client.post(letter.path + "/generate", json=letter.body)).status_code == 502
    async def good(config, payload):
        return answer(payload)
    monkeypatch.setattr(source_ai, "extract", good)
    assert (await client.post(letter.path + "/generate", json=letter.body)).status_code == 200
    assert len(await proposals(client, letter)) == 2 and not await own_events(letter)
