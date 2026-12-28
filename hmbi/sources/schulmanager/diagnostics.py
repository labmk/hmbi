"""Value-free diagnostics shared by sync and the operator's reader probe."""

import logging
from contextvars import ContextVar

logger = logging.getLogger(__name__)
current = ContextVar("schulmanager_diagnostic", default=None)

# Unknown keys can themselves contain private content. Only protocol vocabulary
# is printed; unrecognised keys are counted. Values are types/counts only.
KEYS = frozenset("""
salt jwt token user userDevice multipleAccounts requireTOTP requireTwoFactorEmailCode
untrustedNetwork error message status data results associatedParents associatedStudent
student id institutionId classId studentId lessons exams homeworks homework
date classHour number from until fromByDay untilByDay actualLesson originalLessons
subject subjectLabel room rooms teachers type comment event isCancelled isSubstitution
startClassHour endClassHour title text content task description attachments filename
contentType size sentDate createdAt updatedAt lastSentAgainDate studentStatuses
firstname lastname name abbreviation
""".split())
CONTENT_TYPES = frozenset({"application/json", "text/json", "text/html", "text/plain",
                           "application/javascript", "text/javascript"})
ARGUMENT_KEYS = KEYS | frozenset("""
start end action model parameters include association required attributes where
$in uiState offset letterId
""".split())


def argument_shape(value, depth=0):
    """Describe nested request arguments without values or string lengths.

    Student objects originate in the service response, so unknown keys must
    still be hidden: a key itself may contain private content. Bounds exceed
    known nested protocol arguments while limiting unexpected service-provided objects.
    """
    if isinstance(value, dict):
        known = sorted(ARGUMENT_KEYS.intersection(value))
        result = {"type": "object", "unknown_keys": len(value) - len(known)}
        if depth < 12:
            result["fields"] = {key: argument_shape(value[key], depth + 1) for key in known}
        else:
            result["truncated"] = True
        return result
    if isinstance(value, list):
        result = {"type": "array"}
        if depth < 12:
            result["items"] = [argument_shape(item, depth + 1) for item in value[:16]]
        if depth >= 12 or len(value) > 16:
            result["truncated"] = True
        return result
    kind = ("null" if value is None else "boolean" if isinstance(value, bool) else
            "integer" if isinstance(value, int) else "number" if isinstance(value, float) else
            "string" if isinstance(value, str) else "other")
    return {"type": kind}


def shape(value, depth=0):
    if isinstance(value, dict):
        known = sorted(KEYS.intersection(value))
        result = {"type": "object", "keys": known, "unknown_keys": len(value) - len(known)}
        if depth < 2:
            result["fields"] = {key: shape(value[key], depth + 1) for key in known}
        return result
    if isinstance(value, list):
        result = {"type": "array", "length": len(value)}
        if value and depth < 2:
            result["first"] = shape(value[0], depth + 1)
        return result
    if isinstance(value, str):
        return {"type": "string", "length": len(value)}
    if value is None:
        return {"type": "null"}
    return {"type": "boolean" if isinstance(value, bool) else "number"}


def safe_status(value):
    return value if type(value) is int and 100 <= value <= 599 else None


class Trace:
    def __init__(self, observer=None):
        self.observer = observer
        self.enter("config")

    def enter(self, stage, *, keep_response=False):
        if not keep_response:
            self.record = {"http_status": None, "call_status": None,
                           "content_type": None, "bytes": None, "shape": None}
        self.record["stage"] = stage

    def emit(self, event, reason=None):
        record = {**self.record, "event": event}
        if reason:
            record["reason"] = reason
        # No exception strings, URL, request payload or arbitrary header values.
        logger.log(logging.WARNING if event == "failure" else logging.INFO,
                   "schulmanager diagnostic %s", record)
        if self.observer:
            self.observer(record)

    def response(self, status, content_type, raw, *, truncated=False):
        import json

        kind = content_type.split(";", 1)[0].strip().lower()
        self.record.update(http_status=safe_status(status),
                           content_type=kind if kind in CONTENT_TYPES else "other",
                           bytes=len(raw))
        try:
            value = json.loads(raw) if not truncated else None
        except (ValueError, UnicodeError, RecursionError):
            self.record["shape"] = {"type": "non-json"}
        else:
            self.record["shape"] = shape(value) if not truncated else {"type": "truncated"}
        self.emit("response")

    def requests(self, names, requests):
        saved = self.record
        try:
            for name, request in zip(names, requests):
                self.enter(name)
                self.record["argument_shape"] = argument_shape(request.get("parameters", {}))
                self.emit("request")
        finally:
            self.record = saved

    def fail(self, error):
        reason = error.reason
        self.emit("failure", reason)
        error.stage = self.record["stage"]
        error.diagnostic = dict(self.record)
        context = f"stage={error.stage}; reason={reason}"
        if self.record["http_status"] is not None:
            context += f"; HTTP={self.record['http_status']}"
        if self.record["call_status"] is not None:
            context += f"; call={self.record['call_status']}"
        error.args = (f"{error.args[0]} [{context}]",)
        return error


def stage(name, *, keep_response=False):
    trace = current.get()
    if trace:
        trace.enter(name, keep_response=keep_response)


def parsed(value):
    trace = current.get()
    if trace:
        trace.record["shape"] = shape(value)
        trace.emit("parsed")
