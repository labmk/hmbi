"""Explicit review of blocked source messages, using the existing audit tables.

Vendor revision/hash remain untouched by personal evidence. Review metadata and a
labelled evidence part live in payload JSON; a newer vendor revision replaces them.
Network/model work never holds the SQLite writer. Every result is checked against
the source revision, evidence, configuration and person again before it is queued.
"""
import asyncio
import copy
import hashlib
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
from fastapi import HTTPException
from sqlalchemy import func, select

from hmbi import ingest, llm, source_ai, sources
from hmbi.models import Proposal, SourceConfig, SourceMessage, SourceOperation, User
from hmbi.sources.mixed import MAX_TEXT, Part
from hmbi.timeutil import utcnow

PERSON_PART = "person-supplied"


def model_payload(head):
    payload = copy.deepcopy(head.payload)
    payload.pop("_review", None)
    return payload


def metadata(head):
    return dict(head.payload.get("_review", {}))


def set_metadata(head, **values):
    head.payload = {**head.payload, "_review": {**metadata(head), **values}}


async def own(session, owner, config_id, message_id, revision=None):
    sc = await session.get(SourceConfig, config_id)
    head = await session.get(SourceMessage, (config_id, message_id)) if sc and sc.owner_id == owner else None
    if head is None:
        raise HTTPException(404, "Source message not found")
    if revision is not None and (head.revision_token != revision or head.status != "review"):
        raise HTTPException(409, "review.message_changed")
    return sc, head


def view(sc, head):
    payload = head.payload
    parts = payload.get("parts", [])
    title = next((p["text"] for p in parts if p["id"] == "title"), head.message_id)
    personal = next((p["text"] for p in parts if p["id"] == PERSON_PART), "")
    body = next((p["text"] for p in parts if p["id"] == "body"), "")
    return {"config_id": sc.id, "message_id": head.message_id,
            "revision": head.revision_token, "source": sc.display_name,
            "source_id": sc.config_key, "title": title,
            "date": payload.get("sent_at"), "timezone": payload.get("timezone"),
            "reason": head.error, "body": body, "person_text": personal,
            "body_unavailable": any(p["id"] == "list-only" for p in parts),
            "can_retry": sc.config_key == "schulmanager" and head.message_id.startswith("letter:"),
            "can_generate": bool(personal.strip()) or ready(payload)}


def ready(payload):
    return (payload.get("complete", False)
            and all(a.get("extraction_status") == "complete" for a in payload.get("attachments", []))
            and any(p["id"] not in ("title", "list-only", "attachment-metadata") and p["text"].strip()
                    for p in payload.get("parts", [])))


async def list_messages(session, owner):
    rows = (await session.execute(select(SourceConfig, SourceMessage).join(
        SourceMessage, SourceMessage.config_id == SourceConfig.id).where(
        SourceConfig.owner_id == owner, SourceMessage.status == "review").order_by(
        SourceMessage.processed_at.desc(), SourceMessage.message_id).limit(200))).all()
    return [view(sc, head) for sc, head in rows]


async def count_messages(session, owner, config_id=None):
    query = select(func.count()).select_from(SourceMessage).join(
        SourceConfig, SourceConfig.id == SourceMessage.config_id).where(
        SourceConfig.owner_id == owner, SourceMessage.status == "review")
    if config_id is not None:
        query = query.where(SourceConfig.id == config_id)
    return (await session.scalar(query)) or 0


async def save_text(session, owner, config_id, message_id, revision, text):
    await source_ai.locked(session)
    sc, head = await own(session, owner, config_id, message_id, revision)
    if next((p["text"] for p in head.payload["parts"] if p["id"] == PERSON_PART), "") == text:
        return view(sc, head)
    parts = [p for p in head.payload["parts"] if p["id"] != PERSON_PART]
    if sum(len(p["text"]) for p in parts) + len(text) > MAX_TEXT:
        raise HTTPException(422, "review.text_too_long")
    if text.strip():
        parts.append({**Part(id=PERSON_PART, text=text).model_dump(),
                      "sha256": hashlib.sha256(text.encode()).hexdigest()})
    await source_ai.invalidate(session, config_id, message_id)
    head.payload = {**head.payload, "parts": parts, "_review": {}}
    await session.commit()
    return view(sc, head)


async def dismiss(session, owner, config_id, message_id, revision):
    await source_ai.locked(session)
    _, head = await own(session, owner, config_id, message_id, revision)
    await source_ai.invalidate(session, config_id, message_id)
    head.status = "dismissed"
    set_metadata(head, claim=None)
    await session.commit()
    return {"ok": True}


async def read_detail(sc, message_id):
    """Reuse the adapter's exact read request. No calendar fetch/apply or AI."""
    from hmbi.config import settings
    from hmbi.seal import unseal
    from hmbi.sources import schulmanager as sm
    from zoneinfo import ZoneInfo
    st = sc.settings or {}
    async with asyncio.timeout(90), httpx.AsyncClient(
            timeout=httpx.Timeout(20, connect=10), follow_redirects=False, trust_env=False) as http:
        api = sm.Client(http, unseal(st.get("email")), unseal(st.get("password")),
                        st.get("institution_id"), st.get("user_id"))
        await api.login()
        students = api.students(st.get("student_id"))
        detail = await sm.letter_detail(api, int(message_id.removeprefix("letter:")), students)
        return sm.letter_message(detail, ZoneInfo(st.get("timezone") or settings.tz))


async def retry(session, owner, config_id, message_id, revision):
    from hmbi.sources import schulmanager as sm
    sc, head = await own(session, owner, config_id, message_id, revision)
    if not view(sc, head)["can_retry"]:
        raise HTTPException(422, "review.retry_unavailable")
    stamp = sc.created_at
    config = SimpleNamespace(settings=copy.deepcopy(sc.settings))
    await session.commit()
    try:
        message = await read_detail(config, message_id)
    except sm.ModuleUnavailable:
        raise HTTPException(409, "review.detail_refused") from None
    except (sm.FetchError, sm.ModuleFailed, httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
        raise HTTPException(502, "review.detail_failed") from None
    await source_ai.locked(session)
    sc, head = await own(session, owner, config_id, message_id, revision)
    if sc.created_at != stamp or sc.settings != config.settings:
        raise HTTPException(409, "review.message_changed")
    if message.id != message_id or message.revision_order < head.revision_order:
        raise HTTPException(409, "review.message_changed")
    payload = message.canonical()
    hashed = source_ai.revision_digest(payload)
    if message.revision_order == head.revision_order and head.input_hash != hashed:
        raise HTTPException(409, "review.message_changed")
    if hashed != head.input_hash:
        await source_ai.invalidate(session, config_id, message_id)
        head.revision_order, head.revision_token = message.revision_order, message.revision_token
        head.input_hash, head.payload = hashed, payload
        head.error = None if message.ready else "incomplete_message"
    # Recovered content remains in Review, even when automatic AI is enabled.
    await session.commit()
    return view(sc, head)


async def decide(session, src, sc, payload, change):
    # Separate targetless creates in a schedule are distinct proposals. The
    # automatic thread-alias matcher would bind the second to the first accepted
    # event. Explicit targets/updates still use all existing provenance checks.
    if (change.action == "create" and not change.target and not payload.get("source_event_refs")
            and not payload.get("reply_to_id")):
        fields, reason = source_ai.fields_for(change, payload, None)
        return None, fields, reason
    return await source_ai.decide(session, src, sc, payload, change)


async def generate(session, user, config_id, message_id, revision):
    owner = user.id
    await source_ai.locked(session)
    user = await session.get(User, owner)
    sc, head = await own(session, owner, config_id, message_id, revision)
    if head.error == "revision_conflict":
        raise HTTPException(409, "review.message_changed")
    if not view(sc, head)["can_generate"]:
        raise HTTPException(422, "review.body_required")
    src = sources.for_config(sc)
    if src is None:
        raise HTTPException(409, "review.source_unavailable")
    try:
        config = await source_ai.effective(session, user)
    except (ingest.ProviderRefused, llm.LLMUnavailable):
        raise HTTPException(409, "review.model_unavailable") from None
    payload = model_payload(head)
    fingerprint = source_ai.digest(payload)
    meta = metadata(head)
    if meta.get("generated") == fingerprint:
        return {"ok": True, "duplicate": True}
    if meta.get("claim") and meta.get("until", "") > utcnow().isoformat():
        raise HTTPException(409, "review.generating")
    claim = uuid4().hex
    stamp = sc.created_at
    consent = (sc.ai_enabled, sc.sync_enabled)
    set_metadata(head, claim=claim, until=(utcnow() + timedelta(minutes=5)).isoformat())
    await session.commit()
    try:
        async with asyncio.timeout(180):
            answer = await source_ai.extract(config, payload)
        source_ai.validate_evidence(answer, payload)
    except (ingest.ProviderRefused, llm.LLMUnavailable, ValueError, TimeoutError):
        await source_ai.locked(session)
        _, head = await own(session, owner, config_id, message_id)
        if metadata(head).get("claim") == claim:
            set_metadata(head, claim=None)
        await session.commit()
        raise HTTPException(502, "review.model_unavailable") from None
    try:
        await source_ai.locked(session)
        sc, head = await own(session, owner, config_id, message_id, revision)
        current_user = await session.get(User, owner)
        src = sources.for_config(sc)
        if (sc.created_at != stamp or src is None or current_user is None
                or consent != (sc.ai_enabled, sc.sync_enabled)
                or metadata(head).get("claim") != claim
                or source_ai.digest(model_payload(head)) != fingerprint):
            raise HTTPException(409, "review.message_changed")
        try:
            if await source_ai.effective(session, current_user) != config:
                raise HTTPException(409, "review.model_changed")
        except (ingest.ProviderRefused, llm.LLMUnavailable):
            raise HTTPException(409, "review.model_unavailable") from None
        choices = [await decide(session, src, sc, payload, change) for change in answer.proposals]
        targets = [event.id for event, _, _ in choices if event is not None]
        parts = {p["id"]: p["text"] for p in payload["parts"]}
        queued = 0
        for change, (event, _, reason) in zip(answer.proposals, choices):
            if event and targets.count(event.id) > 1:
                reason = "conflicting_operations"
            data = change.model_dump(mode="json", exclude_unset=True)
            key = source_ai.digest({"review": fingerprint, "change": data})
            existing = await session.scalar(select(SourceOperation.id).where(
                SourceOperation.config_id == config_id, SourceOperation.message_id == message_id,
                SourceOperation.revision_order == head.revision_order, SourceOperation.op_key == key))
            if existing:
                continue
            evidence = [s.model_dump() | {"source_text": parts[s.part_id],
                        "source_sha256": hashlib.sha256(parts[s.part_id].encode()).hexdigest()}
                        for s in change.evidence]
            op = SourceOperation(config_id=config_id, message_id=message_id,
                                 revision_order=head.revision_order, op_key=key, action=change.action,
                                 event_id=event.id if event else None, evidence=evidence, proposal=data)
            session.add(op)
            await session.flush()
            session.add(Proposal(owner_id=owner, kind="event", status="pending",
                item={"manual_review": True, "review_input": fingerprint, "reason": reason,
                      "title": event.title if event else None, **change.patch.model_dump(exclude_unset=True)},
                raw_payload=data, provider=config[0], model=config[1], source_type=src.source_type,
                source_ref=sources.ref(src, sc), source_operation_id=op.id, event_id=op.event_id,
                concerns=sc.concerns))
            queued += 1
        set_metadata(head, claim=None, generated=fingerprint)
        await session.commit()
        return {"ok": True, "duplicate": False, "count": queued}
    except HTTPException:
        # A rejected late answer must not leave a live claim blocking an
        # immediate retry after a provider change. Never touch a newer claim.
        await session.rollback()
        await source_ai.locked(session)
        sc = await session.get(SourceConfig, config_id)
        head = await session.get(SourceMessage, (config_id, message_id)) if sc and sc.owner_id == owner else None
        if head and metadata(head).get("claim") == claim:
            set_metadata(head, claim=None)
        await session.commit()
        raise
