"""Schema migrations, numbered by SQLite's PRAGMA user_version.

Up to 0.2.0 the schema was made by `create_all`, which creates missing TABLES
and never touches an existing one, so the first changed column would have
broken the live DB silently (hmbi#8, phase 2). Now there is one path for a
fresh DB and an old one alike: run every migration above the stored version,
in order, each in the same transaction as its version bump.

This runs on a plain stdlib sqlite3 connection in autocommit mode with an
explicit BEGIN IMMEDIATE, before the async engine opens the file. Python's
sqlite3 does not open a transaction for DDL on its own, so through the
SQLAlchemy driver a failed migration would leave half its tables behind with
the version unchanged. Here a failure rolls the whole step back.

Adding a column or a table:
  1. change the model in models.py,
  2. append a function here that makes the same change with plain SQL,
  3. run tests/test_phase2_data.py: it builds a DB from migrations alone and
     compares it to the models, so a model change without a migration fails.

Never edit a migration that has shipped, and never edit schema/v020.sql: a DB
somewhere already ran them, and a changed step is one it will never re-run.
"""

import json
import logging
import re
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)

_BASELINE = Path(__file__).parent / "schema" / "v020.sql"


def _statements(sql: str) -> list[str]:
    body = "\n".join(l for l in sql.splitlines() if not l.startswith("--"))
    return [s.strip() for s in body.split(";") if s.strip()]


def _columns(conn, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _m1_baseline(conn) -> None:
    """The 0.2.0 schema. A 0.1.x DB lacks login_throttle and users.token_epoch;
    IF NOT EXISTS covers the first, the explicit ALTER the second."""
    for stmt in _statements(_BASELINE.read_text()):
        conn.execute(stmt)
    if "token_epoch" not in _columns(conn, "users"):
        conn.execute("ALTER TABLE users ADD COLUMN token_epoch INTEGER NOT NULL DEFAULT 0")


def _m2_proposals(conn) -> None:
    """0.4.0: the review queue. Extraction writes here, never to events/tasks."""
    conn.execute("""
CREATE TABLE proposals (
	id INTEGER NOT NULL,
	owner_id INTEGER NOT NULL,
	kind VARCHAR(10) NOT NULL,
	status VARCHAR(10) NOT NULL,
	item JSON NOT NULL,
	raw_payload JSON,
	provider VARCHAR(20) NOT NULL,
	model VARCHAR(100),
	source_type VARCHAR(12) NOT NULL,
	source_ref VARCHAR(255),
	created_at DATETIME NOT NULL,
	decided_at DATETIME,
	event_id INTEGER,
	task_id INTEGER,
	PRIMARY KEY (id),
	FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE CASCADE,
	FOREIGN KEY(event_id) REFERENCES events (id) ON DELETE SET NULL,
	FOREIGN KEY(task_id) REFERENCES tasks (id) ON DELETE SET NULL
)""")
    conn.execute("CREATE INDEX ix_proposals_owner_status ON proposals (owner_id, status)")


def _m3_sessions_jobs_ledger(conn) -> None:
    """1.0.0 (rework stage A).

    - sessions: server-side sign-in, replacing the JWT and users.token_epoch.
    - telegram_link_codes: link codes shared by the app and poller containers.
    - ingest_jobs: Telegram updates (and later files) as rows.
    - reminder_sends: the reminder ledger; reminder_rules.evaluation_rrule goes.
    - app_state.telegram_offset: the poll offset survives a restart.

    Foreign keys are enforced from this version on (PRAGMA foreign_keys per
    connection), so rows that already point at nothing are resolved here:
    SET NULL where the key says so, deleted otherwise. Left in place they
    would make the first unrelated UPDATE of such a row fail.
    """
    conn.execute("""
CREATE TABLE sessions (
	token_hash VARCHAR(64) NOT NULL,
	user_id INTEGER NOT NULL,
	created_at DATETIME NOT NULL,
	last_seen_at DATETIME NOT NULL,
	expires_at DATETIME NOT NULL,
	label VARCHAR(120),
	PRIMARY KEY (token_hash),
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)""")
    conn.execute("CREATE INDEX ix_sessions_user_id ON sessions (user_id)")
    conn.execute("CREATE INDEX ix_sessions_expires_at ON sessions (expires_at)")
    conn.execute("""
CREATE TABLE telegram_link_codes (
	code_hash VARCHAR(64) NOT NULL,
	user_id INTEGER NOT NULL,
	expires_at DATETIME NOT NULL,
	PRIMARY KEY (code_hash),
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)""")
    conn.execute("CREATE INDEX ix_telegram_link_codes_user_id ON telegram_link_codes (user_id)")
    conn.execute("""
CREATE TABLE ingest_jobs (
	id INTEGER NOT NULL,
	kind VARCHAR(20) NOT NULL,
	dedupe_key VARCHAR(255) NOT NULL,
	payload JSON NOT NULL,
	status VARCHAR(10) NOT NULL,
	attempts INTEGER NOT NULL,
	last_error TEXT,
	not_before DATETIME,
	created_at DATETIME NOT NULL,
	finished_at DATETIME,
	PRIMARY KEY (id),
	UNIQUE (dedupe_key)
)""")
    conn.execute("CREATE INDEX ix_ingest_jobs_kind_status ON ingest_jobs (kind, status)")
    conn.execute("""
CREATE TABLE reminder_sends (
	id INTEGER NOT NULL,
	owner_id INTEGER NOT NULL,
	dedupe_key VARCHAR(120) NOT NULL,
	reminder_id INTEGER,
	rule_id INTEGER,
	event_id INTEGER,
	task_id INTEGER,
	channel VARCHAR(20) NOT NULL,
	title VARCHAR(500) NOT NULL,
	message TEXT NOT NULL,
	occurrence_at DATETIME NOT NULL,
	fire_at DATETIME NOT NULL,
	status VARCHAR(10) NOT NULL,
	attempts INTEGER NOT NULL,
	last_error TEXT,
	next_try_at DATETIME,
	sent_at DATETIME,
	dismissed_at DATETIME,
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE CASCADE,
	UNIQUE (dedupe_key),
	FOREIGN KEY(reminder_id) REFERENCES reminders (id) ON DELETE CASCADE,
	FOREIGN KEY(rule_id) REFERENCES reminder_rules (id) ON DELETE CASCADE,
	FOREIGN KEY(event_id) REFERENCES events (id) ON DELETE CASCADE,
	FOREIGN KEY(task_id) REFERENCES tasks (id) ON DELETE CASCADE
)""")
    conn.execute("CREATE INDEX ix_reminder_sends_owner_fire ON reminder_sends (owner_id, fire_at)")
    conn.execute("CREATE INDEX ix_reminder_sends_status ON reminder_sends (status)")
    conn.execute("ALTER TABLE app_state ADD COLUMN telegram_offset INTEGER NOT NULL DEFAULT 0")
    if "token_epoch" in _columns(conn, "users"):
        conn.execute("ALTER TABLE users DROP COLUMN token_epoch")
    if "evaluation_rrule" in _columns(conn, "reminder_rules"):
        conn.execute("ALTER TABLE reminder_rules DROP COLUMN evaluation_rrule")
    _resolve_dangling_keys(conn)


def _resolve_dangling_keys(conn) -> None:
    """Make PRAGMA foreign_key_check empty (see _m3). Repeats because a
    deleted row can orphan its own children."""
    for _ in range(10):
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if not bad:
            return
        for table, rowid, _parent, fkid in bad:
            fk = [r for r in conn.execute(f"PRAGMA foreign_key_list({table})").fetchall() if r[0] == fkid]
            col, on_delete = (fk[0][3], fk[0][6]) if fk else (None, "CASCADE")
            if on_delete == "SET NULL" and col:
                conn.execute(f'UPDATE "{table}" SET "{col}" = NULL WHERE rowid = ?', (rowid,))
            else:
                conn.execute(f'DELETE FROM "{table}" WHERE rowid = ?', (rowid,))
            logger.warning("migration: resolved a dangling key in %s (rowid %s)", table, rowid)
    raise RuntimeError("foreign keys still dangling after cleanup")


def _m4_ical_identity(conn) -> None:
    """1.1.0 (rework stage B).

    - events/tasks.uid and events.recurrence_id: the iCalendar identity, so a
      re-import or a sync updates a row instead of adding a copy.
    - federation_links goes: a table nothing ever wrote or read.
    - source_configs.sync_direction goes with the two-way CalDAV push.
    - reminder_rules.last_evaluated goes with the per-rule RRULE (1.0.0).
    """
    conn.execute("ALTER TABLE events ADD COLUMN uid VARCHAR(255)")
    conn.execute("ALTER TABLE events ADD COLUMN recurrence_id DATETIME")
    conn.execute("CREATE INDEX ix_events_owner_uid ON events (owner_id, uid)")
    conn.execute("ALTER TABLE tasks ADD COLUMN uid VARCHAR(255)")
    conn.execute("CREATE INDEX ix_tasks_owner_uid ON tasks (owner_id, uid)")
    conn.execute("DROP TABLE IF EXISTS federation_links")
    if "sync_direction" in _columns(conn, "source_configs"):
        conn.execute("ALTER TABLE source_configs DROP COLUMN sync_direction")
    if "last_evaluated" in _columns(conn, "reminder_rules"):
        conn.execute("ALTER TABLE reminder_rules DROP COLUMN last_evaluated")


def _m5_hmc_sub(conn) -> None:
    """1.4.0 (HMC S3): the link to an HMC identity (hmkit contract/spec.md
    §3). Nullable and unique — SQLite's UNIQUE index treats every NULL as
    distinct, so an unlinked account (the default) never collides with
    another unlinked account."""
    conn.execute("ALTER TABLE users ADD COLUMN hmc_sub VARCHAR(255)")
    conn.execute("CREATE UNIQUE INDEX ix_users_hmc_sub ON users (hmc_sub)")


# The regex from decision 14, applied identically at every backfill and at
# every write path (hmbi/auth.py's check_username): no "@", lowercase,
# [a-z0-9._-], starting with a letter or digit, max 32 characters.
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
_USERNAME_STRIP = re.compile(r"[^a-z0-9._-]")


def derive_username(email: str | None, taken: set[str]) -> str:
    """The email's local part, lowercased, with a numeric suffix on collision
    (decision 14). `taken` holds every username already assigned in THIS
    migration run, lowercased — the uniqueness index is COLLATE NOCASE, so a
    case-only clash is still a clash."""
    local = _USERNAME_STRIP.sub("", (email or "").split("@", 1)[0].lower())
    while local and local[0] not in "abcdefghijklmnopqrstuvwxyz0123456789":
        local = local[1:]
    base = (local[:32] or "user")
    candidate = base
    n = 1
    while candidate.lower() in taken:
        n += 1
        suffix = str(n)
        candidate = base[:32 - len(suffix)] + suffix
    taken.add(candidate.lower())
    return candidate


def _m6_governed(conn) -> None:
    """1.05.0 (S3b step 5): governed mode (hmkit contract/spec.md §7,
    docs/architecture.md, "Mounting").

    - users.username: the handle a local sign-in resolves by, backfilled from
      the email's local part so an old account can still sign in with
      something once email/passphrase both become optional.
    - users.email and users.passphrase_hash become NULLABLE: an account HMC
      creates through `PUT admin/hmc/users` has neither. SQLite has no ALTER
      COLUMN, so the whole table is rebuilt — every index, and the row `id`
      itself (every other table's foreign key points at it by VALUE, not by
      SQLite's internal rowid ordering), are carried over unchanged.
    - users.disabled/inactive/governance_disabled and
      app_state.governed_backup_admin: governed-mode state.

    Reads each source column defensively (`SELECT NULL AS x` where a
    pathologically old row lacks it, `tests/test_phase2_data.py`'s
    `test_01x_db_migrates_to_latest` starts a 0.1.x DB from `{id, email}`
    alone): real deployments always carry the full 0.2.0 baseline, but a
    migration that assumes it crashes instead of migrating.
    """
    have = _columns(conn, "users")

    def src(name: str, default_sql: str = "NULL") -> str:
        return name if name in have else f"{default_sql} AS {name}"

    q1 = src("email")
    q2 = src("passphrase_hash")
    q3 = src("display_name", "''")
    q4 = src("role", "'user'")
    q5 = src("language", "'en'")
    q6 = src("telegram_chat_id")
    q7 = src("hmc_sub")
    q8 = src("created_at", "datetime('now')")
    q9 = src("updated_at", "datetime('now')")
    q10 = src("last_login")
    rows = conn.execute(
        f"SELECT id, {q1}, {q2}, {q3}, {q4}, {q5}, {q6}, {q7}, {q8}, {q9}, {q10} "
        "FROM users ORDER BY id").fetchall()
    taken: set[str] = set()
    usernames = {row[0]: derive_username(row[1], taken) for row in rows}

    conn.execute("""
CREATE TABLE users_new (
	id INTEGER NOT NULL,
	username VARCHAR(32) NOT NULL COLLATE NOCASE,
	email VARCHAR(255),
	passphrase_hash VARCHAR(255),
	display_name VARCHAR(100) NOT NULL,
	role VARCHAR(20) NOT NULL,
	language VARCHAR(10) NOT NULL,
	telegram_chat_id VARCHAR(50),
	hmc_sub VARCHAR(255),
	disabled BOOLEAN NOT NULL DEFAULT 0,
	inactive BOOLEAN NOT NULL DEFAULT 0,
	governance_disabled BOOLEAN NOT NULL DEFAULT 0,
	created_at DATETIME NOT NULL,
	updated_at DATETIME NOT NULL,
	last_login DATETIME,
	PRIMARY KEY (id),
	UNIQUE (telegram_chat_id)
)""")
    for row in rows:
        conn.execute(
            "INSERT INTO users_new (id, username, email, passphrase_hash, display_name, "
            "role, language, telegram_chat_id, hmc_sub, created_at, updated_at, last_login) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (row[0], usernames[row[0]], row[1], row[2], row[3], row[4], row[5],
             row[6], row[7], row[8], row[9], row[10]))
    conn.execute("DROP TABLE users")
    conn.execute("ALTER TABLE users_new RENAME TO users")
    conn.execute("CREATE UNIQUE INDEX ix_users_email ON users (email)")
    conn.execute("CREATE UNIQUE INDEX ix_users_hmc_sub ON users (hmc_sub)")
    conn.execute("CREATE UNIQUE INDEX ix_users_username ON users (username)")
    conn.execute("ALTER TABLE app_state ADD COLUMN governed_backup_admin VARCHAR(64)")
    _resolve_dangling_keys(conn)


def _m7_routing(conn) -> None:
    """1.10.0 (HMC#10, contract 1.8): documents, the item `ingest` stores and
    `resolve` names, and the `events` feed HMC pulls by cursor. AUTOINCREMENT
    on the feed so a deleted top row's id is never handed out again: the id
    is the cursor and HMC deduplicates on it."""
    conn.execute("""
CREATE TABLE documents (
	id INTEGER NOT NULL,
	owner_id INTEGER NOT NULL,
	sha256 VARCHAR(64) NOT NULL,
	filename VARCHAR(255) NOT NULL,
	content_type VARCHAR(100),
	size INTEGER NOT NULL,
	via VARCHAR(10) NOT NULL,
	hint VARCHAR(20),
	source_ref VARCHAR(255),
	created_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_documents_owner_sha256 UNIQUE (owner_id, sha256),
	FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE CASCADE
)""")
    conn.execute("CREATE INDEX ix_documents_owner_id ON documents (owner_id)")
    conn.execute("""
CREATE TABLE feed_events (
	id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
	at INTEGER NOT NULL,
	type VARCHAR(10) NOT NULL,
	sha256 VARCHAR(64),
	uri VARCHAR(255) NOT NULL,
	label VARCHAR(255) NOT NULL,
	person VARCHAR(255) NOT NULL,
	via VARCHAR(10) NOT NULL
)""")
    conn.execute("CREATE INDEX ix_feed_events_at ON feed_events (at)")


def _m8_documents_autoincrement(conn) -> None:
    """1.10.1: documents ids are never reused. The id is the item's uri
    (`hm://hmbi/document/<id>`, contract 1.8 §11: "never reused for another
    item"), and a plain rowid gives a deleted top row's id to the next
    document: on a test HMC an undo then a new upload made a second
    `document/1`, so an old receipt's link would open the new file. SQLite
    adds AUTOINCREMENT only by rebuilding the table; the copy keeps every id,
    and the sequence starts at the highest one."""
    conn.execute("""
CREATE TABLE documents_new (
	id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
	owner_id INTEGER NOT NULL,
	sha256 VARCHAR(64) NOT NULL,
	filename VARCHAR(255) NOT NULL,
	content_type VARCHAR(100),
	size INTEGER NOT NULL,
	via VARCHAR(10) NOT NULL,
	hint VARCHAR(20),
	source_ref VARCHAR(255),
	created_at DATETIME NOT NULL,
	CONSTRAINT uq_documents_owner_sha256 UNIQUE (owner_id, sha256),
	FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE CASCADE
)""")
    conn.execute("INSERT INTO documents_new SELECT id, owner_id, sha256, filename, content_type, size, via, "
                 "hint, source_ref, created_at FROM documents")
    conn.execute("DROP TABLE documents")
    conn.execute("ALTER TABLE documents_new RENAME TO documents")
    conn.execute("CREATE INDEX ix_documents_owner_id ON documents (owner_id)")
    # A document removed before this ran may have had the highest id; the feed
    # still names it, so the sequence starts above every id the feed has seen.
    top = conn.execute("SELECT max(CAST(substr(uri, 20) AS INTEGER)) FROM feed_events "
                       "WHERE uri LIKE 'hm://hmbi/document/%'").fetchone()[0] or 0
    have = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='documents'").fetchone()
    if have is None:
        conn.execute("INSERT INTO sqlite_sequence(name, seq) VALUES('documents', ?)", (top,))
    elif have[0] < top:
        conn.execute("UPDATE sqlite_sequence SET seq=? WHERE name='documents'", (top,))


def _m9_mixed_sources(conn):
    """Opt-in source messages, revision heads and operation audit. No attachment bytes."""
    for column in ("ai_enabled BOOLEAN NOT NULL DEFAULT 0", "ai_status VARCHAR(50)",
                   "ai_error TEXT", "ai_processed_at DATETIME"):
        conn.execute("ALTER TABLE source_configs ADD COLUMN " + column)
    conn.execute("ALTER TABLE events ADD COLUMN source_event_key VARCHAR(500)")
    conn.execute("ALTER TABLE events ADD COLUMN source_origin VARCHAR(10) NOT NULL DEFAULT 'structured'")
    conn.execute("CREATE UNIQUE INDEX uq_events_source_key ON events "
                 "(owner_id, source_type, source_ref, source_event_key)")
    conn.execute("""CREATE TABLE source_messages (
        config_id INTEGER NOT NULL REFERENCES source_configs(id) ON DELETE CASCADE,
        message_id VARCHAR(255) NOT NULL, revision_order INTEGER NOT NULL,
        revision_token VARCHAR(255) NOT NULL, input_hash VARCHAR(64) NOT NULL,
        payload JSON NOT NULL, status VARCHAR(50) NOT NULL, error TEXT,
        processed_at DATETIME, PRIMARY KEY(config_id, message_id))""")
    conn.execute("""CREATE TABLE source_operations (
        id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
        config_id INTEGER NOT NULL REFERENCES source_configs(id) ON DELETE CASCADE,
        message_id VARCHAR(255) NOT NULL, revision_order INTEGER NOT NULL,
        op_key VARCHAR(64) NOT NULL, action VARCHAR(10) NOT NULL,
        event_id INTEGER REFERENCES events(id) ON DELETE SET NULL,
        evidence JSON NOT NULL, proposal JSON NOT NULL, before JSON, after JSON,
        applied_at DATETIME, undone_at DATETIME,
        CONSTRAINT uq_source_operation UNIQUE(config_id, message_id, revision_order, op_key))""")
    conn.execute("ALTER TABLE proposals ADD COLUMN source_operation_id INTEGER "
                 "REFERENCES source_operations(id) ON DELETE CASCADE")
    conn.execute("CREATE UNIQUE INDEX uq_proposals_source_operation ON proposals(source_operation_id)")


def _m10_display_tokens(conn):
    """1.32.0: read-only keys for the PNG export (hmbi#101)."""
    conn.execute("""CREATE TABLE display_tokens (
        id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
        token_hash VARCHAR(64) NOT NULL UNIQUE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        label VARCHAR(80) NOT NULL,
        created_at DATETIME NOT NULL,
        last_used_at DATETIME)""")
    conn.execute("CREATE INDEX ix_display_tokens_user_id ON display_tokens (user_id)")


def _m11_managed_only(conn) -> None:
    """2.00.0 (hmbi#109, contract 1.65): HMC signs people in and keeps the settings, so what
    served a local sign-in goes. Both tables, the credential and state columns of `users`, and the
    onboarding and governed flags of `app_state`.

    DROP COLUMN, not a rebuild: none of these columns is indexed, keyed or referenced, and a
    rebuild of `users` would have to carry every foreign key that points at it. The
    `runtime_secrets` row is NOT deleted here: its values go to HMC first (hmbi/runtime.py
    `hand_over`, removed in 3.00.0), and a migration that deleted it would lose them if HMC were away."""
    conn.execute("DROP TABLE IF EXISTS sessions")
    conn.execute("DROP TABLE IF EXISTS login_throttle")
    for column in ("passphrase_hash", "disabled", "inactive", "governance_disabled", "last_login"):
        conn.execute(f"ALTER TABLE users DROP COLUMN {column}")
    for column in ("onboarded", "governed_backup_admin"):
        conn.execute(f"ALTER TABLE app_state DROP COLUMN {column}")


def _m12_settings_to_hmc(conn) -> None:
    """2.04.0 (HMC managed-only-plan phase 4b): the app's own Settings holds only what a person
    sets for themselves. Display keys are HMC pod secrets read from the environment, so their
    table goes; a person's own provider and model choice goes too, the model being the household's
    (the declared `text.extract` purpose, hmbi/purposes.py).

    The `instance_policy` row is NOT deleted here, for the reason `_m11_managed_only` keeps
    `runtime_secrets`: its values went to HMC first (`hand_over`, removed in 3.00.0), and a migration
    that deleted it would lose them if HMC were away."""
    conn.execute("DROP TABLE IF EXISTS display_tokens")
    # substr, not LIKE: `_` is a LIKE wildcard, and a key that merely resembles the prefix is
    # not this migration's to delete.
    conn.execute("DELETE FROM user_settings WHERE key = 'llm_provider' "
                 "OR substr(key, 1, 10) = 'llm_model_'")


def _m13_concerns(conn) -> None:
    """3.02.0 (contract 2.1): a connection names whom it
    concerns, and what it brought in carries them. Until now a connection could only be about its
    owner, so every existing one, and every row a connection brought in (source_type CALDAV or
    SOURCE: an .ics file a person imported is ICAL and stays untagged), is tagged with its owner's
    HMC handle. A row whose owner has no handle yet stays NULL: nobody has opened hmbi under it."""
    for table in ("source_configs", "events", "tasks", "proposals", "source_messages"):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN concerns JSON")
    conn.execute("""UPDATE source_configs SET concerns = (
        SELECT json_array(u.hmc_sub) FROM users u WHERE u.id = source_configs.owner_id
        AND u.hmc_sub IS NOT NULL)""")
    for table in ("events", "tasks", "proposals"):
        conn.execute(f"""UPDATE {table} SET concerns = (
            SELECT json_array(u.hmc_sub) FROM users u WHERE u.id = {table}.owner_id
            AND u.hmc_sub IS NOT NULL)
            WHERE source_type IN ('CALDAV', 'SOURCE') AND source_ref IS NOT NULL""")
    conn.execute("""UPDATE source_messages SET concerns = (
        SELECT c.concerns FROM source_configs c WHERE c.id = source_messages.config_id)""")


def _m14_revision_digest(conn) -> None:
    """3.04.2 (hmbi#126): input_hash is the revision's content hash, sources.mixed.revision_digest,
    which leaves out the display time zone. Every stored row is rehashed from its own payload, so
    an unchanged message keeps matching and nothing is flagged by the switch itself. The text a
    person added in Review was never part of the hash and stays out of it."""
    from hmbi.sources.mixed import revision_digest
    rows = conn.execute("SELECT config_id, message_id, payload FROM source_messages").fetchall()
    for config_id, message_id, payload in rows:
        conn.execute("UPDATE source_messages SET input_hash = ? WHERE config_id = ? AND message_id = ?",
                     (revision_digest({**(stored := json.loads(payload)), "parts": [
                         p for p in stored.get("parts", []) if p.get("id") != "person-supplied"]}),
                      config_id, message_id))


def _m15_plugins(conn) -> None:
    """3.10.0 (contract 2.12, hmkit#613): a plugin belongs to the household, not to a person.
    `plugin_values` holds what the admin sets up in the menu under Plugins (the bot token, sealed).
    `telegram_chats` replaces the per-person link: every `users.telegram_chat_id` becomes an
    approved chat concerning that person, so a reminder and a message reach the same people as
    before. The link codes go with the way to make one. The old column stays, unread: SQLite cannot
    drop a UNIQUE column, and the value is what a snapshot restore would need."""
    conn.execute("""
CREATE TABLE plugin_values (
	key VARCHAR(100) NOT NULL,
	value TEXT NOT NULL,
	updated_at DATETIME NOT NULL,
	PRIMARY KEY (key)
)""")
    conn.execute("""
CREATE TABLE telegram_chats (
	id INTEGER NOT NULL,
	chat_id VARCHAR(50) NOT NULL,
	name VARCHAR(200) NOT NULL,
	state VARCHAR(10) NOT NULL,
	concerns JSON,
	approved_by VARCHAR(255),
	seen_at DATETIME NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (chat_id)
)""")
    conn.execute("""
INSERT INTO telegram_chats (chat_id, name, state, concerns, approved_by, seen_at)
SELECT telegram_chat_id, display_name, 'approved', json_array(COALESCE(hmc_sub, username)),
       COALESCE(hmc_sub, username), datetime('now')
FROM users WHERE telegram_chat_id IS NOT NULL AND telegram_chat_id != '' ORDER BY id""")
    conn.execute("DROP TABLE IF EXISTS telegram_link_codes")


def _m16_offline(conn) -> None:
    """3.16.0 (contract 2.25 §16, hmbi/carried.py): the revision log, the occurrences' marks, the
    kept answers of `Idempotency-Key` and the staged files. The triggers that fill the log are
    made at every start (`carried.install`), not here: they name columns a later migration may
    change."""
    conn.execute("""CREATE TABLE sync_log (
        rev INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
        uri VARCHAR(200) NOT NULL UNIQUE,
        owner_id INTEGER NOT NULL,
        deleted BOOLEAN NOT NULL DEFAULT 0,
        at DATETIME NOT NULL)""")
    conn.execute("CREATE INDEX ix_sync_log_owner_id ON sync_log (owner_id)")
    conn.execute("""CREATE TABLE occurrence_marks (
        event_id INTEGER NOT NULL PRIMARY KEY,
        owner_id INTEGER NOT NULL,
        rev INTEGER NOT NULL,
        horizon VARCHAR(7) NOT NULL)""")
    conn.execute("CREATE INDEX ix_occurrence_marks_owner_id ON occurrence_marks (owner_id)")
    conn.execute("""CREATE TABLE idempotent_ops (
        person_id INTEGER NOT NULL,
        op_id VARCHAR(200) NOT NULL,
        request_sha VARCHAR(64) NOT NULL,
        status INTEGER NOT NULL,
        headers TEXT NOT NULL,
        body BLOB NOT NULL,
        at DATETIME NOT NULL,
        PRIMARY KEY (person_id, op_id))""")
    conn.execute("CREATE INDEX ix_idempotent_ops_at ON idempotent_ops (at)")
    conn.execute("""CREATE TABLE stages (
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        id VARCHAR(36) NOT NULL,
        sha256 VARCHAR(64) NOT NULL,
        bytes INTEGER NOT NULL,
        mime VARCHAR(100) NOT NULL,
        name VARCHAR(255) NOT NULL,
        put_at DATETIME NOT NULL,
        attached VARCHAR(200),
        PRIMARY KEY (user_id, id))""")


def _m17_sync_cursors(conn) -> None:
    """3.16.1: the cursors a walk handed out (hmbi/carried.py `walk`). Empty: a phone's cursor from
    before is 410 once, and it walks a snapshot."""
    conn.execute("CREATE TABLE sync_cursors (as_of INTEGER NOT NULL PRIMARY KEY)")


def _m18_lessons(conn) -> None:
    """3.17.0 (hmbi/lessons.py): which events are school lessons. Rows from before carry no mark of
    the timetable they came from, so it is read off them: five or more weekly series one person
    accepted from one file."""
    conn.execute("ALTER TABLE events ADD COLUMN lesson BOOLEAN NOT NULL DEFAULT '0'")
    conn.execute("""UPDATE events SET lesson = 1 WHERE rrule LIKE 'FREQ=WEEKLY%'
        AND uid IS NULL AND (owner_id, source_ref) IN (SELECT owner_id, source_ref FROM events
            WHERE rrule LIKE 'FREQ=WEEKLY%' AND source_ref IS NOT NULL AND uid IS NULL
            GROUP BY owner_id, source_ref HAVING count(*) >= 5)""")


def _m19_all_day_ends(conn) -> None:
    """3.18.0: an all-day occurrence's end is the last second of its last day. A phone holds the old
    end, so those occurrences are written into the revision log again on the next walk."""
    conn.execute("""UPDATE occurrence_marks SET rev = -1 WHERE event_id IN
        (SELECT id FROM events WHERE all_day AND dtend IS NOT NULL)""")


def _m20_ids_once(conn) -> None:
    """3.18.0: event and task ids are never reused either (as documents, `_m8`). The revision log is
    one row per id: a new event of somebody else under a deleted one's id took over its tombstone,
    so the first phone kept the event, and the new owner's walk failed on the mark still there."""
    for table, kind in (("events", "event"), ("tasks", "task")):
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
        indexes = [r[0] for r in conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (table,))]
        new = re.sub(r"\bid INTEGER NOT NULL,", "id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,", sql, count=1)
        new = re.sub(r"\s*PRIMARY KEY \(id\),", "", new, count=1)
        new = re.sub(rf'^CREATE TABLE "?{table}"?', f"CREATE TABLE {table}_new", new, count=1)
        conn.execute(new)
        conn.execute(f"INSERT INTO {table}_new SELECT * FROM {table}")
        conn.execute(f"DROP TABLE {table}")
        conn.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
        for index in indexes:
            conn.execute(index)
        # Above every id the log has seen, deleted ones included.
        top = max(conn.execute(f"SELECT coalesce(max(id), 0) FROM {table}").fetchone()[0],
                  conn.execute("SELECT coalesce(max(CAST(substr(uri, ?) AS INTEGER)), 0) FROM sync_log "
                               "WHERE uri LIKE ?", (len(kind) + 2, kind + "/%")).fetchone()[0])
        conn.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
        conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, top))
    conn.execute("""DELETE FROM occurrence_marks WHERE NOT EXISTS (SELECT 1 FROM events
        WHERE events.id = occurrence_marks.event_id AND events.owner_id = occurrence_marks.owner_id)""")


def _m21_closing(conn) -> None:
    """3.19.0 (hmbi/lessons.py): the school closing category. Older rows are still found by title."""
    conn.execute("ALTER TABLE events ADD COLUMN closing BOOLEAN NOT NULL DEFAULT '0'")


def _m22_event_repeat(conn) -> None:
    """3.20.0: an event's item says how it repeats, and an all-day one ends on its last day. A phone
    holds the old items, so every event is written into the revision log again."""
    conn.execute("""INSERT OR REPLACE INTO sync_log (uri, owner_id, deleted, at)
        SELECT 'event/' || id, owner_id, 0, CURRENT_TIMESTAMP FROM events ORDER BY id""")


def _m23_task_repeat(conn) -> None:
    """3.24.0: a task's item says how it repeats, and both name the days they skip. A phone that kept
    an old item would send its next skipped day without the ones before, so all are logged again."""
    conn.execute("""INSERT OR REPLACE INTO sync_log (uri, owner_id, deleted, at)
        SELECT 'event/' || id, owner_id, 0, CURRENT_TIMESTAMP FROM events ORDER BY id""")
    conn.execute("""INSERT OR REPLACE INTO sync_log (uri, owner_id, deleted, at)
        SELECT 'task/' || id, owner_id, 0, CURRENT_TIMESTAMP FROM tasks ORDER BY id""")


MIGRATIONS = [_m1_baseline, _m2_proposals, _m3_sessions_jobs_ledger, _m4_ical_identity, _m5_hmc_sub,
             _m6_governed, _m7_routing, _m8_documents_autoincrement, _m9_mixed_sources,
             _m10_display_tokens, _m11_managed_only, _m12_settings_to_hmc,
             _m13_concerns, _m14_revision_digest, _m15_plugins, _m16_offline,
             _m17_sync_cursors, _m18_lessons, _m19_all_day_ends,
             _m20_ids_once, _m21_closing, _m22_event_repeat, _m23_task_repeat]
LATEST = len(MIGRATIONS)


def current_version(conn) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def pending(path: str) -> bool:
    """True when `path` is an existing DB with data that a migration would
    change. A 0.2.0 DB is version 0 WITH tables; a new file is not pending."""
    import os
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return False
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        has_tables = conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] > 0
        return has_tables and current_version(conn) < LATEST
    finally:
        conn.close()


def migrate(path: str) -> int:
    """Bring the SQLite file at `path` to LATEST. Returns the version it
    started from.

    A DB NEWER than this code is refused: running an old image over a migrated
    DB would write rows the new columns do not expect, and a rollback has to be
    a snapshot restore, not a downgrade by accident.
    """
    conn = sqlite3.connect(path, isolation_level=None, timeout=30)
    try:
        # Stored in the file, so every later connection opens it in WAL.
        conn.execute("PRAGMA journal_mode=WAL")
        start = current_version(conn)
        if start > LATEST:
            raise RuntimeError(
                f"database schema is version {start}, this build knows up to {LATEST}; "
                "restore a snapshot taken before the upgrade instead of downgrading")
        for n in range(start + 1, LATEST + 1):
            conn.execute("BEGIN IMMEDIATE")
            try:
                MIGRATIONS[n - 1](conn)
                conn.execute(f"PRAGMA user_version = {n}")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            logger.info("schema migrated to version %d", n)
        return start
    finally:
        conn.close()
