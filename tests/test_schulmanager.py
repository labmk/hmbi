"""Handwritten protocol-shape fixtures only; no live calls or household data.

HA reference: auth, actualLesson/classHour, exams/homework and dedicated letter reads.
webyouth client: event/isCancelled, letter text/timestamps and pagination.
These tests verify our synthetic contract, not compatibility with a live school.
"""

import asyncio
import base64
import copy
import json
import logging
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from icalendar import Calendar
from sqlalchemy import delete, select

from hmbi import source_ai, sources
from hmbi.database import get_session
from hmbi.ical import parse
from hmbi.models import Event, SourceMessage, Task, User
from hmbi.seal import is_sealed, seal
from hmbi.sources import schulmanager as sm
from hmbi.sources.mixed import MixedResult

UTC = timezone.utc
START = datetime(2026, 11, 1, tzinfo=UTC)
END = START + timedelta(days=28)
EMAIL, PASSWORD = "synthetic-parent@example.invalid", "synthetic-private-password"
FIXTURE = Path(__file__).parent / "fixtures" / "schulmanager.json"
REAL_CLIENT = httpx.AsyncClient


@pytest.fixture
def wire(monkeypatch):
    state = SimpleNamespace(data=json.loads(FIXTURE.read_text()), requests=[], login_count=0,
                            fail=None, refuse=(), broken=(), broken_status=500, unauthorized=0, raised=None, overrides={}, rotated=None, call_count=0)

    def handle(request):
        state.requests.append(request)
        assert request.url.host == "login.schulmanager-online.de"
        if state.raised:
            raise state.raised
        path = request.url.path
        if path in state.overrides:
            return state.overrides[path]()
        payload = json.loads(request.content)
        if path == "/api/login":
            state.login_count += 1
            assert payload["password"] == PASSWORD and payload["emailOrUsername"] == EMAIL
            assert "hash" not in payload
            if state.fail == "login":
                return httpx.Response(401, text=EMAIL + PASSWORD)
            return httpx.Response(200, json=state.data["login"])
        assert path == "/api/calls"
        # Inspect every actual attempt, including unauthorized retries and
        # whole batches, before returning any simulated server response.
        assert all(not (c["moduleName"] == "letters" and c["endpointName"] == "confirm")
                   for c in payload["requests"]), "Confirmation reached transport"
        assert request.headers["Authorization"] == "Bearer " + (
            state.rotated if state.rotated and state.call_count else state.data["login"]["jwt"])
        assert payload["bundleVersion"] == sm.BUNDLE_VERSION
        state.call_count += 1
        if state.unauthorized:
            state.unauthorized -= 1
            return httpx.Response(401, text=PASSWORD)
        results = []
        for call in payload["requests"]:
            endpoint, params = call["endpointName"], call.get("parameters", {})
            if state.fail == endpoint:
                return httpx.Response(200, json={"results": [{"status": 400, "data": PASSWORD}]})
            if endpoint in state.broken:
                return httpx.Response(200, json={"results": [{"status": state.broken_status, "data": PASSWORD}]})
            if endpoint in state.refuse:
                return httpx.Response(200, json={"results": [{"status": 403, "data": PASSWORD}]})
            if endpoint == "get-actual-lessons":
                assert params["student"]["classId"] == 700  # full student, not just id
                data = state.data["lessons"]
            elif endpoint == "get-exams":
                data = state.data["exams"]
            elif endpoint == "get-homework":
                data = state.data["homework"]
            elif endpoint == "user-can-get-notifications":
                data = True
            elif endpoint == "get-letters":
                offset = params.get("offset", 0)
                data = state.data["letters"][offset:offset + 16]
            elif endpoint == "get-letter-for-reading":
                assert call["moduleName"] == "letters"
                assert set(params) == {"letterId"} and type(params["letterId"]) is int
                data = state.data["details"][str(params["letterId"])]
            else:
                pytest.fail("Unexpected endpoint: " + endpoint)
            results.append({"status": 200, "data": data})
        return httpx.Response(200, json={"results": results}, headers=(
            {"x-new-bearer-token": state.rotated} if state.rotated else {}))

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False and kwargs["trust_env"] is False
        assert kwargs["timeout"].read == 20
        return REAL_CLIENT(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(sm, "httpx", SimpleNamespace(AsyncClient=client, Timeout=httpx.Timeout,
                                                    RequestError=httpx.RequestError))
    return state


def config(**changes):
    return SimpleNamespace(id=1, owner_id=2, settings={"email": seal(EMAIL), "password": seal(PASSWORD),
                                                   "timezone": "Europe/Berlin", **changes})


async def test_login_substitution_cancellation_school_event_exam_homework_letters(wire):
    result = await sm.fetch(config(), START, END)
    assert isinstance(result, MixedResult) and result.calendar_complete
    assert (result.scope.person_id, result.scope.source_id, result.scope.config_id) == (2, "schulmanager", 1)
    items, skipped = parse(result.calendars[0])
    assert skipped == 0
    events = [i for i in items if i.kind == "event"]
    assert len(events) == 5  # replacement/cancelled pair produces one slot
    substitution = next(i for i in events if "Substitution" in i.fields["title"])
    assert substitution.fields["location"] == "Room B"
    cancellation = next(i for i in events if i.fields["title"] == "Art")
    assert cancellation.fields["cancelled"] is True
    project = next(i for i in events if i.fields["title"] == "Synthetic school project")
    assert project.fields["location"] == "Hall"
    assert project.fields["timezone"] == "Europe/Berlin"
    assert project.fields["dtstart"].hour == 10  # November: 11:00 local = 10:00 UTC
    exam = next(i for i in events if i.fields["title"] == "Mathematics - Test")
    assert exam.fields["dtend"] - exam.fields["dtstart"] == timedelta(minutes=105)
    task = next(i for i in items if i.kind == "task")
    assert task.fields["title"] == "Science: Read the synthetic worksheet"
    assert task.fields["due_date"].isoformat() == "2026-11-04T23:00:00+00:00"
    message, attached = result.messages
    assert message.id == "letter:70" and message.ready
    assert message.parts[1].text == "School project on 3 November."
    assert not attached.ready and not attached.complete
    canonical = json.dumps(attached.canonical())
    assert "synthetic.pdf" in canonical
    assert "private-object-key" not in canonical and "private-decryption-key" not in canonical
    assert not any(".pdf" in str(r.url) for r in wire.requests)


async def test_slot_uid_survives_changed_subject_and_cancellation(wire):
    first = Calendar.from_ical((await sm.fetch(config(), START, END)).calendars[0])
    original = first.walk("VEVENT")[0]
    wire.data["lessons"][0]["actualLesson"]["subject"] = {"name": "Changed subject"}
    wire.data["lessons"][0]["isCancelled"] = True
    second = Calendar.from_ical((await sm.fetch(config(), START, END)).calendars[0])
    changed = second.walk("VEVENT")[0]
    assert changed["UID"] == original["UID"] and changed["STATUS"] == "CANCELLED"


async def test_401_reauth_is_bounded_and_renewal_reuses_school(wire):
    wire.unauthorized = 1
    await sm.fetch(config(), START, END)
    assert wire.login_count == 2
    logins = [json.loads(r.content) for r in wire.requests if r.url.path == "/api/login"]
    assert logins[-1]["institutionId"] == 900
    wire.requests.clear()
    async with sm.httpx.AsyncClient(timeout=httpx.Timeout(20), follow_redirects=False, trust_env=False) as http:
        api = sm.Client(http, EMAIL, PASSWORD)
        api.token, api.expires = "expired", 0
        await api.calls([{"moduleName": "exams", "endpointName": "get-exams", "parameters": {}}])
        assert api.token == "synthetic-bearer-value"
    assert wire.login_count == 3
    wire.unauthorized = 2
    with pytest.raises(sources.SourceError, match="login rejected"):
        await sm.fetch(config(), START, END)
    assert wire.login_count == 5  # initial login + one retry, no recursion


@pytest.mark.parametrize("failure,expected", [
    ("login", sm.BAD_CREDENTIALS), ("get-actual-lessons", sm.SERVICE_CHANGED),
    ("get-exams", sm.SERVICE_CHANGED), ("get-homework", sm.SERVICE_CHANGED),
    ("get-letters", sm.SERVICE_CHANGED), ("get-letter-for-reading", sm.SERVICE_CHANGED),
])
async def test_failures_are_fixed_safe_errors(wire, caplog, failure, expected):
    wire.fail = failure
    caplog.set_level(logging.DEBUG)
    with pytest.raises(sm.FetchError) as exc:
        await sm.fetch(config(), START, END)
    assert str(exc.value).startswith(expected) and exc.value.calendar_complete is False
    assert "stage=" in str(exc.value) and "reason=" in str(exc.value)
    for secret in (EMAIL, PASSWORD, "synthetic-bearer-value", "private-decryption-key"):
        assert secret not in caplog.text + str(exc.value)


@pytest.mark.parametrize("failure", ["network", "malformed", "missing-time", "oversized-text", "multi-school", "wrong-student"])
async def test_other_failures_do_not_return_partial_snapshots(wire, failure):
    cfg = config()
    expected = sm.SERVICE_CHANGED
    if failure == "network":
        wire.raised = httpx.ConnectError(PASSWORD + EMAIL)
        expected = sm.NETWORK
    elif failure == "malformed":
        wire.data["lessons"] = {"private": PASSWORD}
    elif failure == "missing-time":
        del wire.data["lessons"][0]["classHour"]["from"]
    elif failure == "oversized-text":
        wire.data["details"]["70"]["text"] = "x" * 15001
    elif failure == "multi-school":
        wire.data["login"] = {"multipleAccounts": [{"id": 900}]}
        expected = "Schulmanager: select a school/account ID in Connected services."
    else:
        cfg.settings["student_id"] = "999"
        expected = "Schulmanager: selected student is unavailable for this parent account."
    with pytest.raises(sm.FetchError) as exc:
        await sm.fetch(cfg, START, END)
    assert str(exc.value).startswith(expected)
    assert PASSWORD not in str(exc.value) and EMAIL not in str(exc.value)


async def test_letter_pagination_revisions_and_weekday_times(wire):
    base = wire.data["details"]["70"]
    wire.data["letters"] = [{"id": 200 + i} for i in range(17)]
    wire.data["details"] = {str(200 + i): {**base, "id": 200 + i} for i in range(17)}
    wire.data["lessons"][0]["classHour"]["fromByDay"] = [None, "08:15:00", None, None, None, None, None]
    result = await sm.fetch(config(institution_id="900", student_id="100"), START, END)
    assert len(result.messages) == 17
    assert any(c.get("parameters", {}).get("offset") == 15
               for r in wire.requests if r.url.path == "/api/calls"
               for c in json.loads(r.content)["requests"])
    event = Calendar.from_ical(result.calendars[0]).walk("VEVENT")[0]
    assert event.decoded("DTSTART").minute == 15
    before = result.messages[0]
    detail = copy.deepcopy(wire.data["details"]["200"])
    detail["text"] = "Updated synthetic notice"
    detail["updatedAt"] = "2026-11-01T10:00:00Z"
    after = sm.letter_message(detail, sm.ZoneInfo("Europe/Berlin"))
    assert before.id == after.id and after.revision_order > before.revision_order
    assert after.revision_token != before.revision_token


async def test_letter_detail_without_dates_takes_them_from_the_list(wire):
    # Live shape (2026-11-06): get-letter-for-reading answers no date at all;
    # the sync failed with invalid-instant on every letter.
    for detail in wire.data["details"].values():
        for key in ("createdAt", "sentDate", "updatedAt"):
            detail.pop(key, None)
    result = await sm.fetch(config(institution_id="900", student_id="100"), START, END)
    first = {m.id: m for m in result.messages}["letter:70"]
    assert any(p.id == "body" and "3 November" in p.text for p in first.parts)
    dated = sm.letter_message({**wire.data["letters"][0], "text": "x"}, sm.ZoneInfo("Europe/Berlin"))
    assert first.revision_order == dated.revision_order


async def test_named_collection_variants_and_selected_child_letters(wire):
    wire.data["lessons"] = {"lessons": wire.data["lessons"]}
    wire.data["exams"] = {"exams": wire.data["exams"]}
    wire.data["homework"] = {"homeworks": wire.data["homework"]}
    wire.data["letters"][1]["studentStatuses"] = [{"studentId": 101}]
    result = await sm.fetch(config(student_id="100"), START, END)
    assert result.calendar_complete and [m.id for m in result.messages] == ["letter:70"]


@pytest.mark.parametrize("status,expected", [(302, sm.SERVICE_CHANGED), (500, sm.NETWORK), (429, sm.NETWORK)])
async def test_http_statuses_and_redirects_are_not_followed(wire, status, expected):
    wire.overrides["/api/calls"] = lambda: httpx.Response(
        status, headers={"Location": "https://untrusted.example.invalid/private"}, text=PASSWORD)
    with pytest.raises(sm.FetchError) as exc:
        await sm.fetch(config(), START, END)
    assert str(exc.value).startswith(expected)
    assert all(r.url.host == "login.schulmanager-online.de" for r in wire.requests)


async def test_malformed_json_oversized_response_and_timeout_are_safe(wire, monkeypatch):
    wire.overrides["/api/calls"] = lambda: httpx.Response(200, text=PASSWORD)
    with pytest.raises(sm.FetchError, match="service response changed"):
        await sm.fetch(config(), START, END)
    wire.overrides.clear()
    monkeypatch.setattr(sm, "MAX_BYTES", 10)
    with pytest.raises(sm.FetchError, match="service response changed"):
        await sm.fetch(config(), START, END)
    monkeypatch.setattr(sm, "MAX_BYTES", 8 * 1024 * 1024)
    wire.raised = httpx.ReadTimeout(PASSWORD)
    with pytest.raises(sm.FetchError) as exc:
        await sm.fetch(config(), START, END)
    assert str(exc.value).startswith(sm.NETWORK)


async def test_bundle_telemetry_does_not_depend_on_frontend_assets(wire):
    # A missing/changed SPA used to abort an otherwise usable API login.
    wire.overrides["/"] = lambda: httpx.Response(503, text=PASSWORD)
    assert (await sm.fetch(config(), START, END)).calendar_complete
    assert {r.url.path for r in wire.requests} == {"/api/login", "/api/calls"}
    assert all(r.url.host == "login.schulmanager-online.de" for r in wire.requests)


@pytest.mark.parametrize("path,response,expected_stage,reason,http_status,call_status", [
    ("/api/login", lambda: httpx.Response(302), "login/session", "http-status", 302, None),
    ("/api/login", lambda: httpx.Response(200, text="<html>private login page</html>"),
     "login/session", "invalid-json", 200, None),
    ("/api/login", lambda: httpx.Response(200, json={"requireTOTP": True}),
     "login/session", "two-factor-required", 200, None),
    ("/api/login", lambda: httpx.Response(200, json={"requireTwoFactorEmailCode": True}),
     "login/session", "two-factor-required", 200, None),
    ("/api/login", lambda: httpx.Response(403, json={"error": {"untrustedNetwork": True}}),
     "login/session", "untrusted-network", 403, None),
    ("/api/login", lambda: httpx.Response(200, json={"user": {}}),
     "token/login", "missing-or-invalid-token", 200, None),
    ("/api/login", lambda: httpx.Response(200, json={"jwt": "opaque-synthetic", "user": {}}),
     "login/students", "no-linked-students", 200, None),
    ("/api/calls", lambda: httpx.Response(200, json={"results": [{"status": 400, "data": PASSWORD}]}),
     "call/schedules/get-actual-lessons", "status", 200, 400),
    ("/api/calls", lambda: httpx.Response(200, json={"results": [{"status": 401, "data": PASSWORD}]}),
     "call/schedules/get-actual-lessons", "status", 200, 401),
    ("/api/calls", lambda: httpx.Response(429, text=PASSWORD),
     "call/schedules/get-actual-lessons", "rate-limit", 429, None),
    ("/api/calls", lambda: httpx.Response(200, json={"results": []}),
     "call/schedules/get-actual-lessons", "result-count", 200, None),
])
async def test_diagnostic_failure_stage_and_status(wire, caplog, path, response, expected_stage,
                                                 reason, http_status, call_status):
    caplog.set_level(logging.INFO)
    wire.overrides[path] = response
    records = []
    with pytest.raises(sm.FetchError) as exc:
        await sm.fetch(config(), START, END, diagnostic=records.append)
    assert exc.value.stage == expected_stage
    assert exc.value.reason == reason
    failure = records[-1]
    assert failure["event"] == "failure" and failure["stage"] == expected_stage
    assert (failure["http_status"], failure["call_status"]) == (http_status, call_status)
    assert failure["content_type"] is not None and isinstance(failure["bytes"], int)
    assert f"stage={expected_stage}" in str(exc.value)
    assert f"HTTP={http_status}" in str(exc.value)
    output = json.dumps(records) + caplog.text + str(exc.value)
    for private in (PASSWORD, EMAIL, "opaque-synthetic", "private login page", "synthetic-bearer-value"):
        assert private not in output


@pytest.mark.parametrize("failure,expected_stage", [
    ("missing-time", "call/schedules/get-actual-lessons/parse"),
    ("homework", "call/classbook/get-homework/parse"),
    ("letter", "call/letters/get-letter-for-reading/parse"),
    ("letters", "call/letters/get-letters/parse"),
])
async def test_parser_failures_keep_the_responsible_call(wire, failure, expected_stage):
    if failure == "missing-time":
        del wire.data["lessons"][0]["classHour"]["from"]
    elif failure == "homework":
        wire.data["homework"] = {PASSWORD: EMAIL}
    elif failure == "letter":
        del wire.data["details"]["70"]["title"]
    else:
        wire.data["letters"] = [{"id": "invalid-private-id"}]
    with pytest.raises(sm.FetchError) as exc:
        await sm.fetch(config(), START, END)
    assert exc.value.stage == expected_stage
    assert exc.value.diagnostic["http_status"] == 200
    assert exc.value.diagnostic["call_status"] == 200
    assert not exc.value.calendar_complete


async def test_letters_failure_names_letters(wire):
    wire.fail = "get-letters"
    with pytest.raises(sm.FetchError) as exc:
        await sm.fetch(config(), START, END)
    assert exc.value.stage == "call/letters/get-letters"
    assert exc.value.diagnostic["call_status"] == 400


async def test_shape_redacts_values_unknown_keys_headers_and_content_type(wire, caplog):
    caplog.set_level(logging.DEBUG)
    wire.overrides["/api/login"] = lambda: httpx.Response(200, json={
        "requireTOTP": True, PASSWORD: EMAIL, "error": {"message": PASSWORD}}, headers={
            "Set-Cookie": "session=" + PASSWORD, "X-New-Bearer-Token": PASSWORD,
            "Content-Type": "application/private-" + PASSWORD})
    records = []
    with pytest.raises(sm.FetchError):
        await sm.fetch(config(), START, END, diagnostic=records.append)
    response = next(r for r in records if r["stage"] == "login/session" and r["event"] == "response")
    assert response["shape"]["keys"] == ["error", "requireTOTP"]
    assert response["shape"]["unknown_keys"] == 1
    assert response["shape"]["fields"]["error"]["fields"]["message"]["type"] == "string"
    assert response["content_type"] == "other"
    for secret in (PASSWORD, EMAIL, "synthetic-bearer-value", "session="):
        assert secret not in json.dumps(records) + caplog.text


async def test_password_is_sent_as_typed_without_a_salt_round(wire):
    # Schulmanager dropped get-salt and the client hash (2026-12-06): a non-ASCII password goes as is.
    cfg = config()
    password = "synthetic-äöüß-😀"
    cfg.settings["password"] = seal(password)
    wire.overrides["/api/login"] = lambda: httpx.Response(200, json=wire.data["login"])
    await sm.fetch(cfg, START, END)
    body = [json.loads(r.content) for r in wire.requests if r.url.path == "/api/login"][0]
    assert body["password"] == password and "hash" not in body
    assert "/api/get-salt" not in {r.url.path for r in wire.requests}


def synthetic_jwt(exp):
    claims = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return "synthetic." + claims + ".signature"


async def test_expiry_and_rotated_header_token(wire):
    wire.data["login"]["jwt"] = synthetic_jwt(time.time() + 600)
    wire.rotated = synthetic_jwt(time.time() + 1800)
    records = []
    assert (await sm.fetch(config(), START, END, diagnostic=records.append)).calendar_complete
    assert any(r["stage"] == "token/rotation" for r in records)
    assert wire.rotated not in json.dumps(records)
    async with sm.httpx.AsyncClient(timeout=httpx.Timeout(20), follow_redirects=False, trust_env=False) as http:
        api = sm.Client(http, EMAIL, PASSWORD)
        api.set_token(synthetic_jwt(time.time() + 60))
        assert api.expires <= time.monotonic()
        api.set_token(synthetic_jwt(time.time() + 1200))
        assert 890 < api.expires - time.monotonic() < 910


async def test_invalid_token_expiry_keeps_token_stage(wire):
    wire.data["login"]["jwt"] = synthetic_jwt("private-expiry-value")
    records = []
    with pytest.raises(sm.FetchError) as exc:
        await sm.fetch(config(), START, END, diagnostic=records.append)
    assert exc.value.stage == "token/login" and exc.value.reason == "invalid-token-expiry"
    assert records[-1]["http_status"] == 200
    assert "private-expiry-value" not in json.dumps(records) + str(exc.value)


async def test_nested_letter_status_and_snapshot_failure_have_stages(wire, monkeypatch):
    detail = wire.data["details"]["70"]
    wire.data["details"]["70"] = {"status": 400, "data": {"id": 70, "text": PASSWORD}}
    with pytest.raises(sm.FetchError) as exc:
        await sm.fetch(config(), START, END)
    assert exc.value.stage == "call/letters/get-letter-for-reading/parse"
    assert exc.value.diagnostic["call_status"] == 400
    wire.data["details"]["70"] = detail
    monkeypatch.setattr(sm, "MAX_ICS_BYTES", 1)
    with pytest.raises(sm.FetchError) as exc:
        await sm.fetch(config(), START, END)
    assert exc.value.stage == "snapshot" and exc.value.reason == "calendar-too-large"
    assert exc.value.diagnostic["http_status"] is None


async def test_read_allowlist_rejects_mutations_without_network(wire):
    async with sm.httpx.AsyncClient(timeout=httpx.Timeout(20), follow_redirects=False, trust_env=False) as http:
        api = sm.Client(http, EMAIL, PASSWORD)
        for module, endpoint, parameters in [
            ("letters", "confirm", {"studentLetterStatus": {"id": 70}}),
            ("letters", "confirm-letter", {}),
            ("letters", "poqa", {"action": {"model": "modules/letters/letter", "action": "update"}}),
        ]:
            with pytest.raises(sm.FetchError):
                await api.call(module, endpoint, parameters)
        for confirmation in ({"studentLetterStatus": {"id": 70}},
                             {"studentLetterStatus": {"id": 70}, "formData": {"answer": True}}):
            with pytest.raises(sm.FetchError):
                await api.calls([
                    {"moduleName": "letters", "endpointName": "get-letter-for-reading", "parameters": {"letterId": 70}},
                    {"moduleName": "letters", "endpointName": "confirm", "parameters": confirmation},
                ])
    assert wire.requests == []


async def test_dedicated_letter_read_batch_and_reauth_never_confirm(wire):
    wire.unauthorized = 1
    async with sm.httpx.AsyncClient(timeout=httpx.Timeout(20), follow_redirects=False, trust_env=False) as http:
        api = sm.Client(http, EMAIL, PASSWORD)
        result = await api.calls([
            {"moduleName": "letters", "endpointName": "get-letter-for-reading", "parameters": {"letterId": key}}
            for key in (70, 71)])
    assert result == [wire.data["details"][str(key)] for key in (70, 71)]
    batches = [json.loads(r.content)["requests"] for r in wire.requests if r.url.path == "/api/calls"]
    assert len(batches) == 2 and batches[0] == batches[1]
    assert wire.login_count == 2


async def test_review_detail_reuses_dedicated_read_without_other_module_calls(wire, monkeypatch):
    from hmbi import source_review
    monkeypatch.setattr(source_review, "httpx", sm.httpx)
    wire.unauthorized = 1
    message = await source_review.read_detail(config(), "letter:70")
    assert message.ready and message.complete and message.id == "letter:70"
    assert message.parts[1].text == "School project on 3 November."
    sent = [call for r in wire.requests if r.url.path == "/api/calls"
            for call in json.loads(r.content)["requests"]]
    assert sent == [{"moduleName": "letters", "endpointName": "get-letter-for-reading",
                     "parameters": {"letterId": 70}}] * 2


async def test_account_disambiguator_is_forwarded_to_login_and_relogin(wire):
    wire.unauthorized = 1
    await sm.fetch(config(institution_id="900", user_id="42"), START, END)
    requests = [json.loads(r.content) for r in wire.requests if r.url.path == "/api/login"]
    assert len(requests) == 2
    assert all(r["userId"] == 42 and r["institutionId"] == 900 for r in requests)


async def test_transport_failure_and_context_are_isolated(wire):
    wire.raised = httpx.ConnectError(PASSWORD)
    records = [[], []]
    results = await asyncio.gather(
        sm.fetch(config(email=None), START, END, diagnostic=records[0].append),
        sm.fetch(config(), START, END, diagnostic=records[1].append), return_exceptions=True)
    assert results[0].stage == "config" and results[1].stage == "login/session"
    assert records[0][-1]["http_status"] is None and records[1][-1]["http_status"] is None
    assert sm.current.get() is None


async def test_diagnose_reads_stored_config_without_applying_or_writing(wire, tmp_path, monkeypatch, capsys):
    from hmbi.sources.schulmanager import diagnose

    path = tmp_path / "diagnostic.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE source_configs (id INTEGER, owner_id INTEGER, config_key TEXT, settings TEXT)")
        db.execute("INSERT INTO source_configs VALUES (?, ?, ?, ?)", (1, 2, "schulmanager", json.dumps(config().settings)))
    before = path.read_bytes()
    monkeypatch.setattr(sm.settings, "database_url", "sqlite+aiosqlite:///" + str(path))
    async def forbidden(*args, **kwargs):
        pytest.fail("diagnose invoked the mutating sync runner")
    monkeypatch.setattr(sources, "sync", forbidden)
    assert await diagnose.diagnose(2) == 0
    assert path.read_bytes() == before
    output = capsys.readouterr().out
    records = [json.loads(line) for line in output.splitlines()]
    assert records[-1] == {"stage": "snapshot", "event": "success",
                           "available_modules": ["timetable", "exams", "homework", "letters"],
                           "unavailable_modules": [], "module_errors": [], "module_notes": {}}
    assert any(r["stage"] == "call/letters/get-letter-for-reading/parse" for r in records)
    assert all(v not in output for v in (PASSWORD, EMAIL, "Synthetic", "Student", "synthetic-bearer-value"))
    assert await diagnose.diagnose(999) == 2
    assert "stored-config-unavailable" in capsys.readouterr().out


async def test_diagnose_failure_is_redacted_and_nonzero(wire, monkeypatch, capsys):
    from hmbi.sources.schulmanager import diagnose

    monkeypatch.setattr(diagnose, "stored_config", lambda user: config())
    wire.fail = "get-exams"
    assert await diagnose.diagnose(2) == 1
    output = capsys.readouterr().out
    failure = json.loads(output.splitlines()[-1])
    assert failure["stage"] == "call/exams/get-exams" and failure["http_status"] == 200
    assert failure["call_status"] == 400 and failure["event"] == "failure"
    assert all(v not in output for v in (PASSWORD, EMAIL, "synthetic-bearer-value"))


def test_diagnose_missing_database_is_not_created(tmp_path, monkeypatch):
    from hmbi.sources.schulmanager import diagnose

    path = tmp_path / "absent.sqlite"
    monkeypatch.setattr(sm.settings, "database_url", "sqlite+aiosqlite:///" + str(path))
    with pytest.raises(sqlite3.OperationalError):
        diagnose.stored_config(1)
    assert not path.exists()


async def test_dst_and_multiple_children_have_separate_stable_items(wire):
    original = wire.data["lessons"][0]
    before, after = copy.deepcopy(original), copy.deepcopy(original)
    before["date"], after["date"] = "2026-10-24", "2026-10-26"
    wire.data["lessons"] = [before, after]
    second = copy.deepcopy(wire.data["login"]["user"]["associatedParents"][0])
    second["student"]["id"] = 101
    wire.data["login"]["user"]["associatedParents"].append(second)
    result = await sm.fetch(config(), START - timedelta(days=10), END)
    items, skipped = parse(result.calendars[0])
    lesson_items = [i for i in items if i.uid.startswith("schulmanager-lesson-")]
    assert skipped == 0 and len({i.uid for i in lesson_items}) == 4
    assert {i.fields["dtstart"].hour for i in lesson_items} == {6, 7}


async def test_config_secrets_ai_default_and_failure_preserves_rows(client, wire, monkeypatch):
    response = await client.put("/api/sources/schulmanager/config", json={
        "email": EMAIL, "password": PASSWORD, "timezone": "Europe/Berlin", "sync_enabled": True})
    assert response.status_code == 200
    view = (await client.get("/api/sources")).json()["sources"]
    view = next(v for v in view if v["source"]["id"] == "schulmanager")
    assert view["source"]["messages"] and not view["ai_enabled"]
    assert view["values"]["email_set"] and view["values"]["password_set"]
    assert EMAIL not in json.dumps(view) and PASSWORD not in json.dumps(view)
    async with get_session() as session:
        owner = (await session.execute(select(User).where(User.email == "test@example.com"))).scalar_one()
        sc = await sources.config_of(session, sources.get("schulmanager"), owner.id)
        assert is_sealed(sc.settings["email"]) and is_sealed(sc.settings["password"])
        cid, owner_id = sc.id, owner.id
    monkeypatch.setattr(sources, "utcnow", lambda: START + timedelta(days=1))
    summary = (await client.post("/api/sources/schulmanager/sync")).json()
    assert summary["ok"] and summary["created"] == 6
    ref = f"schulmanager:{cid}"
    async with get_session() as session:
        events = (await session.execute(select(Event).where(Event.source_ref == ref))).scalars().all()
        task = (await session.execute(select(Task).where(Task.source_ref == ref))).scalar_one()
        task_id = task.id
        assert len(events) == 5 and task.owner_id == owner_id
        personal = next(e for e in events if e.title == "Mathematics")
        personal.human_edited, personal.title = True, "Personal calendar title"
        task.title = "Personal task title"
        await session.commit()
    toggled = await client.post(f"/api/tasks/{task_id}/toggle")
    assert toggled.status_code == 200 and toggled.json()["completed"]
    wire.fail = "get-exams"  # schedule succeeded, next endpoint fails
    failed = (await client.post("/api/sources/schulmanager/sync")).json()
    assert not failed["ok"]
    assert "stage=call/exams/get-exams" in failed["error"]
    assert "HTTP=200; call=400" in failed["error"]
    async with get_session() as session:
        assert len((await session.execute(select(Event).where(Event.source_ref == ref))).scalars().all()) == 5
        kept_task = (await session.execute(select(Task).where(Task.source_ref == ref))).scalar_one()
        assert kept_task.title == "Personal task title" and kept_task.completed and kept_task.human_edited
    wire.fail = None
    wire.data["lessons"] = []
    summary = (await client.post("/api/sources/schulmanager/sync")).json()
    assert summary["ok"] and summary["deleted"] == 3  # personal row survives; exam still present
    async with get_session() as session:
        kept_task = await session.get(Task, task_id)
        assert kept_task.completed and kept_task.title == "Personal task title"
    await client.delete("/api/sources/schulmanager/config")
    async with get_session() as session:
        assert not (await session.execute(select(SourceMessage).where(SourceMessage.config_id == cid))).scalars().all()
        edited = (await session.execute(select(Event).where(Event.owner_id == owner_id, Event.title == "Personal calendar title"))).scalar_one()
        edited_task = (await session.execute(select(Task).where(Task.owner_id == owner_id, Task.title == "Personal task title"))).scalar_one()
        assert edited.source_ref is None and edited_task.source_ref is None
        await session.execute(delete(Event).where(Event.id == edited.id))
        await session.execute(delete(Task).where(Task.id == edited_task.id))
        await session.commit()


@pytest.mark.parametrize("refused", ["get-actual-lessons", "get-exams", "get-homework"])
async def test_refused_calendar_module_is_unavailable_not_a_failure(wire, refused):
    # Live 2026-10-25: a parent account got a per-call 403 on the timetable and
    # the whole sync failed. A refused module is skipped; the others still sync.
    module, kind = {"get-actual-lessons": ("timetable", "lesson"), "get-exams": ("exams", "exam"),
                    "get-homework": ("homework", "homework")}[refused]
    wire.refuse = (refused,)
    result = await sm.fetch(config(), START, END)
    assert result.unavailable_modules == (module,)
    assert result.calendar_complete is False and result.messages_complete is True
    assert "schulmanager-" + kind + "-" not in result.calendar_complete_prefixes
    assert len(result.calendar_complete_prefixes) == 2
    blob = result.calendars[0].decode()
    assert ("schulmanager-" + kind + "-") not in blob and result.messages


async def test_refused_letters_keep_calendar_complete(wire):
    wire.refuse = ("get-letters",)
    result = await sm.fetch(config(), START, END)
    assert result.unavailable_modules == ("letters",)
    assert result.calendar_complete is True and result.messages_complete is False
    assert not result.messages


async def test_diagnose_continues_past_a_refused_module(wire, monkeypatch, capsys):
    from hmbi.sources.schulmanager import diagnose

    monkeypatch.setattr(diagnose, "stored_config", lambda user: config())
    wire.refuse = ("get-actual-lessons",)
    assert await diagnose.diagnose(2) == 0
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert records[-1] == {"stage": "snapshot", "event": "success", "unavailable_modules": ["timetable"],
                           "available_modules": ["exams", "homework", "letters"],
                           "module_errors": [], "module_notes": {}}
    assert any(r.get("event") == "module-unavailable" for r in records)
    assert any(r["stage"] == "call/exams/get-exams" for r in records)


async def test_refused_timetable_keeps_its_rows_and_reports_success(client, wire, monkeypatch):
    await client.put("/api/sources/schulmanager/config", json={
        "email": EMAIL, "password": PASSWORD, "timezone": "Europe/Berlin", "sync_enabled": True})
    monkeypatch.setattr(sources, "utcnow", lambda: START + timedelta(days=1))
    assert (await client.post("/api/sources/schulmanager/sync")).json()["ok"]
    async with get_session() as session:
        before = {e.uid for e in (await session.execute(
            select(Event).where(Event.uid.like("schulmanager-%")))).scalars().all()}
    wire.refuse = ("get-actual-lessons",)
    wire.data["exams"] = []
    summary = (await client.post("/api/sources/schulmanager/sync")).json()
    assert summary["ok"] and summary["unavailable_modules"] == ["timetable"]
    async with get_session() as session:
        after = {e.uid for e in (await session.execute(
            select(Event).where(Event.uid.like("schulmanager-%")))).scalars().all()}
    lessons = {u for u in before if u.startswith("schulmanager-lesson-")}
    assert lessons and lessons <= after  # refused module's rows are kept
    assert not {u for u in after if u.startswith("schulmanager-exam-")}  # available module still prunes
    view = next(v for v in (await client.get("/api/sources")).json()["sources"]
                if v["source"]["id"] == "schulmanager")
    assert view["unavailable_modules"] == ["timetable"] and view["last_sync_status"] == "ok"
    await client.delete("/api/sources/schulmanager/config")


async def test_disabled_homework_500_is_unavailable_without_retries(wire):
    # The operator confirmed homework is not enabled for this parent; the
    # vendor reports that as a per-call 500. Other 5xx remain service errors.
    wire.refuse = ("get-actual-lessons",)
    wire.broken = ("get-homework",)
    result = await sm.fetch(config(), START, END)
    assert result.unavailable_modules == ("timetable", "homework") and not result.module_errors
    calls = [c for r in wire.requests if r.url.path == "/api/calls" for c in json.loads(r.content)["requests"]]
    assert sum(c["endpointName"] == "get-homework" for c in calls) == 1
    assert sum(c["endpointName"] == "get-actual-lessons" for c in calls) == 1
    assert result.calendar_complete is False
    assert result.calendar_complete_prefixes == ("schulmanager-exam-",)
    assert result.messages_complete is True and result.messages


@pytest.mark.parametrize("endpoint,status,module", [
    ("get-homework", 503, "homework"), ("get-exams", 500, "exams"),
    ("get-actual-lessons", 500, "timetable"), ("get-letter-for-reading", 500, "letters"),
])
async def test_other_server_failures_remain_module_errors(wire, endpoint, status, module):
    wire.broken, wire.broken_status = (endpoint,), status
    result = await sm.fetch(config(), START, END)
    assert result.module_errors == (module,) and not result.unavailable_modules
    sent = [call for r in wire.requests if r.url.path == "/api/calls"
            for call in json.loads(r.content)["requests"]]
    assert sum(c["endpointName"] == endpoint for c in sent) == 1


async def test_disabled_homework_keeps_rows_and_sync_ok_in_view(client, wire, monkeypatch):
    await client.put("/api/sources/schulmanager/config", json={
        "email": EMAIL, "password": PASSWORD, "timezone": "Europe/Berlin", "sync_enabled": True})
    monkeypatch.setattr(sources, "utcnow", lambda: START + timedelta(days=1))
    assert (await client.post("/api/sources/schulmanager/sync")).json()["ok"]
    async with get_session() as session:
        before = len((await session.execute(select(Task))).scalars().all())
    wire.broken = ("get-homework",)
    summary = (await client.post("/api/sources/schulmanager/sync")).json()
    assert summary["ok"] and summary["unavailable_modules"] == ["homework"] and summary["module_errors"] == []
    async with get_session() as session:
        assert len((await session.execute(select(Task))).scalars().all()) == before >= 1
    view = next(v for v in (await client.get("/api/sources")).json()["sources"]
                if v["source"]["id"] == "schulmanager")
    assert view["unavailable_modules"] == ["homework"] and view["module_errors"] == []
    assert view["last_sync_status"] == "ok" and view["last_sync_error"] is None
    await client.delete("/api/sources/schulmanager/config")


@pytest.mark.parametrize("selected,expected_ids", [("", [100, 101]), ("101", [101])])
async def test_homework_request_matches_reference_for_linked_children(wire, selected, expected_ids):
    # Parent/account/association IDs must never substitute for the child's id.
    wire.data["login"]["user"].update(id=800, associatedParents=[
        {"id": 810, "student": {"id": 100, "classId": 700}},
        {"id": 811, "student": {"id": 101, "classId": 700}},
    ])
    await sm.fetch(config(student_id=selected), START, END)
    homework_calls = []
    for request in wire.requests:
        if request.url.path != "/api/calls":
            continue
        payload = json.loads(request.content)
        assert payload["bundleVersion"] == "42a2900d25"  # JSON body, not a header
        assert "bundleVersion" not in request.headers
        assert request.headers["content-type"] == "application/json"
        for call in payload["requests"]:
            if call["endpointName"] == "get-homework":
                homework_calls.append(call)
            elif call["endpointName"] in ("get-actual-lessons", "get-exams"):
                assert call["parameters"]["start"] == "2026-11-01"
                assert call["parameters"]["end"] == "2026-11-29"
    # No date range or full student object in the reference homework request.
    assert homework_calls == [{"moduleName": "classbook", "endpointName": "get-homework",
                               "parameters": {"student": {"id": sid}}} for sid in expected_ids]


async def test_call_argument_shapes_include_nested_types_and_retries(wire, caplog):
    caplog.set_level(logging.INFO)
    wire.unauthorized = 1
    records = []
    await sm.fetch(config(), START, END, diagnostic=records.append)
    sent_calls = [call for request in wire.requests if request.url.path == "/api/calls"
                  for call in json.loads(request.content)["requests"]]
    reported = [record for record in records if record["event"] == "request"]
    assert [record["stage"] for record in reported] == [
        "call/" + call["moduleName"] + "/" + call["endpointName"] for call in sent_calls]
    assert len([r for r in reported if r["stage"] == "call/schedules/get-actual-lessons"]) == 2
    homework = next(r for r in reported if r["stage"] == "call/classbook/get-homework")
    assert homework["argument_shape"] == {
        "type": "object", "unknown_keys": 0, "fields": {"student": {
            "type": "object", "unknown_keys": 0, "fields": {"id": {"type": "integer"}}}}}
    timetable = reported[0]["argument_shape"]["fields"]
    assert timetable["start"] == timetable["end"] == {"type": "string"}
    assert timetable["student"]["fields"]["classId"] == {"type": "integer"}
    detail = next(r for r in reported if r["stage"] == "call/letters/get-letter-for-reading")
    assert detail["argument_shape"] == {
        "type": "object", "unknown_keys": 0, "fields": {"letterId": {"type": "integer"}}}
    assert all(r["http_status"] is None and r["call_status"] is None for r in reported)
    output = json.dumps(reported) + caplog.text
    for private in (EMAIL, PASSWORD, "Synthetic", "Student", "synthetic-bearer-value", "2026-11-01"):
        assert private not in output


def test_argument_shape_hides_unknown_keys_values_and_bounds_nesting():
    from hmbi.sources.schulmanager.diagnostics import argument_shape

    described = argument_shape({"student": {"id": "private-id", PASSWORD: EMAIL},
                                "parameters": [None, False, 1.5, "private-text"]})
    assert described["fields"]["student"] == {
        "type": "object", "unknown_keys": 1, "fields": {"id": {"type": "string"}}}
    assert described["fields"]["parameters"]["items"] == [
        {"type": kind} for kind in ("null", "boolean", "number", "string")]
    assert not any(v in json.dumps(described) for v in (PASSWORD, EMAIL, "private-id", "private-text"))
    assert argument_shape(list(range(17)))["truncated"] is True
    nested = {}
    for _ in range(15):
        nested = {"student": nested}
    assert '"truncated": true' in json.dumps(argument_shape(nested))


async def test_batched_calls_report_each_argument_shape_and_preserve_status(wire):
    records = []
    trace = sm.Trace(records.append)
    context = sm.current.set(trace)
    try:
        async with sm.httpx.AsyncClient(timeout=httpx.Timeout(20), follow_redirects=False, trust_env=False) as http:
            api = sm.Client(http, EMAIL, PASSWORD)
            api.set_token(wire.data["login"]["jwt"])
            result = await api.calls([
                {"moduleName": "exams", "endpointName": "get-exams", "parameters": {}},
                {"moduleName": "classbook", "endpointName": "get-homework",
                 "parameters": {"student": {"id": 100}}},
            ])
    finally:
        sm.current.reset(context)
    assert result == [wire.data["exams"], wire.data["homework"]]
    requests = [r for r in records if r["event"] == "request"]
    assert [r["stage"] for r in requests] == ["call/exams/get-exams", "call/classbook/get-homework"]
    assert requests[0]["argument_shape"] == {"type": "object", "fields": {}, "unknown_keys": 0}
    response = next(r for r in records if r["event"] == "response")
    assert response["stage"] == "call/batch(exams/get-exams,classbook/get-homework)"
    assert response["http_status"] == 200
    assert records[-1]["stage"] == "call/classbook/get-homework"
    assert records[-1]["http_status"] == records[-1]["call_status"] == 200


async def test_diagnose_labels_available_refused_and_failed_modules(wire, monkeypatch, capsys):
    from hmbi.sources.schulmanager import diagnose

    monkeypatch.setattr(diagnose, "stored_config", lambda user: config())
    wire.refuse = ("get-actual-lessons", "get-letter-for-reading")
    wire.broken = ("get-homework",)
    assert await diagnose.diagnose(2) == 0
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert records[-1] == {"stage": "snapshot", "event": "success",
                           "available_modules": ["exams", "letters"],
                           "unavailable_modules": ["timetable", "homework"],
                           "module_errors": [], "module_notes": {"letters": "detail-refused"}}
    failure = next(r for r in records if r["event"] == "module-unavailable" and r.get("module") == "homework")
    assert failure["module"] == "homework"
    assert failure["http_status"] == 200 and failure["call_status"] == 500
    available = next(r for r in records if r["event"] == "module-available" and r.get("module") == "letters")
    assert available["note"] == "detail-refused"


def detail_calls(wire):
    return [call for request in wire.requests if request.url.path == "/api/calls"
            for call in json.loads(request.content)["requests"] if call["endpointName"] == "get-letter-for-reading"]


@pytest.mark.parametrize("nested", [False, True])
async def test_detail_refusal_keeps_list_and_stops_detail_attempts_per_fetch(wire, nested, caplog):
    caplog.set_level(logging.INFO)
    base = wire.data["letters"][0]
    wire.data["letters"] = [{**base, "id": 200 + i, "studentStatuses": [{"studentId": 100}]}
                            for i in range(12)]
    if nested:
        wire.data["details"]["200"] = {"status": 403, "data": PASSWORD}
    else:
        wire.refuse = ("get-letter-for-reading",)
    records = []
    result = await sm.fetch(config(), START, END, diagnostic=records.append)
    assert len(result.messages) == 12 and result.messages_complete
    assert not result.unavailable_modules and not result.module_errors
    assert len(detail_calls(wire)) == 1
    assert [m.id for m in result.messages] == [f"letter:{200+i}" for i in range(12)]
    for msg in result.messages:
        assert not msg.complete and not msg.ready and not msg.attachments
        assert [(p.id, p.text) for p in msg.parts] == [
            ("title", "Synthetic school notice"), ("list-only", "detail-refused")]
        assert msg.sent_at == datetime(2026, 11, 1, 8, tzinfo=UTC)
        assert msg.thread_id == msg.id
    refusal = next(r for r in records if r["event"] == "detail-refused")
    assert refusal["http_status"] == 200 and refusal["call_status"] == 403
    assert any(r.get("note") == "detail-refused" and r.get("module") == "letters" for r in records)
    assert not any(r["event"] == "module-unavailable" for r in records)
    assert all(v not in json.dumps(records) + caplog.text for v in (EMAIL, PASSWORD, "Synthetic school notice"))
    # Retry once on the next fetch; the permission decision is not global.
    again = await sm.fetch(config(), START, END)
    assert len(detail_calls(wire)) == 2
    assert [m.canonical() for m in again.messages] == [m.canonical() for m in result.messages]


async def test_list_only_created_date_child_filter_and_later_refusal(wire):
    # A detail refusal after one readable detail retains that detail, then falls
    # back for the current letter and skips any further detail attempts.
    wire.data["details"]["71"] = {"status": 403, "data": None}
    wire.data["letters"].extend([
        {"id": 72, "title": "Other child's letter", "createdAt": "2026-11-01T08:00:00Z",
         "studentStatuses": [{"studentId": 101}]},
        {"id": 73, "title": "Another synthetic letter", "createdAt": "2026-11-02T08:00:00Z",
         "studentStatuses": [{"studentId": 100}]},
    ])
    result = await sm.fetch(config(student_id="100"), START, END)
    assert [m.id for m in result.messages] == ["letter:70", "letter:71", "letter:73"]
    assert result.messages[0].ready
    assert all(not m.ready for m in result.messages[1:])
    assert result.messages[1].sent_at == datetime(2026, 11, 1, 8, tzinfo=UTC)  # createdAt fallback
    assert len(detail_calls(wire)) == 2


async def test_list_only_later_detail_reuses_identity_with_unchanged_vendor_timestamp(wire):
    wire.data["details"]["70"].pop("updatedAt")
    wire.refuse = ("get-letter-for-reading",)
    listed = (await sm.fetch(config(), START, END)).messages[0]
    wire.refuse = ()
    detailed = (await sm.fetch(config(), START, END)).messages[0]
    again = (await sm.fetch(config(), START, END)).messages[0]
    assert listed.id == detailed.id == again.id == "letter:70"
    assert listed.updated_at == detailed.updated_at
    assert listed.revision_order + 1 == detailed.revision_order
    assert listed.revision_token != detailed.revision_token
    assert detailed.canonical() == again.canonical()
    assert listed.ready is False and detailed.ready is True


@pytest.mark.parametrize("nested", [False, True])
async def test_detail_5xx_discards_even_successful_earlier_letter(wire, nested):
    if nested:
        wire.data["details"]["71"] = {"status": 503, "data": PASSWORD}
    else:
        wire.broken = ("get-letter-for-reading",)
    records = []
    result = await sm.fetch(config(), START, END, diagnostic=records.append)
    assert not result.messages and not result.messages_complete
    assert result.module_errors == ("letters",) and not result.unavailable_modules
    assert not any(r["event"] == "detail-refused" for r in records)
    assert len(detail_calls(wire)) == (2 if nested else 1)


async def test_invalid_list_metadata_does_not_return_partial_snapshot(wire):
    wire.refuse = ("get-letter-for-reading",)
    del wire.data["letters"][1]["title"]
    with pytest.raises(sm.FetchError) as error:
        await sm.fetch(config(), START, END)
    assert error.value.stage == "call/letters/get-letters/parse"


async def test_list_only_does_not_infer_body_or_attachments_and_empty_list_needs_no_detail(wire):
    wire.refuse = ("get-letter-for-reading",)
    wire.data["letters"][0].update(text=PASSWORD, attachments=[{"file": PASSWORD}])
    result = await sm.fetch(config(), START, END)
    assert PASSWORD not in json.dumps(result.messages[0].canonical())
    assert result.messages[0].attachments == ()
    assert {p.id for p in result.messages[0].parts} == {"title", "list-only"}
    wire.data["letters"] = []
    before = len(detail_calls(wire))
    result = await sm.fetch(config(), START, END)
    assert result.messages == () and result.messages_complete and not result.unavailable_modules
    assert len(detail_calls(wire)) == before


async def test_list_only_upgrade_is_durable_idempotent_and_5xx_keeps_head(client, wire, monkeypatch):
    # Exercise the real source config / message PK / AI guard rather than just
    # comparing adapter IDs. No provider is needed for a list-only message.
    calls = []
    async def effective(*args):
        return ("synthetic", "synthetic")
    async def extract(config, payload):
        calls.append(payload)
        return source_ai.Answer(proposals=[])
    monkeypatch.setattr(source_ai, "effective", effective)
    monkeypatch.setattr(source_ai, "extract", extract)
    monkeypatch.setattr(sources, "utcnow", lambda: START + timedelta(days=1))
    assert (await client.put("/api/sources/schulmanager/config", json={
        "email": EMAIL, "password": PASSWORD, "timezone": "Europe/Berlin",
        "sync_enabled": True, "ai_enabled": True})).status_code == 200
    async with get_session() as session:
        owner = (await session.execute(select(User).where(User.email == "test@example.com"))).scalar_one()
        sc = await sources.config_of(session, sources.get("schulmanager"), owner.id)
        cid = sc.id
    wire.data["letters"] = wire.data["letters"][:1]
    wire.data["details"]["70"].pop("updatedAt")
    wire.refuse = ("get-letter-for-reading",)
    assert (await client.post("/api/sources/schulmanager/sync")).json()["ok"]
    async with get_session() as session:
        heads = (await session.execute(select(SourceMessage).where(SourceMessage.config_id == cid))).scalars().all()
        assert len(heads) == 1
        listed = heads[0]
        listed_order = listed.revision_order
        assert listed.status == "review" and listed.error == "detail_refused"
        assert listed.payload["complete"] is False and calls == []
    view = next(v for v in (await client.get("/api/sources")).json()["sources"]
                if v["source"]["id"] == "schulmanager")
    assert view["ai_error"] == "detail_refused" and view["unavailable_modules"] == []
    # Identical list-only retries do not call the model or duplicate the head.
    assert (await client.post("/api/sources/schulmanager/sync")).json()["ok"]
    assert calls == []
    wire.refuse = ()
    assert (await client.post("/api/sources/schulmanager/sync")).json()["ok"]
    assert len(calls) == 1
    async with get_session() as session:
        rows = (await session.execute(select(SourceMessage).where(SourceMessage.config_id == cid))).scalars().all()
        assert len(rows) == 1 and rows[0].message_id == "letter:70"
        assert rows[0].revision_order == listed_order + 1
        assert rows[0].status == "ok" and rows[0].error is None
        before = (rows[0].revision_order, rows[0].revision_token, rows[0].input_hash, rows[0].payload)
    # Replay detail, then lose detail permission: neither regresses the head.
    assert (await client.post("/api/sources/schulmanager/sync")).json()["ok"]
    wire.refuse = ("get-letter-for-reading",)
    assert (await client.post("/api/sources/schulmanager/sync")).json()["ok"]
    wire.refuse, wire.broken = (), ("get-letter-for-reading",)
    summary = (await client.post("/api/sources/schulmanager/sync")).json()
    assert summary["ok"] and summary["module_errors"] == ["letters"]
    async with get_session() as session:
        row = await session.get(SourceMessage, (cid, "letter:70"))
        assert (row.revision_order, row.revision_token, row.input_hash, row.payload) == before
        assert row.status == "ok" and len(calls) == 1
    await client.delete("/api/sources/schulmanager/config")
