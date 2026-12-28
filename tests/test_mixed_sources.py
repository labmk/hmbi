import json
"""Synthetic mixed-source integration: no connector credentials or household data."""
import asyncio
import hashlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select, update

from hmbi import hmai, ingest, llm, policy, source_ai, sources
from tests.conftest import hold_policy, reset_policy
from tests.hmc import gateway
from hmbi.database import get_session
from hmbi.models import Event, Proposal, SourceConfig, SourceMessage, SourceOperation, SourceType, User
from hmbi.sources.mixed import Attachment, Message, MixedResult, Part, Scope, normalize
from hmbi.timeutil import utcnow
from tests.test_stage_b import cal, vevent

UTC = timezone.utc
TEXT = "Synthetic lesson on 20 November at 10:00 UTC; moved to 11:00 UTC; explicitly cancelled."


def message(order=1, mid="notice", **kwargs):
    return Message(id=mid, revision_token=f"v{order}", revision_order=order,
                   sent_at=datetime(2026, 10, 25, 8, tzinfo=UTC),
                   updated_at=datetime(2026, 10, 25, 8, tzinfo=UTC), timezone="UTC",
                   parts=(Part(id="body", text=TEXT),), **kwargs)


def change(msg=None, action="create", target=None, patch=None, **kwargs):
    msg = msg or message()
    if patch is None:
        patch = {"title": "Synthetic lesson", "dtstart": "2026-11-20T10:00:00+00:00",
                 "timezone": "UTC", "all_day": False} if action == "create" else {}
    return source_ai.Change(action=action, target=target, patch=source_ai.Patch(**patch),
        evidence=[source_ai.Evidence(message_id=msg.id, revision=msg.revision_token, part_id="body",
            start=0, end=len(TEXT), quote=TEXT, supports=["action", "target", *patch])],
        uncertainties=[], explicit_cancel=action == "cancel", **kwargs)


@pytest.fixture
async def mixed(monkeypatch):
    reset_policy()
    monkeypatch.setattr(source_ai.purposes, "held", lambda: None)
    calls = []
    state = SimpleNamespace(messages=(), calendars=(), calendar_complete=True,
                            messages_complete=True, answer=source_ai.Answer(proposals=[]), calls=calls)
    async with get_session() as session:
        owner = (await session.execute(select(User).where(User.email == "test@example.com"))).scalar_one()
        config = SourceConfig(owner_id=owner.id, source_type=SourceType.SOURCE,
                              config_key="synthetic_mixed", display_name="Synthetic", ai_enabled=True)
        session.add(config)
        await session.commit()
        state.owner, state.cid = owner.id, config.id
    async def fetch(sc, start, end):
        return MixedResult(scope=Scope(person_id=sc.owner_id, source_id="synthetic_mixed", config_id=sc.id),
            calendars=state.calendars, messages=state.messages,
            calendar_complete=state.calendar_complete, messages_complete=state.messages_complete)
    state.src = sources.Source(id="synthetic_mixed", name={"en": "Synthetic"}, description={"en": "Test"},
        every=3600, back=800, forward=800, lands="direct", source_type=SourceType.SOURCE,
        config_key="synthetic_mixed", settings=[], fetch=fetch, messages=True)
    monkeypatch.setattr(sources, "_registry", {**sources._builtins(), state.src.id: state.src})
    async def fake(config, payload):
        calls.append((config, payload))
        return state.answer
    monkeypatch.setattr(source_ai, "extract", fake)
    async def sync(*msgs, answer=None):
        state.messages = msgs
        if answer is not None:
            state.answer = source_ai.Answer(proposals=answer)
        async with get_session() as session:
            sc = await session.get(SourceConfig, state.cid)
            return await sources.sync(session, sc)
    async def rows(model):
        async with get_session() as session:
            if model is Event:
                q = select(Event).where(Event.owner_id == state.owner, Event.source_ref == f"synthetic_mixed:{state.cid}")
            elif model is Proposal:
                q = select(Proposal).join(SourceOperation, Proposal.source_operation_id == SourceOperation.id).where(SourceOperation.config_id == state.cid)
            else:
                q = select(model).where(model.config_id == state.cid)
            return (await session.execute(q)).scalars().all()
    state.sync, state.rows = sync, rows
    yield state
    async with get_session() as session:
        await session.execute(delete(SourceConfig).where(SourceConfig.id == state.cid))
        await session.execute(delete(Event).where(Event.source_ref == f"synthetic_mixed:{state.cid}"))
    reset_policy()


async def test_create_reschedule_cancel_revision_retry_and_calendar_visibility(mixed, client):
    m = message()
    assert (await mixed.sync(m, answer=[change(m)]))["ok"]
    event = (await mixed.rows(Event))[0]
    assert event.source_origin == "message" and not event.cancelled
    assert len(await mixed.rows(SourceOperation)) == 1
    await mixed.sync(m)
    assert len(mixed.calls) == 1
    m2 = message(2)
    await mixed.sync(m2, answer=[change(m2, "update", "notice", {"dtstart": "2026-11-20T11:00:00+00:00"})])
    assert (await mixed.rows(Event))[0].dtstart.hour == 11
    m3 = message(3)
    await mixed.sync(m3, answer=[change(m3, "cancel", "notice")])
    assert (await mixed.rows(Event))[0].cancelled
    assert len(await mixed.rows(SourceOperation)) == 3
    await mixed.sync(message(2))
    assert len(mixed.calls) == 3
    # A complete empty structured snapshot never removes a message-origin row.
    await mixed.sync()
    assert len(await mixed.rows(Event)) == 1
    assert b"SUMMARY:Synthetic lesson" not in (await client.get("/api/ical/export")).content
    proposals = await mixed.rows(Proposal)
    assert all(p.status == "accepted" and p.source_operation_id for p in proposals)
    assert (await client.get("/api/source-operations")).status_code == 200


async def test_time_zone_is_not_an_edit_and_a_stale_conflict_clears(mixed):
    # hmbi#126: the same letter rendered in another zone was flagged revision_conflict.
    from zoneinfo import ZoneInfo
    berlin = ZoneInfo("Europe/Berlin")
    m = message()
    await mixed.sync(m)
    shown = m.model_copy(update={"timezone": "Europe/Berlin", "sent_at": m.sent_at.astimezone(berlin),
                                 "updated_at": m.updated_at.astimezone(berlin)})
    await mixed.sync(shown)
    head = (await mixed.rows(SourceMessage))[0]
    assert head.error is None and len(mixed.calls) == 1
    # A real edit at the same order conflicts; the unchanged letter seen again clears it.
    await mixed.sync(m.model_copy(update={"parts": (Part(id="body", text=TEXT + " Edited."),)}))
    assert (await mixed.rows(SourceMessage))[0].error == "revision_conflict"
    await mixed.sync(shown)
    head = (await mixed.rows(SourceMessage))[0]
    assert head.error != "revision_conflict" and len(mixed.calls) == 2
    async with get_session() as session:
        await session.execute(update(SourceMessage).where(SourceMessage.config_id == mixed.cid)
                              .values(status="dismissed", error="revision_conflict"))
    await mixed.sync(m)
    head = (await mixed.rows(SourceMessage))[0]
    assert (head.status, head.error) == ("dismissed", None) and len(mixed.calls) == 2


async def test_interrupted_read_is_retried_after_the_wait(mixed):
    m = message()
    await mixed.sync(m)
    async with get_session() as session:
        await session.execute(update(SourceMessage).where(SourceMessage.config_id == mixed.cid)
                              .values(status="processing", processed_at=utcnow() - timedelta(hours=1)))
    await mixed.sync(m)
    assert len(mixed.calls) == 1
    async with get_session() as session:
        await session.execute(update(SourceMessage).where(SourceMessage.config_id == mixed.cid)
                              .values(processed_at=utcnow() - source_ai.RETRY_AFTER))
    await mixed.sync(m)
    assert len(mixed.calls) == 2 and (await mixed.rows(SourceMessage))[0].status != "processing"


async def test_newer_failed_revision_prevents_late_old_work(mixed, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()
    async def fake(config, payload):
        if payload["revision_order"] == 1:
            started.set()
            await release.wait()
            return source_ai.Answer(proposals=[change()])
        raise llm.LLMUnavailable("synthetic unavailable")
    monkeypatch.setattr(source_ai, "extract", fake)
    async def run(msg):
        async with get_session() as session:
            await source_ai.process_message(session, mixed.src, mixed.cid, msg, True)
    task = asyncio.create_task(run(message()))
    await asyncio.wait_for(started.wait(), 5)
    await run(message(2))
    release.set()
    await task
    assert await mixed.rows(Event) == []
    head = (await mixed.rows(SourceMessage))[0]
    assert head.revision_order == 2 and head.status == "error"


async def test_concurrent_equal_revision_is_one_operation(mixed):
    async def run():
        async with get_session() as session:
            await source_ai.process_message(session, mixed.src, mixed.cid, message(), True)
    mixed.answer = source_ai.Answer(proposals=[change()])
    await asyncio.gather(run(), run())
    assert len(mixed.calls) == 1
    assert len(await mixed.rows(Event)) == len(await mixed.rows(SourceOperation)) == 1


async def test_same_order_different_hash_requires_review(mixed):
    await mixed.sync(message(), answer=[change()])
    modified = message().model_copy(update={"parts": (Part(id="body", text="Different synthetic text"),)})
    await mixed.sync(modified)
    assert len(mixed.calls) == 1
    assert (await mixed.rows(SourceMessage))[0].status == "review"
    assert len(await mixed.rows(SourceOperation)) == 1


async def test_structured_message_same_identity_reviews_and_feed_stays_authoritative(mixed):
    mixed.calendars = (cal(vevent("native", ":20261120T100000Z")),)
    m = message(source_event_refs=("native",))
    await mixed.sync(m, answer=[change(m, "update", "native", {"dtstart": "2026-11-20T11:00:00+00:00"})])
    rows = await mixed.rows(Event)
    assert len(rows) == 1 and rows[0].dtstart.hour == 10 and rows[0].source_origin == "structured"
    p = (await mixed.rows(Proposal))[0]
    assert p.status == "pending" and p.event_id == rows[0].id and p.item["reason"] == "structured_owned"
    await mixed.sync()
    assert (await mixed.rows(Event))[0].dtstart.hour == 10


@pytest.mark.parametrize("mode", ["edited", "other_person", "other_source", "other_config", "private"])
async def test_provenance_scope_cannot_be_crossed(mixed, mode):
    async with get_session() as session:
        owner, st, ref = mixed.owner, SourceType.SOURCE, f"synthetic_mixed:{mixed.cid}"
        if mode == "other_person":
            user = User(username="mixed_other", display_name="Synthetic other")
            session.add(user)
            await session.flush()
            owner = user.id
        if mode == "other_source":
            st = SourceType.CALDAV
        if mode == "other_config":
            ref = "synthetic_mixed:999999"
        if mode == "private":
            st, ref = SourceType.UI, None
        event = Event(owner_id=owner, source_type=st, source_ref=ref, uid="protected-native",
                      source_origin="message", title="Protected", dtstart=utcnow(), timezone="UTC",
                      human_edited=mode in ("edited", "private"))
        session.add(event)
        await session.commit()
        eid, before = event.id, source_ai.snapshot(event)
    m = message(source_event_refs=("protected-native",))
    await mixed.sync(m, answer=[change(m, "cancel", "protected-native")])
    async with get_session() as session:
        event = await session.get(Event, eid)
        assert source_ai.snapshot(event) == before
        await session.delete(event)
        if mode == "other_person":
            await session.delete(await session.get(User, owner))
    assert all(op.applied_at is None for op in await mixed.rows(SourceOperation))


@pytest.mark.parametrize("case", ["unknown", "uncertain", "naive", "dst_gap", "dst_fold", "bad_end", "recurrence", "missing_evidence", "not_explicit"])
async def test_ambiguous_targets_dates_recurrence_and_cancel_evidence_review(mixed, case):
    await mixed.sync(message(), answer=[change()])
    m = message(2)
    kwargs = {}
    target, action = "notice", "update"
    patch = {"dtstart": "2026-11-20T11:00:00+00:00"}
    if case == "unknown": target = "not-supplied"
    if case == "naive": patch["dtstart"] = "2026-11-20T11:00:00"
    if case == "dst_gap": patch.update(dtstart="2026-03-29T02:30:00+01:00", timezone="Europe/Berlin")
    if case == "dst_fold": patch.update(dtstart="2026-10-25T02:30:00+02:00", timezone="Europe/Berlin")
    if case == "bad_end": patch["dtend"] = "2026-11-20T09:00:00+00:00"
    if case == "recurrence": kwargs["recurrence"] = True
    if case == "not_explicit": action, patch = "cancel", {}
    proposal = change(m, action, target, patch, **kwargs)
    if case == "uncertain": proposal.uncertainties = ["date unclear"]
    if case == "missing_evidence": proposal.evidence[0].supports = ["action", "target"]
    if case == "not_explicit": proposal.explicit_cancel = False
    await mixed.sync(m, answer=[proposal])
    row = (await mixed.rows(Event))[0]
    assert row.dtstart.hour == 10 and not row.cancelled
    assert (await mixed.rows(Proposal))[-1].status == "pending"


@pytest.mark.parametrize("case", ["batch", "message", "attachment"])
async def test_incomplete_messages_never_call_model(mixed, case):
    m = message()
    if case == "batch": mixed.messages_complete = False
    if case == "message": m = m.model_copy(update={"complete": False})
    if case == "attachment":
        m = m.model_copy(update={"attachments": (Attachment(id="a", filename="unknown.bin", content_type="application/octet-stream",
                                      size=0, sha256=hashlib.sha256(b"").hexdigest()),)})
    await mixed.sync(m, answer=[change()])
    assert mixed.calls == [] and await mixed.rows(Event) == []
    assert (await mixed.rows(SourceMessage))[0].error == "incomplete_message"


async def test_bad_evidence_invalidates_whole_answer(mixed):
    proposal = change()
    proposal.evidence[0].quote = "Invented quote"
    await mixed.sync(message(), answer=[change(), proposal])
    assert await mixed.rows(Event) == [] and await mixed.rows(SourceOperation) == []
    assert (await mixed.rows(SourceMessage))[0].status == "error"


async def test_empty_model_answer_never_cancels(mixed):
    await mixed.sync(message(), answer=[change()])
    await mixed.sync(message(2), answer=[])
    assert not (await mixed.rows(Event))[0].cancelled


@pytest.mark.parametrize("case", ["none", "hosted"])
async def test_provider_refusal_never_falls_back(mixed, monkeypatch, case):
    if case == "none":
        monkeypatch.setattr(source_ai.purposes, "held", lambda: {"backend": "none", "model": None, "endpoint": None})
    if case == "hosted":
        monkeypatch.setattr(source_ai.purposes, "held", lambda: {"backend": "openai", "model": "synthetic", "endpoint": None})
        monkeypatch.setattr(policy, "get", lambda key: False)
    await mixed.sync(message(), answer=[change()])
    assert mixed.calls == [] and await mixed.rows(Event) == []


async def test_nothing_chosen_reads_locally_even_with_hosted_models_allowed(mixed, monkeypatch):
    """No person has a provider of their own (2.04.0): with no purpose held, a letter is read
    by the local model, whatever the policy allows."""
    hold_policy(hosted_llm_allowed=True)
    await mixed.sync(message(), answer=[change()])
    assert mixed.calls[0][0][0] == llm.LOCAL and len(await mixed.rows(Event)) == 1


async def test_failed_read_of_unchanged_message_retries_after_wait(mixed, monkeypatch):
    async def failed(config, payload):
        mixed.calls.append((config, payload))
        raise llm.LLMUnavailable("synthetic failure")
    good = source_ai.extract
    monkeypatch.setattr(source_ai, "extract", failed)
    await mixed.sync(message(), answer=[change()])
    assert (await mixed.rows(SourceMessage))[0].status == "error"
    monkeypatch.setattr(source_ai, "extract", good)
    await mixed.sync(message())
    assert len(mixed.calls) == 1, "no retry before RETRY_AFTER"
    async with get_session() as session:
        await session.execute(update(SourceMessage).values(
            processed_at=utcnow() - source_ai.RETRY_AFTER - timedelta(minutes=1)))
        await session.commit()
    await mixed.sync(message())
    assert len(mixed.calls) == 2 and (await mixed.rows(SourceMessage))[0].status != "error"
    assert len(await mixed.rows(Event)) == 1


async def test_held_provider_and_model_are_reused(mixed, monkeypatch):
    held = {"backend": "ollama", "model": "synthetic-model", "endpoint": "http://synthetic.invalid:11434"}
    monkeypatch.setattr(source_ai.purposes, "held", lambda: held)
    await mixed.sync(message(), answer=[change()])
    assert mixed.calls[0][0] == (held["backend"], held["model"])


async def test_disabling_stops_new_work_but_keeps_history_and_structured_sync(mixed, client):
    await mixed.sync(message(), answer=[change()])
    response = await client.put("/api/sources/synthetic_mixed/config", json={"ai_enabled": False})
    assert response.status_code == 200 and response.json()["ai_status"] == "off"
    mixed.calendars = (cal(vevent("feed-still-works", ":20261121T100000Z")),)
    await mixed.sync(message(2), answer=[change(message(2), "cancel", "notice")])
    rows = await mixed.rows(Event)
    assert len(rows) == 2 and not any(row.cancelled for row in rows) and len(mixed.calls) == 1
    assert len(await mixed.rows(SourceOperation)) == 1


@pytest.mark.parametrize("case", ["off", "provider", "hosted_policy"])
async def test_inflight_settings_rechecked_inside_apply(mixed, monkeypatch, case):
    async def fake(config, payload):
        if case == "off":
            async with get_session() as session:
                sc = await session.get(SourceConfig, mixed.cid)
                sc.ai_enabled = False
        elif case == "provider":
            monkeypatch.setattr(source_ai.purposes, "held", lambda: {"backend": "none", "model": None, "endpoint": None})
        else:
            monkeypatch.setattr(policy, "get", lambda key: False)
        return source_ai.Answer(proposals=[change()])
    if case == "hosted_policy":
        monkeypatch.setattr(source_ai.purposes, "held", lambda: {"backend": "openai", "model": "synthetic", "endpoint": None})
        monkeypatch.setattr(policy, "get", lambda key: True)
    monkeypatch.setattr(source_ai, "extract", fake)
    await mixed.sync(message())
    assert await mixed.rows(Event) == []
    assert (await mixed.rows(SourceMessage))[0].status == "blocked"


async def test_undo_owner_latest_and_changed_state_guards(mixed, client):
    await mixed.sync(message(), answer=[change()])
    first = (await mixed.rows(SourceOperation))[0]
    m2 = message(2)
    await mixed.sync(m2, answer=[change(m2, "update", "notice", {"dtstart": "2026-11-20T11:00:00+00:00"})])
    last = (await mixed.rows(SourceOperation))[-1]
    assert (await client.post(f"/api/source-operations/{first.id}/undo")).status_code == 409
    assert (await client.post(f"/api/source-operations/{last.id}/undo")).status_code == 200
    event = (await mixed.rows(Event))[0]
    assert event.dtstart.hour == 10 and event.human_edited
    assert (await client.post(f"/api/source-operations/{last.id}/undo")).status_code == 409
    await mixed.sync(message(3), answer=[change(message(3), "cancel", "notice")])
    assert not (await mixed.rows(Event))[0].cancelled


async def test_undo_create_soft_cancels_and_changed_event_conflicts(mixed, client):
    await mixed.sync(message(), answer=[change()])
    op = (await mixed.rows(SourceOperation))[0]
    async with get_session() as session:
        event = await session.get(Event, op.event_id)
        event.title = "Changed manually"
    assert (await client.post(f"/api/source-operations/{op.id}/undo")).status_code == 409
    async with get_session() as session:
        event = await session.get(Event, op.event_id)
        for key in ("title", "updated_at"):
            value = op.after[key]
            setattr(event, key, datetime.fromisoformat(value) if key == "updated_at" else value)
    assert (await client.post(f"/api/source-operations/{op.id}/undo")).status_code == 200
    row = (await mixed.rows(Event))[0]
    assert row.cancelled and row.human_edited


async def test_review_accept_cannot_use_legacy_create_path_or_mutate_structured(mixed, client):
    mixed.calendars = (cal(vevent("native", ":20261120T100000Z")),)
    m = message(source_event_refs=("native",))
    await mixed.sync(m, answer=[change(m, "cancel", "native")])
    p = (await mixed.rows(Proposal))[0]
    assert (await client.post(f"/api/proposals/{p.id}/accept")).status_code == 409
    assert len(await mixed.rows(Event)) == 1 and not (await mixed.rows(Event))[0].cancelled
    assert (await client.post(f"/api/proposals/{p.id}/reject")).status_code == 200


async def test_config_delete_cascades_heads_operations_and_proposals(mixed, client):
    await mixed.sync(message(), answer=[change()])
    assert (await client.delete("/api/sources/synthetic_mixed/config")).status_code == 200
    assert await mixed.rows(SourceMessage) == await mixed.rows(SourceOperation) == await mixed.rows(Proposal) == []


async def test_incomplete_or_bad_calendar_does_not_prune_structured_rows(mixed):
    mixed.calendars = (cal(vevent("keep", ":20261120T100000Z")),)
    await mixed.sync()
    mixed.calendars, mixed.calendar_complete = (), False
    await mixed.sync()
    assert len(await mixed.rows(Event)) == 1
    mixed.calendars, mixed.calendar_complete = (b"bad calendar",), True
    await mixed.sync()
    assert len(await mixed.rows(Event)) == 1


async def test_ical_uid_matching_scoped_to_source_and_ref_including_export_ids(mixed):
    from hmbi.ical import import_calendar
    data = cal(vevent("shared-uid", ":20261120T100000Z"))
    async with get_session() as session:
        for kind, ref in [(SourceType.SOURCE, "source-a:1"), (SourceType.SOURCE, "source-b:2"), (SourceType.CALDAV, "source-a:1")]:
            await import_calendar(session, data, mixed.owner, kind, ref)
        await session.commit()
        rows = (await session.execute(select(Event).where(Event.uid == "shared-uid", Event.owner_id == mixed.owner))).scalars().all()
        assert len(rows) == 3
        own = rows[0]
        own_uid = f"hmbi-event-{own.id}@hmbi.local"
        # Use the actual export format, which is a special direct identity path.
        from hmbi.ical import _OWN_UID
        assert _OWN_UID.match(own_uid)
        await import_calendar(session, cal(vevent(own_uid, ":20261120T120000Z")), mixed.owner, SourceType.SOURCE, "source-c:3")
        assert own.dtstart.hour == 10
        await import_calendar(session, cal(vevent(own_uid, ":20261120T130000Z")), mixed.owner, SourceType.SOURCE, "source-c:3")
        copies = (await session.execute(select(Event).where(Event.source_ref == "source-c:3"))).scalars().all()
        assert len(copies) == 1 and copies[0].dtstart.hour == 13
        for row in rows:
            await session.delete(row)
        await session.execute(delete(Event).where(Event.source_ref == "source-c:3"))


def test_envelope_limits_scope_hashes_and_attachment_bytes_are_not_durable():
    scope = Scope(person_id=1, source_id="synthetic", config_id=1)
    assert normalize([b"calendar"], scope).messages == ()
    with pytest.raises(ValueError):
        normalize(MixedResult(scope=scope), scope.model_copy(update={"person_id": 2}))
    data = b"synthetic attachment"
    attachment = Attachment(id="a", filename="letter.txt", content_type="text/plain", size=len(data),
        sha256=hashlib.sha256(data).hexdigest(), data=data, text=data.decode(), extraction_status="complete")
    payload = message(attachments=(attachment,)).canonical()
    assert "data" not in payload["attachments"][0]
    assert payload["parts"][1]["text"] == data.decode()
    with pytest.raises(ValidationError):
        Message(**(message().model_dump() | {"parts": (Part(id="body", text="x" * 15000), Part(id="extra", text="x"))}))
    with pytest.raises(ValidationError):
        Attachment(id="a", filename="a", content_type="text/plain", size=1,
                   sha256=hashlib.sha256(data).hexdigest(), data=data)
    with pytest.raises(ValidationError):
        MixedResult(scope=scope, messages=tuple(message(mid=str(n)) for n in range(101)))


def test_invalid_model_schema_is_fail_closed():
    with pytest.raises(ValidationError):
        source_ai.Answer.model_validate_json('{"proposals":[{"action":"delete_all"}]}')
    with pytest.raises(ValueError):
        source_ai.validate_evidence(source_ai.Answer(proposals=[change()]), message().canonical() | {"parts": []})


async def test_reply_and_single_event_thread_alias_then_multi_event_thread_review(mixed):
    first = message(mid="first", thread_id="thread")
    await mixed.sync(first, answer=[change(first)])
    reply = message(mid="reply", reply_to_id="first", thread_id="thread")
    await mixed.sync(reply, answer=[change(reply, "update", "thread", {"location": "Synthetic hall"})])
    assert (await mixed.rows(Event))[0].location == "Synthetic hall"
    async with get_session() as session:
        # A second independently created event now belongs to this conversation.
        event = Event(owner_id=mixed.owner, source_type=SourceType.SOURCE,
            source_ref=f"synthetic_mixed:{mixed.cid}", source_origin="message", title="Second",
            dtstart=utcnow(), timezone="UTC")
        session.add(event)
        await session.flush()
        session.add(SourceOperation(config_id=mixed.cid, message_id="first", revision_order=0,
            op_key="second-alias", action="create", event_id=event.id, evidence=[], proposal={}, applied_at=utcnow()))
    later = message(mid="later", thread_id="thread")
    await mixed.sync(later, answer=[change(later, "cancel", "thread")])
    assert all(not e.cancelled for e in await mixed.rows(Event))
    pending = [p for p in await mixed.rows(Proposal) if p.status == "pending"]
    assert [p.item["reason"] for p in pending] == ["ambiguous_target"]


async def test_unknown_reply_context_is_explicit_review(mixed):
    m = message(reply_to_id="not-fetched")
    await mixed.sync(m, answer=[change(m)])
    assert mixed.calls == [] and await mixed.rows(Event) == []
    assert (await mixed.rows(SourceMessage))[0].error == "missing_context"


async def test_undo_other_owner_and_unauthenticated_access(mixed, client, raw_client):
    await mixed.sync(message(), answer=[change()])
    op = (await mixed.rows(SourceOperation))[0]
    assert (await raw_client.get("/api/source-operations")).status_code == 401
    assert (await raw_client.post(f"/api/source-operations/{op.id}/undo")).status_code == 401
    from fastapi import HTTPException
    async with get_session() as session:
        with pytest.raises(HTTPException) as exc:
            await source_ai.undo(session, mixed.owner + 999999, op.id)
        assert exc.value.status_code == 404
        await session.rollback()
    assert not (await mixed.rows(Event))[0].cancelled


async def test_transport_and_invalid_json_are_fail_closed(mixed, monkeypatch):
    # Call the real extractor independently of the integration fixture's fake.
    invalid = gateway('{"proposals":[{"action":"cancel"}]}')
    monkeypatch.setattr(llm, "gateway", lambda: invalid)
    with pytest.raises(llm.LLMUnavailable):
        await REAL_EXTRACT(("ollama", "synthetic"), message().canonical())
    down = gateway(hmai.Unavailable("HMC unreachable: refused"))
    monkeypatch.setattr(llm, "gateway", lambda: down)
    with pytest.raises(llm.LLMUnavailable):
        await REAL_EXTRACT(("ollama", "synthetic"), message().canonical())


async def test_local_model_quote_is_anchored_but_must_be_verbatim(monkeypatch):
    # qwen2.5 7B quotes faithfully but miscounts offsets and garbles the revision (2026-12-06).
    payload = message().canonical()
    good = change().model_dump(mode="json")
    span = good["evidence"][0]
    span.update(revision="garbled", message_id="other", start=5, end=7, quote=TEXT[3:20])
    gate = gateway(lambda i: json.dumps({"proposals": [good]}))
    monkeypatch.setattr(llm, "gateway", lambda: gate)
    got = (await REAL_EXTRACT(("ollama", "synthetic"), payload)).proposals[0].evidence[0]
    assert (got.start, got.end, got.revision, got.message_id) == (3, 20, payload["revision_token"], payload["id"])
    span["quote"] = "not in the letter"
    with pytest.raises(llm.LLMUnavailable):
        await REAL_EXTRACT(("ollama", "synthetic"), payload)


# Keep the real function before fixtures replace it, for the transport/schema test.
REAL_EXTRACT = source_ai.extract


async def test_failed_source_fetch_keeps_message_events_and_operations(mixed):
    await mixed.sync(message(), answer=[change()])
    async def unavailable(*args):
        raise sources.SourceError("synthetic fetch failure")
    mixed.src.fetch = unavailable
    result = await mixed.sync(message(2), answer=[change(message(2), "cancel", "notice")])
    assert not result["ok"]
    assert not (await mixed.rows(Event))[0].cancelled
    assert len(await mixed.rows(SourceOperation)) == len(mixed.calls) == 1


async def test_newer_revision_invalidates_older_pending_review(mixed, client):
    proposal = change()
    proposal.uncertainties = ["synthetic date uncertainty"]
    await mixed.sync(message(), answer=[proposal])
    pending = (await mixed.rows(Proposal))[0]
    await mixed.sync(message(2), answer=[])
    assert (await mixed.rows(Proposal))[0].status == "rejected"
    assert (await client.post(f"/api/proposals/{pending.id}/accept")).status_code == 409
    assert await mixed.rows(Event) == []


async def test_config_reuse_does_not_inherit_removed_message_history(mixed, client):
    await mixed.sync(message(), answer=[change()])
    assert (await client.delete("/api/sources/synthetic_mixed/config")).status_code == 200
    response = await client.put("/api/sources/synthetic_mixed/config", json={"ai_enabled": True})
    assert response.status_code == 200 and response.json()["ai_enabled"]
    async with get_session() as session:
        config = await sources.config_of(session, mixed.src, mixed.owner)
        mixed.cid = config.id
    await mixed.sync(message(), answer=[change()])
    assert len(await mixed.rows(Event)) == len(await mixed.rows(SourceMessage)) == len(await mixed.rows(SourceOperation)) == 1
    assert len(mixed.calls) == 2
