# Durable Missions, Delivery Envelope and Deterministic Runner

Status: **Mission/delivery, local outbox/artifact, media executor and
dispatcher/retention slices landed in the current working tree on 2026-12-27
(Asia/Shanghai).** This document covers durable Mission intake, a stdlib SQLite
store with numbered migrations, the `nereid.delivery/v1` HTTP entry point,
idempotency, status/cancel, deterministic runner, and local media/maintenance
execution. The durable outgoing event/audit outbox, local Artifact v1
spool/manifest, explicit stoppable dispatcher seam and retention cleaner are
documented separately in [`outbox-artifacts.md`](outbox-artifacts.md). Real
Link/Edge network transport, chunk upload and real-robot verification remain
later cross-repo work.

Contract sources (read-only, owned by NereidPilot):

- `../NereidPilot/contracts/capabilities/mission-v1.schema.json` (`mission/v1`)
- `../NereidPilot/contracts/capabilities/delivery-envelope-v1.schema.json`
  (`nereid.delivery/v1`, operation-specific scopes)
- `../NereidPilot/contracts/capabilities/vectors/mission-examples.json`
  (`mission-examples-v1`)
- `../NereidPilot/contracts/capabilities/audit-event-v2.schema.json`

The Agent does not fork these contracts; `tests/test_delivery.py` and
`tests/test_mission_validation.py` consume the published vectors when the
sibling checkout exists and skip those specific cases with an explicit reason
otherwise.

## 1. Modules

| Module | Responsibility |
|---|---|
| `nereid_agent/missions/migrate.py` | Paired SQL migration discovery, up/down/status CLI, unknown-version refusal, WAL/FK pragmas |
| `migrations/001_mission_delivery.{up,down}.sql` | `missions`, `mission_steps`, `mission_step_attempts`, `mission_events`, `delivery_messages` |
| `migrations/002_outbox_artifacts.{up,down}.sql` | `event_outbox`, `audit_outbox`, `artifacts` (see [`outbox-artifacts.md`](outbox-artifacts.md)) |
| `nereid_agent/outbox/` | Ordered event/audit outbox, replay transport seam, Artifact v1 spool/manifest/upload boundary |
| `nereid_agent/missions/validator.py` | Mission v1 validation/normalization, budget default `50`, canonical bytes + `mission_hash` |
| `nereid_agent/missions/store.py` | SQLite data access, append-only attempts/events, idempotency rows, recovery queries |
| `nereid_agent/missions/states.py` | State/event vocabulary aligned to `mission-examples-v1` |
| `nereid_agent/missions/control.py` | Thread-safe cancel events/active registry + short-lived independent SQLite control connection |
| `nereid_agent/missions/runner.py` | Deterministic state machine, attempts/backoff, budget, failure policy, cancel compensation |
| `nereid_agent/missions/service.py` | Intake (persist-before-execute), status/cancel bodies, `recover_interrupted()` |
| `nereid_agent/missions/auth.py` | Framework-agnostic loopback/bearer transport authenticator |
| `nereid_agent/missions/delivery.py` | Framework-agnostic `nereid.delivery/v1` handler and scope table |
| `nereid_agent/capabilities/media_catalog.py` | Agent-local mirror of `media-capabilities/v1@1.0.0` (three media/maintenance ids) and parameter validation |
| `nereid_agent/media.py` | Testable media/maintenance executors, explicit per-device producer adapter registry, synthetic deterministic local producer |

## 2. Database migration and configuration

The route never auto-migrates a production database. Initialize the data
volume once:

```bash
export NEREIDAGENT_MISSION_DB=/app/data/missions.db
python -m nereid_agent.missions.migrate status --db "$NEREIDAGENT_MISSION_DB"
python -m nereid_agent.missions.migrate up     --db "$NEREIDAGENT_MISSION_DB"
python -m nereid_agent.missions.migrate down --target 1 --db "$NEREIDAGENT_MISSION_DB"  # roll back 002 only
```

`status` prints `current`/`latest`/`pending`. A database recording a migration
version this build does not ship fails closed with
`UnknownDatabaseVersion` (`database records migration version(s) ... not shipped
by this build`). Opening an unmigrated/missing DB via `MissionStore.open`
raises `MigrationError` with the exact `migrate up` command; `main.py` logs the
same guidance and returns HTTP 503 from the Mission routes while all
pre-existing routes keep working.

Environment variables (also documented in `.env.example`):

| Variable | Default | Meaning |
|---|---|---|
| `NEREIDAGENT_MISSION_DB` | `/app/data/missions.db` | SQLite path; WAL sidecar files (`-wal`, `-shm`) live next to it; migration 002 adds outbox/artifact tables |
| `NEREIDAGENT_ARTIFACT_SPOOL` | `/app/data/artifacts` | Local Artifact v1 byte spool; see [`outbox-artifacts.md`](outbox-artifacts.md) |
| `NEREIDAGENT_MEDIA_PRODUCER` | _unset_ | Empty keeps media/maintenance fail-closed. The only shipped value is `local-deterministic` (clearly synthetic local test producer, never hardware evidence) |
| `NEREIDAGENT_LOCAL_MEDIA_DEVICES` | _empty_ | Comma-separated explicit device ids (or `*`) allowed to use `local-deterministic` |
| `NEREIDAGENT_ARTIFACT_RETENTION_DAYS` | `7` | Local-spool retention window for uploaded `standard` artifacts once the cleaner is invoked |
| `NEREIDAGENT_ARTIFACT_EVIDENCE_RETENTION_DAYS` | `90` | Retention window for uploaded `evidence` artifacts |
| `NEREIDAGENT_ARTIFACT_EPHEMERAL_RETENTION_DAYS` | `1` | Retention window for uploaded `ephemeral` artifacts |
| `NEREIDAGENT_ARTIFACT_CLEANUP_LOCAL_SPOOL` | `false` | Opt-in to deleting bytes for `storage.provider=local-spool`; default keeps authoritative local bytes |
| `NEREIDAGENT_EDGE_TOKEN` | _unset_ | Shared bearer secret for non-loopback callers of the delivery/status/cancel routes |
| `NEREIDAGENT_TRUST_LOOPBACK` | `true` | Set `false` to require the bearer even from `127.0.0.1`/`::1` |
| `NEREIDAGENT_MIGRATIONS_DIR` | repo `migrations/` | Override the paired-SQL directory (tests/packaging) |

SQLite is opened with `PRAGMA journal_mode=WAL`, `foreign_keys=ON` and
`busy_timeout=30000`; the store serializes shared-connection use with a
reentrant lock because the EdgeX route invokes handlers in worker threads.

## 3. HTTP surface (thin EdgeX custom-route wiring in `main.py`)

| Route | Body | Returns |
|---|---|---|
| `POST /api/v3/agent/delivery` | one `nereid.delivery/v1` envelope | `202` for `agent.mission`, `200` for `agent.plan`, `501` for authenticated-but-deferred `agent.event`/`artifact.upload` |
| `POST /api/v3/agent/missions/status` | `{"mission_id": "...", "include_events": false}` | structured Mission snapshot |
| `POST /api/v3/agent/missions/cancel` | `{"mission_id": "...", "reason": "..."}` | terminal/current snapshot after cooperative cancel |

All three require loopback trust or
`Authorization: Bearer <NEREIDAGENT_EDGE_TOKEN>` from a non-loopback peer;
failures map to `401 {"code":"unauthorized", ...}`. Mission-domain errors map
to their typed HTTP status (`404 mission_not_found`, `409
idempotency_conflict`/`invalid_mission_state`, `422 invalid_mission`, `403
forbidden_scope`, `400 invalid_delivery_envelope/delivery_expired`).

### Operation scopes (normative exact match)

| `operation` | Required `auth.scope` |
|---|---|
| `agent.plan` | `agent.plan.invoke` |
| `agent.mission` | `agent.mission.invoke` |
| `agent.event` | `agent.event.write` |
| `artifact.upload` | `artifact.write` |

`auth.mode` must be `link_machine_bearer`; `auth.cloud_decision_ref` must be a
string. Timestamps must be timezone-aware ISO-8601, `expires_at > issued_at`,
and the envelope must not be expired relative to the server clock.

### Wrapper rules

- `agent.mission`: `payload` is the **direct** Mission object. A nested
  `{"mission": ...}` or `{"plan": ...}` wrapper is rejected with
  `mission_wrapper_forbidden` (matches
  `DELIVERY-V1-MISSION-WRONG-WRAPPER-01`).
- `agent.plan`: direct Plan objects are accepted; the legacy nested
  `{"plan": {...}}` object is the only compatibility wrapper and emits both a
  free-text `legacy_plan_wrapper` audit event and a structured
  `audit_event` with `result="legacy_plan_wrapper"`.

### Response body (common fields)

```json
{
  "delivery_version": "nereid.delivery/v1",
  "message_id": "…",
  "idempotency_key": "…",
  "operation": "agent.mission",
  "tenant_id": "…", "device_id": "…", "gateway_id": "…",
  "correlation": { },
  "replayed": false,
  "auth_mode": "link_machine_bearer",
  "auth_principal": "loopback|edge_bearer|test",
  "status": "accepted",
  "state": "completed",
  "mission_id": "…",
  "canonical_hash": "<sha256>",
  "calls_used": 2,
  "steps": [ ]
}
```

HTTP `202` means **delivery accepted**; `state` reports the actual inline
runner state and acceptance never implies completion.

## 4. Persistence and canonical Mission hash

Before the first capability call, intake persists in one transaction:

- the exact canonical accepted Mission bytes (`missions.canonical_bytes`,
  deterministic `nereid-canonical-json/v1` profile from
  `nereid_agent.capabilities.canonical`) and `canonical_hash` (SHA-256 hex,
  the durable `mission_hash`);
- the normalized package text (`mission_json`) plus parsed
  `correlation`/`authorization`/`budget`/`policy` columns and `grant_id`;
- ordered `mission_steps`;
- `received`/`accepted`/`persisted` events in `mission_events`.

The accepted package is never mutated in place; validation deep-copies it and
fills only `budget.max_capability_calls = 50` when omitted (the committed
schema marks the field required; the Agent boundary is intentionally lenient
here). Append-only `mission_step_attempts` preserve every retry with error
code/message/result and timestamps.

`delivery_messages` stores `message_id` (PRIMARY KEY), unique
`idempotency_key`, `payload_hash` (SHA-256 of the canonical complete envelope),
status code and the bounded prior response needed for replay plus
`mission_id`/`plan_id`. It does **not** duplicate the Mission canonical bytes.

### Storage boundary

The database holds structured state only: canonical JSON/hash, steps,
attempts/results, events and bounded delivery responses. Image/video/audio/
log/rosbag bytes must never be added as BLOB columns; those belong to the
filesystem spool/object storage owned by the later artifact slice.

### Idempotency semantics

- Same `message_id` **or** same `idempotency_key` with the same
  `payload_hash`: the stored status/body is returned with `"replayed": true`;
  nothing is re-executed.
- Same key/id with a different `payload_hash`: `409 idempotency_conflict`.
- Expired, malformed, unauthenticated, wrong-scope or invalid payloads are
  rejected and create no Mission/execution.

## 5. Mission validation and state machine

Validation enforces `mission_schema_version == "mission/v1"`, all required
top-level fields, `work_authority.product == "nereidfleet"`, timezone-aware
`issued_at`/`deadline` with `deadline > issued_at`, and:

- `authorization.result == "allow"`, non-empty `decision_id`, integer
  `decision_version >= 0`, non-empty `grant_id`; `trace_ref` must be a string
  and may be `""` only as an explicit empty trace;
- `budget.max_duration_s` positive; `max_capability_calls` positive default 50;
- `policy.on_step_failure ∈ {safe_pause, abort}`, booleans and retry bounds;
- non-empty unique ordered `steps`; `risk ∈ read|write|stop|media|maintenance`
  (`safety` absent); positive `timeout_s`; `retry.max_attempts >= 0`,
  `backoff_s >= 0`; `on_failure ∈ safe_pause|abort|continue`.

Hard safety rule: `emergency_stop` and any `emergency_stop.*` capability, and
any step with `risk: safety`, are rejected with stable codes
`emergency_stop_forbidden` / `safety_risk_forbidden` **before** other
validation (so the Pilot forbidden vector matches even when its authorization
is `deny`). The only emergency path remains
`POST /api/v3/agent/emergency-stop` (`DcProvider.emergency_stop_all`).

Catalog binding is fail-closed against two published mirrors:

- `robot-capabilities/v1@1.0.0` (`nereid_agent/capabilities/catalog.py`) —
  the nine read/write/stop/safety capabilities; step risk must match the
  catalog class and `safety` is forbidden in Mission steps.
- `media-capabilities/v1@1.0.0`
  (`nereid_agent/capabilities/media_catalog.py`) — exactly
  `media.capture_still` (`media`), `media.record_clip` (`media`) and
  `artifact.collect_logs` (`maintenance`). A media/maintenance step is
  accepted only for one of these ids **and** when its `risk` matches the
  published class; any unknown `media.*` / `artifact.*` id (for example
  `media.fake_brand_upload`) is rejected.

The Pilot vector `MISSION-V1-MIXED-01` uses `media.capture_still`, which is
recognized and parameter-validated via the media mirror. The three media /
maintenance ids execute through `nereid_agent.media.MediaExecutor`, which
spools real files through `ArtifactStore.store_bytes` and emits real Artifact
v1 manifests with Mission/step/correlation metadata. Execution is explicit and
fail-closed: a device/capability without a registered `MediaProducer` adapter
fails with `media_adapter_unavailable` and writes no artifact or fabricated
capture evidence. `DeterministicLocalMediaProducer` is a clearly marked
synthetic local producer for tests/offline demos, enabled in `main.py` only by
explicit `NEREIDAGENT_MEDIA_PRODUCER=local-deterministic` plus an explicit
`NEREIDAGENT_LOCAL_MEDIA_DEVICES` list; it is not a real camera/video/log
hardware producer. A parity test compares the mirror's
coordinate/version/ids/classes against
`../NereidPilot/contracts/capabilities/media-capabilities-v1.json` when the
sibling checkout exists; the local mirror tests run standalone.
`validate_mission(..., strict_catalog=True)` restricts binding to the robot
catalog only (owner-review mode).

States: `received | rejected | accepted | started | safety_paused | completed
| partial | failed | canceled | expired`; step states `pending | started |
retrying | succeeded | failed | skipped`. The runner:

- checks cancellation and deadline before each step;
- checks `budget.max_capability_calls` before every provider call (each
  attempt increments `calls_used`); exhaustion applies Mission policy
  (`safe_pause` → `safety_paused` with `pause_reason=budget_exhausted`,
  `abort` → `failed`);
- runs `max_attempts + 1` total attempts; injected test sleepers record the
  exact backoff calls, while the default real backoff is an
  **event-interruptible wait** on the Mission's cancel event so cancellation
  wakes a retry delay immediately (tests never really sleep);
- terminal step failure: `abort` → Mission `failed`; `continue` → step
  `failed`, later steps proceed, Mission ends `partial`; `safe_pause` →
  Mission `safety_paused`, unless `policy.allow_skip=true`, in which case the
  step is `skipped` and execution continues to a `partial` result;
- writes events for every transition; succeeded steps are skipped on resume.

### Mission grant bridge to `DcProvider`

The runner builds provider context server-side
(`build_mission_context`) with the Mission correlation ids,
`mission_version="mission/v1"`, `grant_id` and the internal marker
`mission_grant_verified=True`. In `DcProvider._invoke_capability`, an ordinary
write with this verified grant skips the interactive one-time confirmation
token, while the canonical hash/binding computation, the mandatory Sage gate,
the audit record (now carrying `grant_id`, `mission_id`, `step_id`,
`mission_version`) and the `locomotion.stop` permit-on-unavailable behaviour
all remain unchanged. JSON clients can never set the marker: provider context
is constructed only by the runner and underscore-prefixed tool *args* are
stripped by `DcProvider.call`.

### Cancel and the non-blocking control plane

Cancellation is cooperative and the control plane must never queue behind a
long device call. `MissionControl` (owned by `MissionService`, shared with the
runner) provides:

- a thread-safe sticky `threading.Event` per Mission that the runner checks
  between steps and attempts and waits on during retry backoff;
- an in-process active-run registry (`mark_active`/`mark_inactive` around
  `MissionRunner.run`);
- a **short-lived independent SQLite control connection** per cancel request
  (WAL + `busy_timeout`), so the durable `cancel_requested` flag and
  `cancel_requested` event commit without taking the runner-held main store
  lock. The durable commit happens before the in-process event is set,
  closing the backoff-wake/finalize race.

`MissionService.cancel(mission_id)` semantics:

- **Runner active in this process:** persist the cancel request/event through
  the control connection, set the event, and return the current structured
  snapshot immediately (`cancel_accepted: true`, `active_runner: true`,
  typically still `state: started`). The HTTP/cancel thread performs **no**
  device compensation; the runner observes the signal as soon as the in-flight
  call returns, skips later steps, reaches `canceled`, and runs the existing
  best-effort compensation itself.
- **No active runner:** the previous synchronous behaviour is preserved —
  under the main lock the service finalizes immediately with best-effort
  compensation through the provider under the grant context:
  `navigation.cancel` (using the step/result `goal_id` when known) then
  `locomotion.stop`; compensation errors are recorded in the canceled event
  payload and never raise.
- **Unknown `mission_id`:** the control connection raises `MissionNotFound`
  (HTTP 404) promptly, even while another Mission's runner holds the main
  lock.

A threaded regression (`test_cancel_does_not_block_behind_running_executor`)
blocks the first executor call on a test Event, asserts cancel returns in
under two seconds with no deadlock, releases the call, and verifies the
second step never runs, the Mission reaches `canceled`, and the runner invokes
`navigation.cancel` + `locomotion.stop` under the grant context.
`test_cancel_interrupts_retry_backoff_via_event` verifies cancel wakes a
30-second real backoff wait immediately with only the first attempt recorded.

### Trust boundary: transport peer vs Mission authorization vs Sage

The three layers are intentionally distinct and must not be conflated:

1. **Transport/Edge peer authentication** — loopback trust or
   `Authorization: Bearer <NEREIDAGENT_EDGE_TOKEN>`
   (`EdgeTokenAuthenticator`) proves the *network peer* may call the local
   Agent routes. It is not a cloud signature and not per-Mission authorization.
2. **Mission `authorization` block** — intake structurally validates
   `result == "allow"`, a non-empty `decision_id`, a valid non-negative
   `decision_version`, a non-empty `grant_id`, and a string `trace_ref` (empty
   string only as an explicit empty trace). The Agent trusts this block as
   contract input; this slice does **not** cryptographically verify cloud grant
   signatures or tokens.
3. **Capability execution** — ordinary write capabilities still pass through
   the existing provider canonical-hash/binding computation, the mandatory
   Sage re-evaluation gate, and the audit path (now correlated with
   tenant/session/run/work/work-set/job/mission/plan/step/grant ids and
   `mission_version="mission/v1"`). The verified Mission grant only suppresses
   the *interactive one-time confirmation token*; it never bypasses Sage,
   canonical binding, audit, the emergency-stop boundary, or the
   `locomotion.stop` permit-on-unavailable rule.

Cryptographic verification of cloud grants/signatures, mTLS/Link machine
identity, and full Link-scoped authorization remain part of the later
Link/Edge transport slice and are **not** described as complete here.

## 6. Restart recovery (conservative)

`MissionService.recover_interrupted()` lists unfinished Missions:

- `started` Missions are moved to `safety_paused` with
  `pause_reason="restart_recovery_requires_status_reconciliation"` plus
  `recovery_paused`/`safety_paused` events, because an in-flight device
  command cannot be proven idempotent/status-checked after a process restart.
  They are **not** blindly re-executed; an operator reconciles device status
  and may explicitly resume via `MissionService.run_mission(id)`.
- `accepted` Missions (never started) are returned in `{"runnable": [...]}`
  and may be executed by an explicit runner call.

Automatic startup resume is intentionally disabled. `main.py` opens/checks the
database but does not run recovery or migrations on boot.

## 7. Retention boundary

The local Artifact spool retention cleaner is implemented on `ArtifactStore`:

- `ArtifactRetentionPolicy` configures per-class retention (`standard`,
  `evidence`, `ephemeral`) and defaults to 7/90/1 days; `from_env()` reads the
  `NEREIDAGENT_ARTIFACT_*` variables listed in §2.
- `ArtifactStore.cleanup_uploaded_spool(policy)` (alias
  `apply_retention_policy`) deletes only bytes for rows with
  `storage_status='available'` and a durable upload acknowledgement
  (`acked_at`) older than the configured window.
- Pending, failed and uploading artifacts are never selected regardless of age;
  `storage.provider=local-spool` is treated as authoritative remote storage and
  retained unless `NEREIDAGENT_ARTIFACT_CLEANUP_LOCAL_SPOOL=true`.
- Database manifests and event/audit references remain intact after local copy
  deletion so the remote storage key/hash stays resolvable.

Mission/terminal-row and outbox compaction remain a future operator policy:
retain terminal Missions and their steps/attempts/events plus idempotency rows
for the audit/evidence window (suggested 90 days, operator policy); never
age-purge `safety_paused` Missions until reconciled. The recommended future
hook remains `MissionStore.purge_terminal(older_than,
keep_unacknowledged=True)`.

## 8. Verification

```bash
make verify PYTHON=/tmp/opencode/nereidagent-venv/bin/python
# 191 passed

# Focused media executor/artifact production suite:
/tmp/opencode/nereidagent-venv/bin/python -m pytest -q \
  tests/test_media_executor.py tests/test_artifact_spool.py
# 18 passed

# Focused dispatcher/recovery/stop suite:
/tmp/opencode/nereidagent-venv/bin/python -m pytest -q \
  tests/test_dispatcher.py tests/test_event_outbox.py tests/test_audit_outbox.py
# 20 passed

# Concurrency cancel regression (threaded):
/tmp/opencode/nereidagent-venv/bin/python -m pytest -q \
  tests/test_mission_runner.py -k 'cancel_does_not_block_behind_running_executor \
  or cancel_interrupts_retry_backoff_via_event'
# 2 passed

# Migration CLI:
/tmp/opencode/nereidagent-venv/bin/python -m nereid_agent.missions.migrate \
  status --db /tmp/opencode/missions.db
```

Tests use temporary SQLite DBs, fake/in-memory executors and backends, a
scripted Sage allow verdict, an injectable sleeper/clock, real `threading`
Events for the cancel-control regression and dispatcher start/stop, and no
live robot, network or EdgeX SDK. `tests/test_main_import.py` continues to
cover the real `main.py` import (EdgeX SDK installed in the private venv). The
two threaded cancel tests were additionally stress-run 25 times in a loop with
no failure or deadlock.

## 9. Deferred to the next slices (handoff)

1. **Remote outbox/artifact transport**: the local durable outbox, audit
   dual-write, Artifact v1 spool/manifest, explicit stoppable
   `OutboxDispatcher` seam, upload-completion/failure events and retention
   cleaner are implemented; see [`outbox-artifacts.md`](outbox-artifacts.md).
   The real authenticated Link/Edge event ingress, chunked artifact upload,
   remote ack mapping and outbox/mission compaction remain follow-up work.
   Inbound `agent.event` / `artifact.upload` delivery still returns `501` at
   the existing route boundary until the Link/Edge contract lands.
2. **Media/artifact executors**: the local/testable executors for the three
   catalogued capabilities (`media.capture_still`, `media.record_clip`,
   `artifact.collect_logs`) produce real Artifact v1 manifests/spool bytes and
   emit artifact refs on `mission.step.succeeded`; missing producer adapters
   fail closed. A real device/camera/video/log producer adapter still needs
   hardware integration; the shipped deterministic local producer is synthetic
   test/offline output only.
3. **Link/Edge transport and cryptographic trust**: deliver outbox events and
   receive `nereid.delivery/v1` envelopes over NereidLink northbound rather
   than only the local HTTP route; map Link machine identity to the same
   `link_machine_bearer` scope table; add cryptographic verification of cloud
   grants/signatures and full Link machine-identity/scopes (the current
   bearer/loopback check authenticates only the local transport peer).
   Inbound `agent.event` and `artifact.upload` stay authenticated-but-`501`.
4. **Real-device verification**: exercise cancel compensation (including a
   genuinely in-flight navigation goal), artifact capture/upload and the grant
   bridge against the EdgeX backend with the two-brand adapters on the lab
   cluster; the current gate proves concurrency, persistence and retry with
   threads, temp spools and fakes only.
5. **Contract hygiene**: the media mismatch is resolved by the published
   `media-capabilities/v1@1.0.0` mirror; if Pilot later adds more media or
   maintenance ids, extend `nereid_agent/capabilities/media_catalog.py` and
   the parity test in the same change.
