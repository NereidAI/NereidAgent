-- 001_mission_delivery.down.sql
-- Roll back the Mission/delivery slice. Event/attempt/step rows are removed
-- first; schema_migrations (owned by the runner) keeps the version row
-- deletion to the migration runner.

DROP INDEX IF EXISTS idx_delivery_key;
DROP TABLE IF EXISTS delivery_messages;

DROP INDEX IF EXISTS idx_mission_events_mission;
DROP TABLE IF EXISTS mission_events;

DROP INDEX IF EXISTS idx_step_attempts_mission_step;
DROP TABLE IF EXISTS mission_step_attempts;

DROP TABLE IF EXISTS mission_steps;

DROP INDEX IF EXISTS idx_missions_tenant_device;
DROP INDEX IF EXISTS idx_missions_state_updated;
DROP TABLE IF EXISTS missions;
