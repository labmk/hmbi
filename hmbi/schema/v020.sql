-- Migration 1, the baseline: the schema of the live hmbi DB at 0.2.0, the last
-- version built by create_all (dumped from sqlite_master, hmbi#8 phase 2).
-- FROZEN. Never edit it to match a model: a schema change is a new migration
-- in migrations.py. IF NOT EXISTS so a 0.1.x/0.2.0 DB passes through it.
CREATE TABLE IF NOT EXISTS app_state (
	id INTEGER NOT NULL, 
	onboarded BOOLEAN NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE IF NOT EXISTS events (
	id INTEGER NOT NULL, 
	owner_id INTEGER NOT NULL, 
	source_type VARCHAR(12) NOT NULL, 
	source_ref VARCHAR(255), 
	title VARCHAR(500) NOT NULL, 
	description TEXT, 
	location VARCHAR(500), 
	dtstart DATETIME NOT NULL, 
	dtend DATETIME, 
	timezone VARCHAR(50) NOT NULL, 
	rrule TEXT, 
	exdates JSON, 
	rdates JSON, 
	all_day BOOLEAN NOT NULL, 
	extracted_by VARCHAR(50), 
	extracted_at DATETIME, 
	confidence INTEGER, 
	raw_payload JSON, 
	human_edited BOOLEAN NOT NULL, 
	human_edited_at DATETIME, 
	cancelled BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS federation_links (
	id INTEGER NOT NULL, 
	owner_id INTEGER NOT NULL, 
	app_name VARCHAR(50) NOT NULL, 
	entity_kind VARCHAR(50) NOT NULL, 
	entity_id VARCHAR(100) NOT NULL, 
	entity_label VARCHAR(200), 
	entity_uri VARCHAR(500) NOT NULL, 
	fetched_at DATETIME, 
	last_resolved DATETIME, 
	local_event_id INTEGER, 
	local_task_id INTEGER, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_federation_link UNIQUE (owner_id, app_name, entity_kind, entity_id), 
	FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE CASCADE, 
	FOREIGN KEY(local_event_id) REFERENCES events (id) ON DELETE SET NULL, 
	FOREIGN KEY(local_task_id) REFERENCES tasks (id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS login_throttle (
	email VARCHAR(255) NOT NULL, 
	address VARCHAR(64) NOT NULL, 
	failures INTEGER NOT NULL, 
	blocked_until DATETIME, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (email, address)
);
CREATE TABLE IF NOT EXISTS reminder_rules (
	id INTEGER NOT NULL, 
	owner_id INTEGER NOT NULL, 
	name VARCHAR(100) NOT NULL, 
	match_criteria JSON NOT NULL, 
	"offset" VARCHAR(20) NOT NULL, 
	channel VARCHAR(20) NOT NULL, 
	message_template TEXT, 
	evaluation_rrule TEXT, 
	enabled BOOLEAN NOT NULL, 
	last_evaluated DATETIME, 
	last_triggered DATETIME, 
	trigger_count INTEGER NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS reminders (
	id INTEGER NOT NULL, 
	owner_id INTEGER NOT NULL, 
	event_id INTEGER, 
	task_id INTEGER, 
	"offset" VARCHAR(20) NOT NULL, 
	channel VARCHAR(20) NOT NULL, 
	message_template TEXT, 
	enabled BOOLEAN NOT NULL, 
	last_triggered DATETIME, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_reminder_event_or_task CHECK ((event_id IS NOT NULL) != (task_id IS NOT NULL)), 
	FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE CASCADE, 
	FOREIGN KEY(event_id) REFERENCES events (id) ON DELETE CASCADE, 
	FOREIGN KEY(task_id) REFERENCES tasks (id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS source_configs (
	id INTEGER NOT NULL, 
	owner_id INTEGER NOT NULL, 
	source_type VARCHAR(12) NOT NULL, 
	config_key VARCHAR(100) NOT NULL, 
	display_name VARCHAR(100) NOT NULL, 
	sync_enabled BOOLEAN NOT NULL, 
	sync_direction VARCHAR(20) NOT NULL, 
	last_sync DATETIME, 
	last_sync_status VARCHAR(50), 
	last_sync_error TEXT, 
	settings JSON NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_source_config UNIQUE (owner_id, config_key), 
	FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS tasks (
	id INTEGER NOT NULL, 
	owner_id INTEGER NOT NULL, 
	source_type VARCHAR(12) NOT NULL, 
	source_ref VARCHAR(255), 
	title VARCHAR(500) NOT NULL, 
	description TEXT, 
	due_date DATETIME, 
	completed BOOLEAN NOT NULL, 
	completed_at DATETIME, 
	rrule TEXT, 
	exdates JSON, 
	extracted_by VARCHAR(50), 
	extracted_at DATETIME, 
	confidence INTEGER, 
	raw_payload JSON, 
	human_edited BOOLEAN NOT NULL, 
	human_edited_at DATETIME, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS user_settings (
	id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	"key" VARCHAR(100) NOT NULL, 
	value JSON NOT NULL, 
	layer VARCHAR(20) NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_user_setting UNIQUE (user_id, "key", layer), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS users (
	id INTEGER NOT NULL, 
	email VARCHAR(255) NOT NULL, 
	passphrase_hash VARCHAR(255) NOT NULL, 
	display_name VARCHAR(100) NOT NULL, 
	role VARCHAR(20) NOT NULL, 
	language VARCHAR(10) NOT NULL, 
	telegram_chat_id VARCHAR(50), 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	last_login DATETIME, token_epoch INTEGER NOT NULL DEFAULT 0, 
	PRIMARY KEY (id), 
	UNIQUE (telegram_chat_id)
);
CREATE INDEX IF NOT EXISTS ix_events_dtstart ON events (dtstart);
CREATE INDEX IF NOT EXISTS ix_events_owner_dtstart ON events (owner_id, dtstart);
CREATE INDEX IF NOT EXISTS ix_events_owner_id ON events (owner_id);
CREATE INDEX IF NOT EXISTS ix_events_source ON events (source_type, source_ref);
CREATE INDEX IF NOT EXISTS ix_federation_owner_app ON federation_links (owner_id, app_name);
CREATE INDEX IF NOT EXISTS ix_reminder_rules_owner_id ON reminder_rules (owner_id);
CREATE INDEX IF NOT EXISTS ix_reminders_event_id ON reminders (event_id);
CREATE INDEX IF NOT EXISTS ix_reminders_owner_enabled ON reminders (owner_id, enabled);
CREATE INDEX IF NOT EXISTS ix_reminders_owner_id ON reminders (owner_id);
CREATE INDEX IF NOT EXISTS ix_reminders_task_id ON reminders (task_id);
CREATE INDEX IF NOT EXISTS ix_tasks_due_date ON tasks (due_date);
CREATE INDEX IF NOT EXISTS ix_tasks_owner_due ON tasks (owner_id, due_date);
CREATE INDEX IF NOT EXISTS ix_tasks_owner_id ON tasks (owner_id);
CREATE INDEX IF NOT EXISTS ix_tasks_source ON tasks (source_type, source_ref);
CREATE INDEX IF NOT EXISTS ix_user_settings_user_id ON user_settings (user_id);
CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email);
