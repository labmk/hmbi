"""Database models for hmbi."""

from datetime import datetime, timezone
from enum import Enum as PyEnum
from typing import Optional
from sqlalchemy import (
    Column, Integer, String, Text, Boolean, ForeignKey, LargeBinary,
    Enum, Index, UniqueConstraint, CheckConstraint
)
from sqlalchemy.orm import relationship, declarative_base
from sqlalchemy.dialects.sqlite import JSON

from hmbi.timeutil import UTCDateTime, utcnow


def mark_edited(row) -> None:
    """A person changed this event or task: no source sync overwrites it again."""
    row.human_edited, row.human_edited_at = True, utcnow()


def _default_tz() -> str:
    """The deployment's zone (TZ), never one written here (hmkit blocks/oss.md)."""
    from hmbi.config import settings
    return settings.tz

Base = declarative_base()


class SourceType(PyEnum):
    """Source of the schedule item."""
    UI = "ui"
    TELEGRAM = "telegram"
    ICAL = "ical"
    CALDAV = "caldav"
    LOCAL_FOLDER = "local_folder"
    # A built-in source plugin other than CalDAV (hmbi/sources): which one is
    # `source_ref`, "<source id>:<config id>". Stored as the member NAME in a
    # VARCHAR(12) with no CHECK, so adding it needs no migration.
    SOURCE = "source"


class AppState(Base):
    """Singleton application state (id is always 1)."""
    __tablename__ = "app_state"

    id = Column(Integer, primary_key=True)
    # Next getUpdates offset. Saved in the same transaction as the jobs the
    # updates became, so a restart neither drops a message nor repeats one.
    telegram_offset = Column(Integer, nullable=False, default=0, server_default="0")
    updated_at = Column(
        UTCDateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    def __repr__(self):
        return f"<AppState(id={self.id})>"


class User(Base):
    """Application user: one row per HMC person (hmbi/auth.py `for_person`), because every
    event, task, reminder and source is keyed by `users.id`. HMC decides who may open hmbi and at
    which level; the row only carries what hmbi itself keeps about the person."""
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    # The HMC handle a row was made from (or, for an account older than 2.0.0, the name it was
    # made with). Unique case-insensitively (migrations._m6_governed's index is COLLATE NOCASE).
    username = Column(String(32), nullable=False, unique=True, index=True)
    # HMC's email for the person, when it has one (app/state people), else whatever the account
    # was made with. Nullable and unique.
    email = Column(String(255), unique=True, nullable=True, index=True)
    display_name = Column(String(100), nullable=False)
    role = Column(String(20), nullable=False, default="user")  # user, admin: HMC's level, rewritten on every sign-in
    language = Column(String(10), nullable=False, default="en")
    # The old per-person link, no longer read or written: a chat belongs to the household
    # (TelegramChat), and migration 15 copied each link into one. The column stays because SQLite
    # cannot drop a UNIQUE column.
    telegram_chat_id = Column(String(50), nullable=True, unique=True)
    # HMC's `sub` claim (hm-access/1, hmkit contract/spec.md §3): the link between an hmbi row
    # and an HMC person. Nullable: SQLite allows any number of NULLs under a UNIQUE index, so an
    # account older than 2.0.0 stays unlinked until its person first signs in (the row whose
    # username equals the `sub` is linked then).
    hmc_sub = Column(String(255), nullable=True, unique=True, index=True)
    created_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    # Relationships
    events = relationship("Event", back_populates="owner", foreign_keys="Event.owner_id")
    tasks = relationship("Task", back_populates="owner", foreign_keys="Task.owner_id")
    reminders = relationship("Reminder", back_populates="owner", foreign_keys="Reminder.owner_id")
    reminder_rules = relationship("ReminderRule", back_populates="owner", cascade="all, delete-orphan")
    settings = relationship("UserSetting", back_populates="user", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<User(id={self.id}, email={self.email}, name={self.display_name})>"


class Event(Base):
    """Calendar event with full provenance tracking."""
    __tablename__ = "events"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    source_type = Column(Enum(SourceType), nullable=False, default=SourceType.UI)
    source_ref = Column(String(255), nullable=True)  # e.g. a file name, "caldav:<config id>"
    # Contract 2.1 household: the HMC handles this row is about, from the connection that brought
    # it in (SourceConfig.concerns, hmbi/sources `tag`). NULL for what a person typed or uploaded.
    concerns = Column(JSON, nullable=True)
    # The iCalendar identity: UID, plus RECURRENCE-ID for a changed occurrence
    # of a series. Re-importing the same file or syncing the same calendar
    # updates the row with this identity instead of adding a second one.
    uid = Column(String(255), nullable=True)
    recurrence_id = Column(UTCDateTime, nullable=True)

    source_event_key = Column(String(500), nullable=True)
    source_origin = Column(String(10), nullable=False, default="structured", server_default="structured")

    # Core event data
    title = Column(String(500), nullable=False)
    description = Column(Text, nullable=True)
    location = Column(String(500), nullable=True)

    # Timezone-aware datetimes (stored as UTC, zone stored beside)
    dtstart = Column(UTCDateTime, nullable=False, index=True)
    dtend = Column(UTCDateTime, nullable=True)
    timezone = Column(String(50), nullable=False, default=lambda: _default_tz())  # IANA tz

    # Recurrence (RRULE per RFC 5545)
    rrule = Column(Text, nullable=True)  # e.g., "FREQ=WEEKLY;BYDAY=MO,WE,FR"
    exdates = Column(JSON, nullable=True)  # list of ISO datetime strings for exceptions
    rdates = Column(JSON, nullable=True)   # list of ISO datetime strings for additional dates

    # All-day event flag
    all_day = Column(Boolean, nullable=False, default=False)
    # A school lesson: a closing takes it away (hmbi/lessons.py)
    lesson = Column(Boolean, nullable=False, default=False, server_default="0")
    # A school closing by its category, whatever its title says (hmbi/lessons.py)
    closing = Column(Boolean, nullable=False, default=False, server_default="0")

    # Provenance
    extracted_by = Column(String(50), nullable=True)  # model name that extracted this
    extracted_at = Column(UTCDateTime, nullable=True)
    confidence = Column(Integer, nullable=True)  # 0-100
    raw_payload = Column(JSON, nullable=True)  # original extracted data

    # Human override tracking
    human_edited = Column(Boolean, nullable=False, default=False)
    human_edited_at = Column(UTCDateTime, nullable=True)

    # Status
    cancelled = Column(Boolean, nullable=False, default=False)

    # Timestamps
    created_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    # Relationships
    owner = relationship("User", back_populates="events", foreign_keys=[owner_id])
    reminders = relationship("Reminder", back_populates="event", cascade="all, delete-orphan")

    __table_args__ = (
        Index("ix_events_owner_dtstart", "owner_id", "dtstart"),
        Index("ix_events_source", "source_type", "source_ref"),
        UniqueConstraint("owner_id", "source_type", "source_ref", "source_event_key", name="uq_events_source_key"),
        Index("ix_events_owner_uid", "owner_id", "uid"),
        {"sqlite_autoincrement": True},
    )

    def __repr__(self):
        return f"<Event(id={self.id}, title={self.title[:30]}, start={self.dtstart})>"


class Task(Base):
    """Task/to-do item with optional due date."""
    __tablename__ = "tasks"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    source_type = Column(Enum(SourceType), nullable=False, default=SourceType.UI)
    source_ref = Column(String(255), nullable=True)
    # Contract 2.1 household: the HMC handles this row is about, from the connection that brought
    # it in (SourceConfig.concerns, hmbi/sources `tag`). NULL for what a person typed or uploaded.
    concerns = Column(JSON, nullable=True)
    uid = Column(String(255), nullable=True)  # iCalendar UID, see Event.uid

    title = Column(String(500), nullable=False)
    description = Column(Text, nullable=True)
    due_date = Column(UTCDateTime, nullable=True, index=True)
    completed = Column(Boolean, nullable=False, default=False)
    completed_at = Column(UTCDateTime, nullable=True)

    # Recurrence for recurring tasks
    rrule = Column(Text, nullable=True)
    exdates = Column(JSON, nullable=True)

    # Provenance
    extracted_by = Column(String(50), nullable=True)
    extracted_at = Column(UTCDateTime, nullable=True)
    confidence = Column(Integer, nullable=True)
    raw_payload = Column(JSON, nullable=True)

    human_edited = Column(Boolean, nullable=False, default=False)
    human_edited_at = Column(UTCDateTime, nullable=True)

    created_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    owner = relationship("User", back_populates="tasks", foreign_keys=[owner_id])
    reminders = relationship("Reminder", back_populates="task", cascade="all, delete-orphan")

    __table_args__ = (
        Index("ix_tasks_owner_due", "owner_id", "due_date"),
        Index("ix_tasks_source", "source_type", "source_ref"),
        Index("ix_tasks_owner_uid", "owner_id", "uid"),
        {"sqlite_autoincrement": True},
    )

    def __repr__(self):
        return f"<Task(id={self.id}, title={self.title[:30]}, due={self.due_date})>"


class Proposal(Base):
    """Something a model read out of a document, waiting for a person.

    blocks/llm.md: the model proposes, nothing is written until a person
    accepts. Up to 0.3.0 extraction wrote straight into events/tasks, so a
    misread date sat in the calendar looking exactly like a typed one. Accept
    turns a proposal into an Event or Task; reject keeps the row, so a bad
    extraction stays diagnosable (the raw model output is kept either way).
    Explicitly opted-in mixed sources are the automatic exception: accepted
    proposals link their audited source operation; uncertain changes stay pending.
    """
    __tablename__ = "proposals"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(10), nullable=False)  # event, task
    status = Column(String(10), nullable=False, default="pending")  # pending, accepted, rejected
    item = Column(JSON, nullable=False)  # normalised fields, what the review form shows
    raw_payload = Column(JSON, nullable=True)  # exactly what the model returned

    # Which model ran is shown on every proposal (blocks/llm.md: say in the UI which one ran)
    provider = Column(String(20), nullable=False)
    model = Column(String(100), nullable=True)

    source_type = Column(Enum(SourceType), nullable=False)
    source_ref = Column(String(255), nullable=True)
    # Contract 2.1 household: the HMC handles this row is about, from the connection that brought
    # it in (SourceConfig.concerns, hmbi/sources `tag`). NULL for what a person typed or uploaded.
    concerns = Column(JSON, nullable=True)

    created_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    decided_at = Column(UTCDateTime, nullable=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="SET NULL"), nullable=True)
    task_id = Column(Integer, ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    source_operation_id = Column(Integer, ForeignKey("source_operations.id", ondelete="CASCADE"), nullable=True, unique=True)

    __table_args__ = (
        Index("ix_proposals_owner_status", "owner_id", "status"),
    )


class Reminder(Base):
    """Reminder rule attached to an event or task."""
    __tablename__ = "reminders"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=True, index=True)
    task_id = Column(Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=True, index=True)

    # When to remind: offset before the event/task (negative = before, positive = after)
    # Stored as ISO 8601 duration string, e.g., "-P1D" (1 day before), "-PT2H" (2 hours before)
    offset = Column(String(20), nullable=False)

    # Channel: telegram, email, in_view
    channel = Column(String(20), nullable=False)  # telegram, email, in_view

    # Custom message template (optional)
    message_template = Column(Text, nullable=True)

    # Enabled/disabled
    enabled = Column(Boolean, nullable=False, default=True)

    # Last triggered
    last_triggered = Column(UTCDateTime, nullable=True)

    created_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    event = relationship("Event", back_populates="reminders")
    task = relationship("Task", back_populates="reminders")
    owner = relationship("User", back_populates="reminders", foreign_keys=[owner_id])

    __table_args__ = (
        CheckConstraint("(event_id IS NOT NULL) != (task_id IS NOT NULL)", name="ck_reminder_event_or_task"),
        Index("ix_reminders_owner_enabled", "owner_id", "enabled"),
    )

    def __repr__(self):
        target = f"event={self.event_id}" if self.event_id else f"task={self.task_id}"
        return f"<Reminder(id={self.id}, {target}, offset={self.offset}, channel={self.channel})>"


class ReminderRule(Base):
    """User-defined reminder rule (rules constructor)."""
    __tablename__ = "reminder_rules"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)

    # Human-readable name
    name = Column(String(100), nullable=False)

    # Match criteria (JSON): {"type": "event"|"task"|"both",
    # "title_contains": "sport", "source_type": "ical"}
    match_criteria = Column(JSON, nullable=False, default={})

    # Fire time = the matched item's start (event) or due date (task) + offset
    offset = Column(String(20), nullable=False)
    channel = Column(String(20), nullable=False)  # telegram, email, in_view
    message_template = Column(Text, nullable=True)

    enabled = Column(Boolean, nullable=False, default=True)

    # Stats
    last_triggered = Column(UTCDateTime, nullable=True)
    trigger_count = Column(Integer, nullable=False, default=0)

    created_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    owner = relationship("User", back_populates="reminder_rules")

    def __repr__(self):
        return f"<ReminderRule(id={self.id}, name={self.name}, offset={self.offset})>"


class UserSetting(Base):
    """Per-user settings (key-value, three layers per settings.md)."""
    __tablename__ = "user_settings"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    key = Column(String(100), nullable=False)
    value = Column(JSON, nullable=False)
    layer = Column(String(20), nullable=False, default="user")  # default, instance, user

    __table_args__ = (
        UniqueConstraint("user_id", "key", "layer", name="uq_user_setting"),
    )

    user = relationship("User", back_populates="settings")

    def __repr__(self):
        return f"<UserSetting(user={self.user_id}, key={self.key}, layer={self.layer})>"


class SourceConfig(Base):
    """Configuration for external sources (CalDAV, IMAP, etc.)."""
    __tablename__ = "source_configs"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    source_type = Column(Enum(SourceType), nullable=False)

    # One CalDAV account per person ("posteo_caldav"). The password in
    # `settings` is sealed (hmbi/seal.py). Read-only: the two-way push was
    # removed in 1.1.0, it created server copies and never updated them.
    config_key = Column(String(100), nullable=False)  # e.g., "posteo_caldav", "imap_gmail"
    display_name = Column(String(100), nullable=False)

    # Sync settings
    sync_enabled = Column(Boolean, nullable=False, default=True)
    last_sync = Column(UTCDateTime, nullable=True)
    last_sync_status = Column(String(50), nullable=True)
    last_sync_error = Column(Text, nullable=True)

    ai_enabled = Column(Boolean, nullable=False, default=False, server_default="0")
    ai_status = Column(String(50), nullable=True)
    ai_error = Column(Text, nullable=True)
    ai_processed_at = Column(UTCDateTime, nullable=True)

    # Per-source settings (JSON)
    settings = Column(JSON, nullable=False, default={})
    # Contract 2.1 household (hmkit blocks/accounts.md): the HMC handles whose data this
    # connection reads, asked when it is made, the owner by default. A parent's Schulmanager login
    # concerns the children on that account; what it brings in carries them (`sources.tag`).
    concerns = Column(JSON, nullable=True)

    created_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    owner = relationship("User")

    __table_args__ = (
        UniqueConstraint("owner_id", "config_key", name="uq_source_config"),
    )

    def __repr__(self):
        return f"<SourceConfig(id={self.id}, type={self.source_type}, key={self.config_key})>"



class PluginValue(Base):
    """One value of a plugin the household's admin set up in the app's menu, Plugins (contract
    2.12, hmkit blocks/plugins.md): the bot token (sealed, hmbi/seal.py), the bot's off switch,
    the mark that HMC's old copy was looked at. The app's own row, never an HMC setting: the code
    that uses a value is the code that can tell whether it is right."""
    __tablename__ = "plugin_values"

    key = Column(String(100), primary_key=True)
    value = Column(Text, nullable=False)
    updated_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc))


class TelegramChat(Base):
    """A private Telegram chat that wrote to the household's bot. It waits until an admin approves
    it in the menu (Plugins, Telegram, Chats); an approved chat feeds hmbi and receives reminders,
    and names whom it concerns (`concerns`, HMC household handles). A chat belongs to the instance,
    not to a person: nothing is linked in Account."""
    __tablename__ = "telegram_chats"

    id = Column(Integer, primary_key=True)
    chat_id = Column(String(50), nullable=False, unique=True)
    name = Column(String(200), nullable=False, default="")        # what Telegram calls the sender
    state = Column(String(10), nullable=False, default="waiting")  # waiting, approved
    concerns = Column(JSON, nullable=True)
    approved_by = Column(String(255), nullable=True)               # the handle HMC named at Approve
    seen_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc))


class IngestJob(Base):
    """Work that arrived from outside and has not been processed yet.

    blocks/architecture.md: jobs are rows. A Telegram update becomes a job in
    the same transaction that advances the poll offset, so a crash between
    receiving and extracting loses nothing, and the unique key means the same
    update is never queued twice.
    """
    __tablename__ = "ingest_jobs"

    id = Column(Integer, primary_key=True)
    kind = Column(String(20), nullable=False)  # telegram, file
    dedupe_key = Column(String(255), nullable=False, unique=True)
    payload = Column(JSON, nullable=False)
    status = Column(String(10), nullable=False, default="pending")  # pending, running, done, failed
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, nullable=True)
    not_before = Column(UTCDateTime, nullable=True)
    created_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    finished_at = Column(UTCDateTime, nullable=True)

    __table_args__ = (
        Index("ix_ingest_jobs_kind_status", "kind", "status"),
    )


class ReminderSend(Base):
    """One reminder for one occurrence of one item: the ledger.

    The engine inserts a row per (reminder or rule, item, occurrence) whose
    fire time has come; `dedupe_key` is unique, so nothing is sent twice
    however often the tick runs, and a row that failed is retried from here.
    """
    __tablename__ = "reminder_sends"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    dedupe_key = Column(String(120), nullable=False, unique=True)
    reminder_id = Column(Integer, ForeignKey("reminders.id", ondelete="CASCADE"), nullable=True)
    rule_id = Column(Integer, ForeignKey("reminder_rules.id", ondelete="CASCADE"), nullable=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=True)
    task_id = Column(Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=True)
    channel = Column(String(20), nullable=False)
    title = Column(String(500), nullable=False)
    message = Column(Text, nullable=False)
    occurrence_at = Column(UTCDateTime, nullable=False)
    fire_at = Column(UTCDateTime, nullable=False)
    status = Column(String(10), nullable=False, default="pending")  # pending, sent, failed
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, nullable=True)
    next_try_at = Column(UTCDateTime, nullable=True)
    sent_at = Column(UTCDateTime, nullable=True)
    dismissed_at = Column(UTCDateTime, nullable=True)
    created_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("ix_reminder_sends_owner_fire", "owner_id", "fire_at"),
        Index("ix_reminder_sends_status", "status"),
    )


class Document(Base):
    """A file somebody gave HMbi: the item contract 1.8 routes (hmkit
    contract/spec.md §11), `hm://hmbi/document/<id>`.

    Metadata here, the original bytes in `documents.original(doc)`, so a client
    can preview what it was given. The row is what HMC's receipt
    points at, what its undo removes, and how a repeat of the same bytes by
    the same person is answered as a duplicate instead of a second extraction.
    """
    __tablename__ = "documents"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    sha256 = Column(String(64), nullable=False)
    filename = Column(String(255), nullable=False)
    content_type = Column(String(100), nullable=True)
    size = Column(Integer, nullable=False, default=0)
    via = Column(String(10), nullable=False)  # ui, bot, ingest
    hint = Column(String(20), nullable=True)
    source_ref = Column(String(255), nullable=True)  # the proposals' source_ref
    created_at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc))

    # AUTOINCREMENT: the id is the uri, and §11 says a uri is never reused. A
    # plain rowid hands a deleted top row's id to the next document, so an
    # undo then a new upload made a second `hm://hmbi/document/1`.
    __table_args__ = (
        UniqueConstraint("owner_id", "sha256", name="uq_documents_owner_sha256"),
        {"sqlite_autoincrement": True},
    )


class FeedEvent(Base):
    """One line of the contract 1.8 `events` feed: a document added or
    removed. Its id is the cursor, so it is never reused (AUTOINCREMENT)."""
    __tablename__ = "feed_events"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True)
    at = Column(Integer, nullable=False, index=True)  # unix seconds
    type = Column(String(10), nullable=False)  # added, removed
    sha256 = Column(String(64), nullable=True)
    uri = Column(String(255), nullable=False)
    label = Column(String(255), nullable=False)
    person = Column(String(255), nullable=False)
    via = Column(String(10), nullable=False)


class SourceMessage(Base):
    """High-water mark recorded before model work; equal/older revisions never replay."""
    __tablename__ = "source_messages"
    config_id = Column(Integer, ForeignKey("source_configs.id", ondelete="CASCADE"), primary_key=True)
    message_id = Column(String(255), primary_key=True)
    revision_order = Column(Integer, nullable=False)
    revision_token = Column(String(255), nullable=False)
    input_hash = Column(String(64), nullable=False)
    payload = Column(JSON, nullable=False)  # canonical evidence text and attachment metadata, never bytes
    status = Column(String(50), nullable=False)
    error = Column(Text, nullable=True)
    processed_at = Column(UTCDateTime, nullable=True)
    concerns = Column(JSON, nullable=True)  # its connection's, as on Event


class SourceOperation(Base):
    """Applied and proposed operations. Applied creates also supply message/thread aliases."""
    __tablename__ = "source_operations"
    id = Column(Integer, primary_key=True)
    config_id = Column(Integer, ForeignKey("source_configs.id", ondelete="CASCADE"), nullable=False)
    message_id = Column(String(255), nullable=False)
    revision_order = Column(Integer, nullable=False)
    op_key = Column(String(64), nullable=False)
    action = Column(String(10), nullable=False)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="SET NULL"), nullable=True)
    evidence = Column(JSON, nullable=False)
    proposal = Column(JSON, nullable=False)
    before = Column(JSON, nullable=True)
    after = Column(JSON, nullable=True)
    applied_at = Column(UTCDateTime, nullable=True)
    undone_at = Column(UTCDateTime, nullable=True)
    __table_args__ = (
        UniqueConstraint("config_id", "message_id", "revision_order", "op_key", name="uq_source_operation"),
        {"sqlite_autoincrement": True},
    )


class SyncLog(Base):
    """The revision log of contract §16 (hmbi/carried.py): one row per carried item,
    `<kind>/<id>`, replaced on every change, so `rev` is the next value of one app-wide counter and
    a delete stays as a tombstone. Events, tasks and documents are written by SQLite triggers
    (`carried.TRIGGERS`), occurrences when a walk starts (`carried.materialise`). `owner_id` is not
    a key: a person's walk reads only their own rows. AUTOINCREMENT, because a plain rowid may
    reuse the top value after a delete and a client holding it would miss the change."""
    __tablename__ = "sync_log"
    rev = Column(Integer, primary_key=True)
    uri = Column(String(200), nullable=False, unique=True)
    owner_id = Column(Integer, nullable=False, index=True)
    deleted = Column(Boolean, nullable=False, default=False, server_default="0")
    at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    __table_args__ = ({"sqlite_autoincrement": True},)


class SyncCursor(Base):
    """Every `as_of` a walk handed out (`carried.walk`). A cursor that is not here is from a time a
    restore undid, and is 410."""
    __tablename__ = "sync_cursors"
    as_of = Column(Integer, primary_key=True, autoincrement=False)


class OccurrenceMark(Base):
    """Which event rev and horizon month an event's occurrences were last written into the log
    for (`carried.materialise`); a walk rewrites an event's occurrences only when either moved."""
    __tablename__ = "occurrence_marks"
    event_id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, nullable=False, index=True)
    rev = Column(Integer, nullable=False)
    horizon = Column(String(7), nullable=False)


class IdempotentOp(Base):
    """An action's answer kept under its `Idempotency-Key` (contract §16 Writes,
    hmbi/idempotency.py): a phone that lost the answer and retries gets this one back."""
    __tablename__ = "idempotent_ops"
    person_id = Column(Integer, primary_key=True)
    op_id = Column(String(200), primary_key=True)
    request_sha = Column(String(64), nullable=False)
    status = Column(Integer, nullable=False)
    headers = Column(Text, nullable=False)
    body = Column(LargeBinary, nullable=False)
    at = Column(UTCDateTime, nullable=False, default=lambda: datetime.now(timezone.utc), index=True)


class Stage(Base):
    """A file a phone staged under a UUID it chose (contract §16 Staged files, hmbi/stage.py),
    the bytes under `stage.folder()`; `attached` names the document it went into."""
    __tablename__ = "stages"
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    id = Column(String(36), primary_key=True)
    sha256 = Column(String(64), nullable=False)
    bytes = Column(Integer, nullable=False)
    mime = Column(String(100), nullable=False)
    name = Column(String(255), nullable=False)
    put_at = Column(UTCDateTime, nullable=False)
    attached = Column(String(200), nullable=True)
