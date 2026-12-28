"""Unofficial Schulmanager reader. See THIRD-PARTY.md.

Protocol knowledge adapted from rwunsch/schulmanager-online-hass. This is
an independent implementation: no HA runtime or upstream diagnostic logging.
Each available module must finish before the runner sees its snapshot.
Per-call access refusals preserve that module's previously imported data.
"""

import asyncio
import base64
import hashlib
import json
import re
import time
from datetime import date, datetime, time as wall_time, timezone
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup
from icalendar import Calendar, Event, Todo

from hmbi.config import settings
from hmbi.ical import MAX_ICS_BYTES
from hmbi.seal import unseal
from hmbi.sources import SourceError
from hmbi.sources.mixed import Message, MixedResult, Part, Scope
from hmbi.timeutil import valid_zone
from .diagnostics import CONTENT_TYPES, Trace, current, parsed, safe_status, stage

BASE = "https://login.schulmanager-online.de"
BAD_CREDENTIALS = "Schulmanager: login rejected; check the parent credentials."
SERVICE_CHANGED = "Schulmanager: service response changed or access is unavailable; verify the account."
NETWORK = "Schulmanager: network request failed; try again later."
MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 1500
MAX_MESSAGES = 100
# The webyouth reference confirms this field is telemetry, not negotiation.
# Use its documented literal; do not make a working API depend on SPA scraping.
BUNDLE_VERSION = "42a2900d25"
READ_CALLS = {
    ("schedules", "get-actual-lessons"), ("exams", "get-exams"),
    ("classbook", "get-homework"), (None, "user-can-get-notifications"),
    ("letters", "get-letters"), ("letters", "get-letter-for-reading"),
}


LETTER_DATES = ("sentDate", "date", "createdAt", "updatedAt", "lastSentAgainDate")


class ModuleUnavailable(Exception):
    """A per-result access refusal, never an HTTP/login/transport failure."""


class ModuleFailed(Exception):
    """A per-result 5xx: the service failed on one module, the rest answered."""

    def __init__(self, status):
        self.status = status
        super().__init__()


class FetchError(SourceError):
    # A failed fetch returns no envelope and never reaches apply/pruning.
    calendar_complete = False

    def __init__(self, message, reason="schema"):
        super().__init__(message)
        self.reason = reason


def changed(reason="schema"):
    raise FetchError(SERVICE_CHANGED, reason) from None


def mapping(value):
    if not isinstance(value, dict):
        changed("expected-object")
    return value


def rows(value):
    if not isinstance(value, list):
        changed("expected-array")
    if len(value) > MAX_ROWS:
        changed("too-many-rows")
    return [mapping(v) for v in value]


def collection(value, key):
    # The reference accepts both direct data lists and named collections.
    return rows(value[key] if isinstance(value, dict) and key in value else value)


def native_id(value):
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]{1,18}", str(value)):
        changed("invalid-id")
    return str(value)


def label(value):
    if isinstance(value, dict):
        value = value.get("name") or value.get("abbreviation") or ""
    if not isinstance(value, str):
        changed("invalid-label")
    return value


def text(value):
    if not isinstance(value, str):
        changed("invalid-text")
    return BeautifulSoup(value, "html.parser").get_text("\n", strip=True)


def instant(value, zone):
    if not isinstance(value, str):
        changed("invalid-instant")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=zone)
    return dt.astimezone(zone)


def on_day(day, clock, zone):
    return datetime.combine(date.fromisoformat(day), wall_time.fromisoformat(clock), zone)


def hour_time(hour, field, day):
    overrides = hour.get(field + "ByDay")
    weekday = date.fromisoformat(day).isoweekday() % 7
    if overrides is not None:
        if not isinstance(overrides, list) or len(overrides) != 7:
            changed("invalid-hour-overrides")
        if overrides[weekday]:
            return overrides[weekday]
    return hour[field]


class Client:
    """Tokens exist for one fetch only. Renewal is a fresh salted login.

    Fixed origin, no redirects or credentials in URLs. The bundleVersion field
    follows the documented telemetry convention without fetching frontend code.
    """

    def __init__(self, http, email, password, institution=None, user_id=None):
        self.http, self.email, self.password = http, email, password
        self.institution = int(native_id(institution)) if institution else None
        self.user_id = int(native_id(user_id)) if user_id else None
        self.token = None
        self.expires = 0
        self.user = {}

    def set_token(self, token):
        if not isinstance(token, str) or not token or len(token) > 16000:
            changed("missing-or-invalid-token")
        # JWT claims are a scheduling hint only, never an authorization decision.
        # Opaque tokens are accepted, but renewed on the next fetch or one 401.
        self.token, self.expires = token, float("inf")
        pieces = token.split(".")
        if len(pieces) == 3:
            claims = mapping(json.loads(base64.urlsafe_b64decode(pieces[1] + "=" * (-len(pieces[1]) % 4))))
            exp = claims.get("exp")
            if type(exp) not in (int, float) or not 0 < exp < 10**12:
                changed("invalid-token-expiry")
            self.expires = time.monotonic() + max(0, exp - time.time() - 300)

    async def request(self, method, path, payload=None, *, authorized=False):
        headers = {"Accept": "application/json"}
        if authorized:
            headers["Authorization"] = "Bearer " + self.token
        trace = current.get()
        async with self.http.stream(method, BASE + path, json=payload, headers=headers) as response:
            body = bytearray()
            # Set the status before streaming, so a body read timeout retains it.
            if trace:
                kind = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                trace.record.update(http_status=response.status_code, bytes=0,
                                    content_type=kind if kind in CONTENT_TYPES else "other")
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if trace:
                    trace.record["bytes"] = len(body)
                if len(body) > MAX_BYTES:
                    if trace:
                        trace.response(response.status_code, response.headers.get("content-type", ""),
                                       body, truncated=True)
                    changed("response-too-large")
            status = response.status_code
            if trace:
                trace.response(status, response.headers.get("content-type", ""), body)
            # Rotation is an ordinary response header, never a cookie or log field.
            rotated = response.headers.get("x-new-bearer-token")
            if authorized and status == 200 and rotated:
                saved = dict(trace.record) if trace else None
                stage("token/rotation", keep_response=True)
                self.set_token(rotated)
                if trace:
                    trace.emit("token-rotated")
                    trace.record = saved
        if status == 429 or status >= 500:
            raise FetchError(NETWORK, "rate-limit" if status == 429 else "server-error")
        return status, bytes(body)

    def check_status(self, status, *, login=False):
        if status == 401 and login:
            raise FetchError(BAD_CREDENTIALS, "login-rejected")
        if status != 200:
            changed("http-status" if login else "status")

    def check_module_status(self, status):
        # Only a per-call 403 means "this account may not use the module" (a
        # school can switch the timetable off for parents: hmbi 1.22.2, live).
        # A per-call 401 or anything else is still a failed sync.
        if status == 403:
            raise ModuleUnavailable()
        # Keep per-call server failures separate from transport failures. The
        # fetch loop handles the observed disabled-homework 500 specifically;
        # other 5xx remain module service errors and preserve previous rows.
        if isinstance(status, int) and 500 <= status <= 599:
            raise ModuleFailed(status)
        self.check_status(status)

    async def login(self):
        common = {"emailOrUsername": self.email, "mobileApp": False}
        if self.institution is not None:
            common["institutionId"] = self.institution
        if self.user_id is not None:
            common["userId"] = self.user_id
        # Schulmanager dropped /api/get-salt and the client-side PBKDF2 hash (2026-12-06: get-salt
        # answers 404, the site's bundle posts only the password). The password goes over TLS as
        # their own login form sends it.
        stage("login/session")
        status, raw = await self.request("POST", "/api/login",
                                         {**common, "password": self.password})
        if status == 403:
            try:
                denial = json.loads(raw)
            except ValueError:
                denial = None
            if isinstance(denial, dict) and (denial.get("untrustedNetwork") is True or
                    isinstance(denial.get("error"), dict) and denial["error"].get("untrustedNetwork") is True):
                raise FetchError("Schulmanager: the service rejected this network; verify account access.",
                                 "untrusted-network")
        self.check_status(status, login=True)
        data = mapping(json.loads(raw))
        if data.get("multipleAccounts"):
            raise FetchError("Schulmanager: select a school/account ID in Connected services.", "multiple-accounts")
        if data.get("requireTOTP") is True or data.get("requireTwoFactorEmailCode") is True:
            raise FetchError("Schulmanager: interactive two-factor login is required; unattended sync is unavailable.",
                             "two-factor-required")
        stage("token/login", keep_response=True)
        self.set_token(data.get("jwt") or data.get("token"))
        stage("login/user", keep_response=True)
        self.user = mapping(data.get("user"))
        parsed(self.user)
        if self.institution is None and self.user.get("institutionId") is not None:
            self.institution = int(native_id(self.user["institutionId"]))

    async def version(self):
        stage("bundle")
        trace = current.get()
        if trace:
            trace.emit("telemetry")
        return BUNDLE_VERSION

    async def calls(self, requests):
        # Keep the probe and adapter confined to the documented read surface.
        if not requests or any((r.get("moduleName"), r.get("endpointName")) not in READ_CALLS for r in requests):
            changed("unsupported-call")
        if not self.token or time.monotonic() >= self.expires:
            await self.login()
        payload = {"bundleVersion": await self.version(), "requests": requests}
        names = ["call/" + (r["moduleName"] or "main") + "/" + r["endpointName"] for r in requests]
        batch_stage = names[0] if len(names) == 1 else "call/batch(" + ",".join(n[5:] for n in names) + ")"

        async def send():
            stage(batch_stage)
            trace = current.get()
            if trace:
                trace.requests(names, requests)
            return await self.request("POST", "/api/calls", payload, authorized=True)

        status, raw = await send()
        if status == 401:
            await self.login()
            status, raw = await send()
            if status == 401:
                raise FetchError(BAD_CREDENTIALS, "unauthorized-after-relogin")
        self.check_status(status)
        result = rows(mapping(json.loads(raw)).get("results"))
        if len(result) != len(requests):
            changed("result-count")
        output = []
        aliases = {"get-actual-lessons": "lessons", "get-exams": "exams", "get-homework": "homeworks"}
        for request, item, name in zip(requests, result, names):
            stage(name, keep_response=True)
            trace = current.get()
            if trace:
                trace.record["call_status"] = safe_status(item.get("status"))
            parsed(item)
            self.check_module_status(item.get("status"))
            key = "data" if "data" in item else aliases.get(request["endpointName"])
            if key not in item:
                changed("missing-call-data")
            output.append(item[key])
        return output

    async def call(self, module, endpoint, parameters=None):
        return (await self.calls([{"moduleName": module, "endpointName": endpoint,
                                  "parameters": parameters or {}}]))[0]

    def students(self, selected):
        stage("login/students", keep_response=True)
        parsed(self.user)
        students = {}
        for parent in rows(self.user.get("associatedParents", [])):
            student = mapping(parent.get("student"))
            students[native_id(student.get("id"))] = student
        if not students:
            changed("no-linked-students")  # parent login required, no silent empty snapshot
        if selected:
            sid = native_id(selected)
            if sid not in students:
                raise FetchError("Schulmanager: selected student is unavailable for this parent account.")
            return [students[sid]]
        return list(students.values())


def uid(kind, student, key):
    return f"schulmanager-{kind}-{student}-{key}@hmbi.local"


def add_event(calendar, key, title, start, end, *, notes="", location="", cancelled=False):
    if not title or end <= start:
        changed("invalid-event-range-or-title")
    event = Event()
    for field, value in (("uid", key), ("summary", title), ("dtstart", start), ("dtend", end),
                         ("description", notes), ("location", location)):
        event.add(field, value)
    event.add("status", "CANCELLED" if cancelled else "CONFIRMED")
    calendar.add_component(event)


def lessons(calendar, values, student, zone):
    stage("call/schedules/get-actual-lessons/parse", keep_response=True)
    parsed(values)
    groups = {}
    for lesson in collection(values, "lessons"):
        for flag in ("isCancelled", "isSubstitution"):
            if flag in lesson and not isinstance(lesson[flag], bool):
                changed("invalid-lesson-flag")
        hour = mapping(lesson.get("classHour"))
        day = date.fromisoformat(lesson["date"]).isoformat()
        # Slot identity survives substitutions and cancellation replacement rows.
        slot = native_id(hour["id"]) if hour.get("id") is not None else hashlib.sha256(
            str(hour.get("number") or hour["from"]).encode()).hexdigest()[:20]
        groups.setdefault((day, slot), []).append(lesson)
    for (day, slot), group in groups.items():
        active = [v for v in group if v.get("type") != "cancelledLesson" and not v.get("isCancelled")]
        if len(active) > 1:
            changed("ambiguous-lesson-slot")  # do not discard parallel/replacement rows
        lesson = (active or group)[0]
        originals = rows(lesson.get("originalLessons", []))
        actual = mapping(lesson.get("actualLesson") or (originals[0] if originals else {}))
        hour = mapping(lesson["classHour"])
        event = mapping(lesson["event"]) if lesson.get("event") else None
        title = text(event["text"]) if event else label(actual.get("subjectLabel") or actual.get("subject") or "Lesson")
        substitution = lesson.get("type") == "substitution" or lesson.get("isSubstitution") or bool(originals and active)
        if not actual and event is None:
            changed("missing-lesson-content")
        rooms = rows((event or actual).get("rooms", []))
        room = ", ".join(label(r) for r in rooms) if rooms else label(actual.get("room") or "")
        add_event(calendar, uid("lesson", student, day + "-" + slot),
                  title + (" (Substitution)" if substitution else ""),
                  on_day(day, hour_time(hour, "from", day), zone),
                  on_day(day, hour_time(hour, "until", day), zone),
                  notes=text(lesson.get("comment") or (event or actual).get("comment") or ""), location=room,
                  cancelled=not active)


def exams(calendar, values, student, zone):
    stage("call/exams/get-exams/parse", keep_response=True)
    parsed(values)
    for exam in collection(values, "exams"):
        day = exam["date"]
        start_hour = mapping(exam.get("startClassHour"))
        end_hour = mapping(exam.get("endClassHour") or start_hour)
        add_event(calendar, uid("exam", student, native_id(exam.get("id"))),
                  label(exam.get("subject") or "Exam") + " - " + label(exam.get("type") or "Exam"),
                  on_day(day, hour_time(start_hour, "from", day), zone),
                  on_day(day, hour_time(end_hour, "until", day), zone),
                  notes=text(exam.get("comment") or ""))


def homework(calendar, values, student, zone):
    stage("call/classbook/get-homework/parse", keep_response=True)
    parsed(values)
    for item in collection(values, "homeworks"):
        assignment = mapping(item.get("homework"))
        todo = Todo()
        todo.add("uid", uid("homework", student, native_id(assignment.get("id"))))
        todo.add("summary", label(assignment.get("subject") or "Homework") + ": " +
                 text(assignment.get("title") or assignment["task"]))
        # Due on this local date: no invented teaching hour/deadline.
        todo.add("due", on_day(item["date"], "00:00:00", zone))
        todo.add("description", text(assignment.get("description") or ""))
        todo.add("status", "NEEDS-ACTION")
        calendar.add_component(todo)


def letter_message(detail, zone, *, list_only=False):
    stage("call/letters/get-letters/parse" if list_only else "call/letters/get-letter-for-reading/parse", keep_response=True)
    parsed(detail)
    detail = mapping(detail)
    key = native_id(detail.get("id"))
    sent = instant(detail.get("sentDate") or detail.get("date") or detail.get("createdAt"), zone)
    updated = max([sent] + [instant(detail[k], zone) for k in ("updatedAt", "lastSentAgainDate")
                            if detail.get(k)])
    parts = [Part(id="title", text=text(detail["title"]))]
    if list_only:
        # A fixed machine-readable marker, not invented body/attachment content.
        parts.append(Part(id="list-only", text="detail-refused"))
    else:
        parts.append(Part(id="body", text=text(detail.get("text") if "text" in detail else detail["content"])))
    attachments = [] if list_only else rows(detail.get("attachments", []))
    if len(attachments) > 10:
        changed("too-many-attachments")
    # The reference exposes no byte digest/size for attachments. Do not invent a
    # SHA256 of unseen bytes to satisfy Attachment. Retain only safe metadata as
    # a canonical part and block AI for the whole letter until extraction exists.
    if attachments:
        metadata = []
        for a in attachments:
            filename, kind, size = label(a.get("filename") or ""), label(a.get("contentType") or ""), a.get("size")
            if len(filename) > 255 or len(kind) > 100 or (size is not None and
                    (type(size) is not int or not 0 <= size <= 20 * 1024 * 1024)):
                changed("invalid-attachment-metadata")
            metadata.append({"id": native_id(a.get("id")), "filename": filename,
                             "content_type": kind, "size": size})
        if len({a["id"] for a in metadata}) != len(metadata):
            changed("duplicate-attachments")
        if sum(a["size"] or 0 for a in metadata) > 40 * 1024 * 1024:
            changed("attachment-size-limit")
        parts.append(Part(id="attachment-metadata", text=json.dumps(metadata, sort_keys=True)))
    canonical = json.dumps([p.model_dump() for p in parts], sort_keys=True, ensure_ascii=False)
    # Detail keeps the existing timestamp-based order. Reserve the immediately
    # preceding slot for list metadata so permission recovery at an unchanged
    # vendor timestamp upgrades the same native id without a revision conflict.
    # A later refusal at that timestamp cannot replace already imported detail.
    order = int(updated.astimezone(timezone.utc).timestamp() * 1000000) - int(list_only)
    return Message(id="letter:" + key, revision_token=hashlib.sha256(canonical.encode()).hexdigest(),
                   revision_order=order,
                   sent_at=sent, updated_at=updated, timezone=zone.key,
                   thread_id="letter:" + key, parts=tuple(parts), complete=not list_only and not attachments)


async def letter_detail(api, key, students):
    # Operator accepted the school's possible read receipt. Never confirm or
    # submit answers: those are separate web-client actions, not this read.
    detail = await api.call("letters", "get-letter-for-reading", {"letterId": key})
    stage("call/letters/get-letter-for-reading/parse", keep_response=True)
    parsed(detail)
    if isinstance(detail, dict) and "status" in detail and "data" in detail:
        trace = current.get()
        if trace:
            trace.record["call_status"] = safe_status(detail["status"])
        api.check_module_status(detail["status"])
        detail = detail["data"]
    if native_id(mapping(detail).get("id")) != str(key):
        changed("letter-id-mismatch")
    return detail


async def fetch_letters(api, students, zone):
    # The notification capability call is unrelated to letter content and its
    # result was unused. Fetch letters independently of that module's access.
    data = await api.call("letters", "get-letters")
    stage("call/letters/get-letters/parse", keep_response=True)
    parsed(data)
    messages = []
    letters = []
    page = rows(data)
    while True:
        # get-letters uses 15 rows + a lookahead row. Keep paging so a
        # complete envelope never silently drops the older letters.
        if len(page) > 16:
            changed("letter-page-too-large")
        more = len(page) == 16
        letters.extend(page[:15] if more else page)
        if len(letters) > MAX_MESSAGES:
            changed("message-limit")
        if not more:
            break
        page = await api.call("letters", "get-letters", {"offset": len(letters)})
        stage("call/letters/get-letters/parse", keep_response=True)
        parsed(page)
        page = rows(page)
    if len({native_id(item.get("id")) for item in letters}) != len(letters):
        changed("duplicate-letters")
    detail_refused = False
    for item in letters:
        statuses = item.get("studentStatuses")
        if statuses is not None and not any(
                native_id(v.get("studentId")) in {native_id(s["id"]) for s in students}
                for v in rows(statuses)):
            continue
        key = int(native_id(item.get("id")))
        if not detail_refused:
            try:
                detail = await letter_detail(api, key, students)
            except ModuleUnavailable:
                # Permission decision lasts only for this fetch. A subsequent
                # sync probes detail again, allowing changed permissions.
                detail_refused = True
                trace = current.get()
                if trace:
                    trace.emit("detail-refused", "detail-refused")
            else:
                # The detail call answers id, title, text and attachments but no
                # dates (live shape, 2026-11-06); the list row carries them.
                dates = {k: item[k] for k in LETTER_DATES if item.get(k)}
                messages.append(letter_message({**dates, **detail}, zone))
                continue
        messages.append(letter_message(item, zone, list_only=True))
    return messages, detail_refused


def module_result(module, available, event=None, *, note=None):
    trace = current.get()
    if trace:
        # Keep the call's stage/status/shape on refusal. No student IDs or text.
        trace.record["module"] = module
        if note:
            trace.record["note"] = note
        trace.emit(event or ("module-available" if available else "module-unavailable"),
                   None if available else ("module-error" if event else "module-refused"))
        trace.record.pop("module", None)
        trace.record.pop("note", None)


async def _fetch(sc, start, end):
    st = sc.settings or {}
    email, password = unseal(st.get("email")), unseal(st.get("password"))
    if not email or not password:
        raise FetchError(BAD_CREDENTIALS, "missing-credentials")
    name = st.get("timezone") or settings.tz
    if not valid_zone(name):
        raise FetchError("Schulmanager: enter a valid IANA time zone in Connected services.")
    zone = ZoneInfo(name)
    begin, finish = start.astimezone(zone).date(), end.astimezone(zone).date()
    calendar = Calendar()
    calendar.add("prodid", "-//HMbi//Schulmanager//EN")
    calendar.add("version", "2.0")
    messages, unavailable, failed, complete_prefixes = [], [], [], []
    async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=10), follow_redirects=False,
                                 trust_env=False) as http:
        api = Client(http, email, password, st.get("institution_id"), st.get("user_id"))
        await api.login()
        students = api.students(st.get("student_id"))
        modules = (("timetable", "schedules", "get-actual-lessons", "lesson", lessons),
                   ("exams", "exams", "get-exams", "exam", exams),
                   ("homework", "classbook", "get-homework", "homework", homework))
        for module, service, endpoint, kind, convert in modules:
            # Discard the entire module buffer if any selected child is refused.
            # No rows from an incomplete module reach upsert or deletion.
            buffer = Calendar()
            try:
                for student in students:
                    params = {"student": student, "start": begin.isoformat(), "end": finish.isoformat()}
                    if module == "homework":
                        # HA api.py get_homework takes only the linked child's
                        # id; no parent/account id, full student or date range.
                        params = {"student": {"id": student["id"]}}
                    values = await api.call(service, endpoint, params)
                    convert(buffer, values, native_id(student["id"]), zone)
            except ModuleUnavailable:
                unavailable.append(module)
                module_result(module, False)
                continue
            except ModuleFailed as error:
                # The operator confirmed this account's homework is disabled;
                # the vendor signals it with a per-call 500, not 403. Limit
                # that compatibility rule to this endpoint/status. Other 5xx
                # remain service errors. Only the normal sync tries again.
                if module == "homework" and error.status == 500:
                    unavailable.append(module)
                    module_result(module, False)
                else:
                    failed.append(module)
                    module_result(module, False, "module-failed")
                continue
            calendar.subcomponents.extend(buffer.subcomponents)
            complete_prefixes.append("schulmanager-" + kind + "-")
            module_result(module, True)
        try:
            messages, detail_refused = await fetch_letters(api, students, zone)
        except ModuleUnavailable:
            unavailable.append("letters")
            module_result("letters", False)
        except ModuleFailed:
            failed.append("letters")
            module_result("letters", False, "module-failed")
        else:
            module_result("letters", True, note="detail-refused" if detail_refused else None)
    stage("snapshot")
    if len(calendar.subcomponents) > MAX_ROWS:
        changed("too-many-calendar-items")
    blob = calendar.to_ical()
    if len(blob) > MAX_ICS_BYTES:
        changed("calendar-too-large")
    return MixedResult(scope=Scope(person_id=sc.owner_id, source_id="schulmanager", config_id=sc.id),
                       calendars=(blob,), calendar_complete=not any(m in unavailable + failed for m in ("timetable", "exams", "homework")),
                       calendar_complete_prefixes=tuple(complete_prefixes),
                       unavailable_modules=tuple(unavailable), module_errors=tuple(failed),
                       messages=tuple(messages), messages_complete="letters" not in unavailable + failed)


async def fetch(sc, start, end, *, diagnostic=None):
    trace = Trace(diagnostic)
    context = current.set(trace)
    try:
        async with asyncio.timeout(120):
            return await _fetch(sc, start, end)
    except FetchError as error:
        raise trace.fail(error) from None
    except (httpx.RequestError, TimeoutError):
        raise trace.fail(FetchError(NETWORK, "transport-or-timeout")) from None
    except Exception as error:
        # Exception messages and tracebacks can echo private body/request values.
        # Fixed reason codes retain the distinction without exporting those values.
        reason = "invalid-json" if isinstance(error, json.JSONDecodeError) else (
            "invalid-encoding" if isinstance(error, UnicodeError) else (
            "missing-field" if isinstance(error, KeyError) else (
            "invalid-value" if isinstance(error, ValueError) else (
            "invalid-type" if isinstance(error, TypeError) else "parse-or-validation"))))
        raise trace.fail(FetchError(SERVICE_CHANGED, reason)) from None
    finally:
        current.reset(context)
