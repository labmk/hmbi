"""Bounded source envelope. Only canonical text and attachment metadata are durable.

Adapters supply monotone revision_order and complete extraction, never model-selected scope.
Offsets are Python Unicode character offsets in Part.text, including attachment text parts.
"""
import hashlib
import json
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from hmbi.timeutil import valid_zone

MAX_TEXT = 15000


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class Scope(Frozen):
    person_id: int
    source_id: str = Field(min_length=1, max_length=100)
    config_id: int


class Part(Frozen):
    id: str = Field(min_length=1, max_length=255)
    text: str = Field(max_length=MAX_TEXT)


class Attachment(Frozen):
    id: str = Field(min_length=1, max_length=255)
    filename: str = Field(max_length=255)
    content_type: str = Field(max_length=100)
    size: int = Field(ge=0, le=20 * 1024 * 1024)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    data: bytes | None = Field(default=None, exclude=True, repr=False)
    # An adapter may use the existing ingest readers, but must report truncation.
    text: str = Field(default="", max_length=MAX_TEXT)
    extraction_status: Literal["complete", "unsupported", "incomplete"] = "unsupported"

    @model_validator(mode="after")
    def check_bytes(self):
        if self.data is not None and (len(self.data) != self.size or
                hashlib.sha256(self.data).hexdigest() != self.sha256):
            raise ValueError("attachment size/hash mismatch")
        return self


class Message(Frozen):
    id: str = Field(min_length=1, max_length=255)
    revision_token: str = Field(min_length=1, max_length=255)
    revision_order: int = Field(ge=0)
    sent_at: datetime
    updated_at: datetime
    timezone: str = Field(max_length=50)
    thread_id: str | None = Field(default=None, max_length=255)
    reply_to_id: str | None = Field(default=None, max_length=255)
    source_event_refs: tuple[str, ...] = Field(default=(), max_length=50)
    parts: tuple[Part, ...] = Field(default=(), max_length=20)
    attachments: tuple[Attachment, ...] = Field(default=(), max_length=10)
    complete: bool = True

    @field_validator("sent_at", "updated_at")
    @classmethod
    def aware(cls, value):
        if value.utcoffset() is None:
            raise ValueError("message timestamp needs an offset")
        return value

    @field_validator("timezone")
    @classmethod
    def zone(cls, value):
        if not valid_zone(value):
            raise ValueError("unknown time zone")
        return value

    @model_validator(mode="after")
    def bounded(self):
        if len({p.id for p in self.parts}) != len(self.parts) or len({a.id for a in self.attachments}) != len(self.attachments):
            raise ValueError("duplicate part/attachment id")
        if any(p.id.startswith("attachment:") for p in self.parts):
            raise ValueError("reserved attachment part id")
        if sum(a.size for a in self.attachments) > 40 * 1024 * 1024:
            raise ValueError("message attachments exceed limit")
        if sum(len(p.text) for p in self.parts) + sum(len(a.text) for a in self.attachments) > MAX_TEXT:
            raise ValueError("message text exceeds limit; paginate instead of truncating")
        if any(len(r) > 500 or not r for r in self.source_event_refs):
            raise ValueError("invalid event reference")
        return self

    def canonical(self) -> dict:
        out = self.model_dump(mode="json")  # Attachment.data is always excluded
        out["parts"] += [{"id": "attachment:" + a.id, "text": a.text}
                         for a in self.attachments if a.text]
        for a in out["attachments"]:
            a.pop("text", None)
        for p in out["parts"]:
            p["sha256"] = hashlib.sha256(p["text"].encode()).hexdigest()
        return out

    @property
    def ready(self) -> bool:
        return self.complete and all(a.extraction_status == "complete" for a in self.attachments)


def revision_digest(payload: dict) -> str:
    """The hash that decides whether a revision changed: its content, not how it is shown.

    canonical() renders sent_at/updated_at in the configured zone and names that zone. Both are
    presentation: hmbi ran a while with TZ=UTC, and 24 unchanged Schulmanager letters at the same
    revision_order then hashed differently and were flagged revision_conflict (hmbi#126). The
    instants are hashed in UTC and the zone is left out; the stored payload keeps both."""
    out = {k: v for k, v in payload.items() if k not in ("timezone", "_review")}
    for key in ("sent_at", "updated_at"):
        if isinstance(out.get(key), str):
            out[key] = datetime.fromisoformat(out[key]).astimezone(timezone.utc).isoformat()
    return hashlib.sha256(json.dumps(out, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


class MixedResult(Frozen):
    scope: Scope
    calendars: tuple[bytes, ...] = ()
    calendar_complete: bool = True
    # With an incomplete combined calendar, prune only these complete modules'
    # stable UID namespaces. Other source/config scopes remain owned by runner.
    calendar_complete_prefixes: tuple[Annotated[str, Field(min_length=1, max_length=128)], ...] = Field(default=(), max_length=16)
    unavailable_modules: tuple[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")], ...] = Field(default=(), max_length=16)
    # Modules the service failed on (per-call 5xx) this sync; rows kept.
    module_errors: tuple[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")], ...] = Field(default=(), max_length=16)
    messages: tuple[Message, ...] = Field(default=(), max_length=100)
    messages_complete: bool = True

    @model_validator(mode="after")
    def unique_messages(self):
        if len({m.id for m in self.messages}) != len(self.messages):
            raise ValueError("one revision per message per batch")
        return self


def normalize(value: list[bytes] | MixedResult, scope: Scope) -> MixedResult:
    if isinstance(value, list) and all(isinstance(b, bytes) for b in value):
        return MixedResult(scope=scope, calendars=tuple(value))
    if not isinstance(value, MixedResult) or value.scope != scope:
        raise ValueError("invalid source envelope/scope")
    return value
