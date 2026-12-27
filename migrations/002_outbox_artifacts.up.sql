-- 002_outbox_artifacts.up.sql
-- Durable outgoing event/audit outbox and local Artifact v1 metadata.
-- Structured metadata only: image/video/audio/log/rosbag bytes remain in the
-- filesystem spool named by NEREIDAGENT_ARTIFACT_SPOOL.

CREATE TABLE IF NOT EXISTS event_outbox (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id      TEXT NOT NULL UNIQUE,
    aggregate_key TEXT NOT NULL,
    seq           INTEGER NOT NULL,
    event_type    TEXT NOT NULL,
    mission_id    TEXT NOT NULL DEFAULT '',
    state         TEXT NOT NULL DEFAULT '',
    event_json    TEXT NOT NULL,
    -- pending | leased | acked | failed
    status        TEXT NOT NULL DEFAULT 'pending',
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT NOT NULL DEFAULT '',
    available_at  TEXT NOT NULL,
    leased_at     TEXT,
    acked_at      TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    UNIQUE (aggregate_key, seq)
);

CREATE INDEX IF NOT EXISTS idx_event_outbox_dispatch
    ON event_outbox(status, available_at, aggregate_key, seq);
CREATE INDEX IF NOT EXISTS idx_event_outbox_mission
    ON event_outbox(mission_id, seq);

CREATE TABLE IF NOT EXISTS audit_outbox (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    audit_seq    INTEGER NOT NULL UNIQUE,
    event_id     TEXT NOT NULL UNIQUE,
    audit_json   TEXT NOT NULL,
    record_hash  TEXT NOT NULL,
    -- pending | leased | acked | failed; the same ordered replay seam is used.
    status       TEXT NOT NULL DEFAULT 'pending',
    attempts     INTEGER NOT NULL DEFAULT 0,
    last_error   TEXT NOT NULL DEFAULT '',
    available_at TEXT NOT NULL,
    leased_at    TEXT,
    acked_at     TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_outbox_dispatch
    ON audit_outbox(status, available_at, audit_seq);

CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id          TEXT PRIMARY KEY,
    idempotency_key      TEXT UNIQUE,
    tenant_id            TEXT NOT NULL,
    device_id            TEXT NOT NULL,
    edge_id              TEXT NOT NULL,
    mission_id           TEXT NOT NULL DEFAULT '',
    job_id               TEXT NOT NULL DEFAULT '',
    step_id              TEXT NOT NULL DEFAULT '',
    kind                 TEXT NOT NULL,
    content_type         TEXT NOT NULL,
    size_bytes           INTEGER NOT NULL,
    sha256               TEXT NOT NULL,
    manifest_json        TEXT NOT NULL,
    local_path           TEXT NOT NULL,
    storage_provider     TEXT NOT NULL DEFAULT 'local-spool',
    storage_key          TEXT NOT NULL DEFAULT '',
    storage_status       TEXT NOT NULL DEFAULT 'pending',
    upload_id            TEXT NOT NULL DEFAULT '',
    chunk_size           INTEGER NOT NULL DEFAULT 0,
    received_chunks_json TEXT NOT NULL DEFAULT '[]',
    attempts             INTEGER NOT NULL DEFAULT 0,
    last_error           TEXT NOT NULL DEFAULT '',
    next_retry_at        TEXT NOT NULL,
    leased_at            TEXT,
    acked_at             TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_artifacts_dispatch
    ON artifacts(storage_status, next_retry_at);
CREATE INDEX IF NOT EXISTS idx_artifacts_mission
    ON artifacts(mission_id, step_id);
