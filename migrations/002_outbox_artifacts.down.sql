-- 002_outbox_artifacts.down.sql
-- Roll back only outbox/artifact tables introduced by migration 002.
-- schema_migrations is owned by the migration runner and is not modified here.

DROP INDEX IF EXISTS idx_artifacts_mission;
DROP INDEX IF EXISTS idx_artifacts_dispatch;
DROP TABLE IF EXISTS artifacts;

DROP INDEX IF EXISTS idx_audit_outbox_dispatch;
DROP TABLE IF EXISTS audit_outbox;

DROP INDEX IF EXISTS idx_event_outbox_mission;
DROP INDEX IF EXISTS idx_event_outbox_dispatch;
DROP TABLE IF EXISTS event_outbox;
