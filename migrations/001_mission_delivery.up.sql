-- 001_mission_delivery.up.sql
-- Durable Mission intake and delivery idempotency for NereidAgent.
-- SQLite only (Python stdlib sqlite3); no Postgres/Redis/Kafka in this slice.
-- Applied in order by nereid_agent.missions.migrate; schema_migrations is
-- owned by the migration runner and is not dropped by down migrations.

CREATE TABLE IF NOT EXISTS missions (
    mission_id          TEXT PRIMARY KEY,
    tenant_id           TEXT NOT NULL,
    device_id           TEXT NOT NULL,
    -- Mission state vocabulary (mission-examples-v1):
    -- received | rejected | accepted | started | safety_paused |
    -- completed | partial | failed | canceled | expired
    state               TEXT NOT NULL,
    -- Exact canonical bytes of the validated+normalized accepted Mission
    -- package (sorted compact nereid-canonical-json/v1 profile).
    canonical_bytes     BLOB NOT NULL,
    -- sha256 hex of canonical_bytes; the durable mission_hash.
    canonical_hash      TEXT NOT NULL,
    -- Same normalized package as text, for parsing/inspection without BLOB I/O.
    mission_json        TEXT NOT NULL,
    correlation_json    TEXT NOT NULL DEFAULT '{}',
    authorization_json  TEXT NOT NULL DEFAULT '{}',
    budget_json         TEXT NOT NULL DEFAULT '{}',
    policy_json         TEXT NOT NULL DEFAULT '{}',
    grant_id            TEXT NOT NULL DEFAULT '',
    -- Originating delivery metadata (one Mission per agent.mission message).
    message_id          TEXT NOT NULL DEFAULT '',
    idempotency_key     TEXT NOT NULL DEFAULT '',
    -- Monotonic capability-call counter; one provider attempt == one call.
    calls_used          INTEGER NOT NULL DEFAULT 0,
    cancel_requested    INTEGER NOT NULL DEFAULT 0,
    pause_reason        TEXT NOT NULL DEFAULT '',
    last_error_code     TEXT NOT NULL DEFAULT '',
    last_error_message  TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    started_at          TEXT,
    finished_at         TEXT
);

-- Recovery/status scans: unfinished Missions ordered by last update.
CREATE INDEX IF NOT EXISTS idx_missions_state_updated
    ON missions(state, updated_at);
CREATE INDEX IF NOT EXISTS idx_missions_tenant_device
    ON missions(tenant_id, device_id);

-- Storage boundary (2026-12-27 addendum): this database holds structured
-- state only - canonical Mission JSON/hash, steps/attempts/results, state
-- events and bounded delivery responses. Image/video/audio/log/rosbag bytes
-- never go into BLOB columns here; they belong to the filesystem spool /
-- object storage owned by the later artifact slice.

-- Ordered Mission steps; state is the latest step-level state.
CREATE TABLE IF NOT EXISTS mission_steps (
    mission_id   TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    step_id      TEXT NOT NULL,
    ordinal      INTEGER NOT NULL,
    capability   TEXT NOT NULL,
    risk         TEXT NOT NULL, -- read | write | stop | media | maintenance
    params_json  TEXT NOT NULL,
    timeout_s    INTEGER NOT NULL,
    retry_json   TEXT NOT NULL, -- {"max_attempts": int, "backoff_s": number}
    on_failure   TEXT NOT NULL, -- safe_pause | abort | continue
    artifacts_json TEXT NOT NULL DEFAULT '[]',
    -- pending | started | retrying | succeeded | failed | skipped
    state        TEXT NOT NULL DEFAULT 'pending',
    attempts     INTEGER NOT NULL DEFAULT 0,
    last_error   TEXT NOT NULL DEFAULT '',
    result_json  TEXT,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (mission_id, step_id)
);

-- Append-only attempt history (retries never overwrite prior attempts).
CREATE TABLE IF NOT EXISTS mission_step_attempts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id    TEXT NOT NULL,
    step_id       TEXT NOT NULL,
    attempt_no    INTEGER NOT NULL,
    -- started | succeeded | failed | retrying
    state         TEXT NOT NULL,
    error_code    TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    result_json   TEXT,
    started_at    TEXT NOT NULL,
    finished_at   TEXT
);

CREATE INDEX IF NOT EXISTS idx_step_attempts_mission_step
    ON mission_step_attempts(mission_id, step_id, attempt_no);

-- Append-only Mission state/event journal.
CREATE TABLE IF NOT EXISTS mission_events (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id   TEXT NOT NULL,
    -- received | rejected | accepted | persisted | started |
    -- step_started | step_succeeded | step_failed | retrying | skipped |
    -- safety_paused | completed | partial | failed | canceled | expired |
    -- cancel_requested | recovery_paused
    event_type   TEXT NOT NULL,
    state        TEXT NOT NULL DEFAULT '',
    step_id      TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    occurred_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_mission_events_mission
    ON mission_events(mission_id, seq);

-- Delivery idempotency record. Both message_id and idempotency_key identify
-- the same processed delivery; the canonical request hash distinguishes a
-- replay from a same-key/different-payload conflict (HTTP 409).
CREATE TABLE IF NOT EXISTS delivery_messages (
    message_id       TEXT PRIMARY KEY,
    idempotency_key  TEXT NOT NULL UNIQUE,
    tenant_id        TEXT NOT NULL DEFAULT '',
    operation        TEXT NOT NULL,
    -- sha256 of the exact accepted request envelope bytes; the Mission
    -- canonical bytes themselves live only in missions.canonical_bytes.
    payload_hash     TEXT NOT NULL,
    status_code      INTEGER NOT NULL,
    -- Bounded prior response copy required for idempotent replay.
    response_json    TEXT NOT NULL,
    mission_id       TEXT NOT NULL DEFAULT '',
    plan_id          TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_delivery_key
    ON delivery_messages(idempotency_key);
