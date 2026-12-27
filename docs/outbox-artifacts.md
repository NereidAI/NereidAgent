# Durable event/audit outbox and local Artifact v1 spool

This document describes the Agent-local durable half of contract §§8–10
(`agent-event/v1`, `artifact/v1`, `audit-event-v2`) and prompt sections 4.8–4.9.
It is an **outgoing** persistence/replay boundary: the Agent stores events,
audit records, artifact manifests and bytes before an injected transport/uploader
forwards them. It adds an explicitly started, stoppable local dispatcher seam,
media/maintenance artifact executors and a spool retention cleaner, but no
northbound HTTP pull routes or real NereidLink/Edge network client; `main.py`
never auto-starts the background dispatcher.

## 1. Migration 002

Paired SQL files:

- `migrations/002_outbox_artifacts.up.sql`
- `migrations/002_outbox_artifacts.down.sql`

Tables:

| Table | Purpose |
|---|---|
| `event_outbox` | Ordered `nereid.event/v1` envelopes; unique `event_id` and `UNIQUE(aggregate_key, seq)` |
| `audit_outbox` | Complete audit-v2 JSON, global `audit_seq`, stable audit `event_id`, record hash and replay status |
| `artifacts` | Artifact v1 manifest JSON, local spool path, SHA-256/size, upload/chunk/retry state |

Migration `001` is unchanged. The down migration drops only the three `002`
tables/indexes and leaves `schema_migrations` alone; the migration runner
removes version row `2`.

```bash
PY=/tmp/opencode/nereidagent-venv/bin/python
$PY -m nereid_agent.missions.migrate up     --db /tmp/opencode/outbox-demo/missions.db
$PY -m nereid_agent.missions.migrate status --db /tmp/opencode/outbox-demo/missions.db
$PY -m nereid_agent.missions.migrate down --target 1 --db /tmp/opencode/outbox-demo/missions.db
$PY -m nereid_agent.missions.migrate up     --db /tmp/opencode/outbox-demo/missions.db
```

The Agent still does not auto-migrate at route startup. If the database is
missing or older than the code, Mission/outbox routes remain disabled with the
existing migration 503 while JSONL audit and non-Mission routes continue.

## 2. Event outbox

Public package: `nereid_agent.outbox`.

Main seams:

- `normalize_agent_event(envelope, ...)` — validates the local operational
  subset of `agent-event-v1.schema.json`: `event_version == "nereid.event/v1"`,
  the published `event_type` enum, source product/device/edge, tenant,
  correlation object, optional canonical hash/risk, and artifact refs.
- `EventOutboxStore.append_event(envelope, commit=True, ...)` — normalizes,
  rejects duplicate `event_id` with a conflicting body, assigns the next
  monotonic sequence for the aggregate, and persists before returning.
- `EventOutboxStore.list_pending(limit=...)`.
- `EventOutboxStore.claim_pending(limit=..., aggregate_key=None)`.
- `EventOutboxStore.mark_acked(event_id)`.
- `EventOutboxStore.mark_failed(event_id, error, next_attempt_at=None)`.
- `EventOutboxStore.replay_pending(transport, limit=100, ...)`.

Aggregate ordering:

- `mission:<mission_id>` when the event carries a Mission id;
- `agent:<edge_id>` otherwise.

Each aggregate has its own gapless `seq`. A claim returns the first unacked due
head per aggregate. A failed or leased earlier event blocks later events for the
same aggregate until it is acknowledged; after a successful head is acked,
`replay_pending` claims and sends the next event in that aggregate within the
same drain. Other aggregates are independent.

Idempotency keys are the persisted `event_id` and `(aggregate_key, seq)`.
A repeated `append_event` with the same `event_id` and canonical body returns
the existing row without adding another sequence. Claims are leases: a crashed
dispatcher can leave a row `leased`, so after `lease_duration_s` (default 300
seconds) a new process may reclaim it. The fake transport tests prove failed
attempts and stale leases can be replayed after reopening the database and
acked events are never sent twice. `OutboxDispatcher` passes an exponential
failure-backoff callback (default base 1 s, capped 300 s, configurable) to the
existing `EventOutboxStore.replay_pending` seam.

### No bytes in events

Canonical event JSON is limited to 65,536 UTF-8 bytes by default
(`DEFAULT_MAX_EVENT_BYTES`). Recursive obvious inline-byte keys
(`content_base64`, `data_base64`, `bytes`, `content_bytes`) are rejected.
Artifacts are represented only by `artifact_refs` metadata: id, kind, content
type, size, SHA-256 and non-secret storage key/reference.

## 3. Mission lifecycle wiring

`MissionStore.add_event(...)` now writes, in one SQLite transaction:

1. the existing append-only `mission_events` journal row; and
2. the corresponding `event_outbox` envelope.

`insert_mission_with_steps(...)` writes the Mission/steps plus the initial
`received` and `accepted` journal/outbox rows in its insertion transaction.
The service then adds `persisted`; there is no crash window in which the Mission
is committed without an initial durable event.

Internal journal names map to normative event types:

| Internal event | `event_type` |
|---|---|
| `received` | `agent.accepted` |
| `accepted` | `mission.accepted` |
| `persisted` | `mission.persisted` |
| `started` | `mission.started` |
| `step_started` | `mission.step.started` |
| `step_succeeded` | `mission.step.succeeded` |
| `step_failed` | `mission.step.failed` |
| `retrying` | `mission.step.retrying` |
| `skipped` | `mission.step.skipped` |
| `safety_paused` | `mission.safety_paused` |
| `completed` | `mission.completed` |
| `partial` | `mission.partial` |
| `failed` | `mission.failed` |
| `canceled` | `mission.canceled` |
| `expired` | `mission.expired` |

The internal-only `cancel_requested` and `recovery_paused` journal rows remain
local diagnostics; the normative terminal transition is emitted as
`mission.canceled` or `mission.safety_paused`.

The mapper fills source/tenant/correlation from the persisted Mission, includes
`mission_id`, state, `step_id`, capability, risk and canonical hash, loads the
step result from the successful attempt, and converts error payloads to
`{code, message}`. Empty canonical hashes are allowed by the schema.

## 4. Audit outbox and JSONL compatibility

`confirm.Manager` keeps its existing JSONL behavior and now accepts an optional
`audit_sink` constructor argument or `set_audit_sink(...)`. In `main.py`, after
the migrated Mission database opens successfully, the sink is connected to
`EventOutboxStore.insert_audit_record`.

When configured, each `audit_event(...)` call:

1. appends and fsyncs the same JSONL line as before;
2. inserts the complete audit-v2 record into `audit_outbox`;
3. inserts an `audit.record` envelope into `event_outbox`;

with the audit/outbox rows in one SQLite transaction. The full audit-v2 field
set remains available as JSON, including correlation ids, tool/capability,
canonical hash, risk, catalog/mission versions, decision id/version,
`token_present`, grant id, result, error code, redacted `wire_reference`, and
artifact refs.

Raw `token`, `access_token`, `authorization`, `password`, `secret`, `api_key`,
`cookie`, and `set_cookie` top-level fields are rejected by the durable sink.
`token_present` remains a boolean and no token value is written. When no sink is
configured (unit tests and lightweight deployments), JSONL remains unchanged and
no SQLite database is required. If Mission/outbox migration is unavailable, the
old JSONL audit path still works and application startup does not crash.

`audit_outbox` has its own global `audit_seq`; the corresponding event uses the
stable id `audit-000001` style and replays through the same ordered event
dispatcher. Claim, acknowledgement and failure transitions on that
`audit.record` event are transactionally mirrored to the matching
`audit_outbox.status`, lease/attempt, timestamp and error fields.

## 5. Artifact spool and manifest

Public seams:

- `ArtifactSpool(root)` — safe artifact-id validation, atomic temp-file write,
  streaming SHA-256/size, fsync and containment-checked reads.
- `ArtifactStore(conn, spool_root, ...)` — manifest repository and dispatch.
- `ArtifactStore.store_bytes(content, ...)`.
- `ArtifactStore.get_manifest(artifact_id)`.
- `ArtifactStore.open_bytes(artifact_id)`.
- `ArtifactStore.list_pending(limit=...)`.
- `ArtifactStore.begin_upload(artifact_id, upload_id, chunk_size)`.
- `ArtifactStore.mark_chunk_received(artifact_id, chunk_index, total_chunks=None)`.
- `ArtifactStore.dispatch_pending_artifacts(uploader, limit=...)`.
- `ArtifactUploader` Protocol: `upload(manifest, file_obj) -> receipt | None`.
- `LocalSpoolUploader`, a no-network local receipt useful for tests/local
  closed loops.

### Spool layout

```text
$NEREIDAGENT_ARTIFACT_SPOOL/
  <artifact_id>/
    <sha256>.bin
```

`artifact_id` must match `[A-Za-z0-9][A-Za-z0-9._-]{0,127}` and is resolved
under the spool root; `../` traversal and caller-controlled filenames are
rejected. The final filename is content-hash addressed, not caller supplied.
The default root is `/app/data/artifacts`, reusing the existing `/app/data`
volume. `NEREIDAGENT_ARTIFACT_SPOOL` overrides it for tests and non-container
runs.

### Manifest

`store_bytes` builds the exact `nereid.artifact/v1` object:

- `artifact_version`, `artifact_id`;
- tenant/device/edge;
- `correlation`;
- optional `mission_id`, `job_id`, `step_id`;
- generic `kind`: `image | video | audio | log | rosbag | report | other`;
- `content_type`, `size_bytes`, `sha256`, `created_at`;
- `retention_class`: `standard | evidence | ephemeral`;
- `storage: {provider: "local-spool", key, status: "pending"}`;
- `upload: {upload_id: "", chunk_size: 0, received_chunks: []}`.

Spooling and uploading are separate durable states. After bytes are durable
and hashed, the artifact row commits with `storage.status: pending`; no
`artifact.available` event is emitted yet. After an uploader returns a receipt
whose `sha256` and `size_bytes` match the local manifest, the row transitions
to `available` and one `artifact.available` outbox event commits in the same
transaction. A failed upload records attempts/backoff/sanitized error and
commits one `artifact.upload_failed` event in the failure transaction. Both
events contain metadata and hash refs only, never bytes. Storing an artifact
also writes an audit-v2 record through the optional auditor connected in
production; its `artifact_refs` contain id, kind, content type, size, hash and
storage reference, never bytes or signed URL secrets. Audit correlation fields
come from the Mission/step context when provided by the media executor.

### Idempotency and conflict

- Same explicit `artifact_id` + same SHA-256/size returns the existing manifest.
- Same `artifact_id` with different bytes raises `ArtifactConflict`.
- Same `idempotency_key` reused for another artifact raises `ArtifactConflict`.
- Local spool bytes remain until upload completion and receipt hash/size
  verification. Retention cleanup is a separate explicit policy described
  below; failed/pending/uploading rows are never selected for cleanup.

### Media/maintenance artifact executors

`nereid_agent.media.MediaExecutor` executes the three catalogued capabilities
(`media.capture_still`, `media.record_clip`, `artifact.collect_logs`) from
Mission steps. It validates params against the media catalog mirror, resolves
an explicitly registered per-device `MediaProducer` adapter (exact device id or
explicit `*` wildcard), writes produced bytes through `ArtifactStore.store_bytes`,
and returns real Artifact v1 manifests plus metadata-only `artifact_refs` in the
step result/event. Mission id, job id, step id, tenant/device/edge and the
Mission correlation ids are persisted on the manifest/audit record.

- Missing capability/risk mismatch/unknown params/no producer adapter all fail
  closed (`media_adapter_unavailable` or validation error) before any artifact
  or provider call.
- `DeterministicLocalMediaProducer` is a synthetic local test/offline producer:
  outputs carry an explicit synthetic marker and results include
  `producer="deterministic-local", synthetic=true`. It is never presented as
  real camera/video/log hardware evidence. `main.py` enables it only for
  explicit `NEREIDAGENT_LOCAL_MEDIA_DEVICES` when
  `NEREIDAGENT_MEDIA_PRODUCER=local-deterministic`; otherwise execution stays
  fail-closed. Production hardware producers must implement the same
  `MediaProducer` protocol and be registered for the device.

### Retention cleaner

`ArtifactRetentionPolicy` is configurable per retention class
(`standard`/`evidence`/`ephemeral`, default 7/90/1 days) and has
`from_env()` reading `NEREIDAGENT_ARTIFACT_RETENTION_DAYS`,
`NEREIDAGENT_ARTIFACT_EVIDENCE_RETENTION_DAYS`,
`NEREIDAGENT_ARTIFACT_EPHEMERAL_RETENTION_DAYS` and the opt-in
`NEREIDAGENT_ARTIFACT_CLEANUP_LOCAL_SPOOL=false`.

`ArtifactStore.cleanup_uploaded_spool(policy)` (alias
`apply_retention_policy`) only considers rows with `storage_status='available'`
and a durable `acked_at` timestamp older than the class window. Pending,
failed and uploading artifacts are never deleted regardless of age.
`storage.provider=local-spool` is treated as authoritative object storage and
retained unless explicitly opted in. Only the local spool copy is removed; the
DB manifest and remote storage reference remain for events/audit resolution.

### Resumable upload metadata and retry

`begin_upload` records a provider upload/session id and declared chunk size,
sets `storage_status='uploading'`, and establishes the same reclaimable
`leased_at` lease used by dispatch recovery. `mark_chunk_received` validates
non-negative indices, rejects duplicates, and rejects indices outside a known
`total_chunks` range. This is durable manifest state only; it does not invent a
Link HTTP chunk protocol.

`dispatch_pending_artifacts`:

1. claims due `pending`/`failed` artifacts and marks them `uploading`;
2. opens the local hash-addressed file;
3. calls the injected `ArtifactUploader`;
4. requires a receipt with matching `sha256` and `size_bytes` (fail closed if
   absent/mismatched), ignores unknown fields such as `signed_url`, and rejects
   secret-bearing/signed-URL `storage_key` values;
5. marks `available`, stores the provider key/upload metadata and `acked_at`,
   and appends the `artifact.available` outbox event in the success transaction;
6. records `attempts`, sanitized `last_error` (URL query/bearer secrets
   redacted), exponential `next_retry_at` and appends an `artifact.upload_failed`
   outbox event in the failure transaction. A stale `uploading` claim older than
   the configurable 300-second lease is also reclaimable after a process crash.

A failed or crash-leased artifact remains replayable after reopening the
database/spool. The fake uploader tests show two attempts against one
idempotent remote object key and no duplicate object.

## 6. Explicit replay/dispatch and stoppable dispatcher seam

No thread or timer is started by `main.py`. Existing explicit Python APIs stay
compatible and production object graph wiring makes them available after
migration:

```python
mission_service.store.outbox.replay_pending(transport)
mission_service.artifact_store  # ArtifactStore wired in App.create_and_run
mission_service.artifact_store.dispatch_pending_artifacts(uploader)
mission_service.artifact_store.cleanup_uploaded_spool(
    ArtifactRetentionPolicy.from_env()
)
```

For controlled local/edge operation, inject a transport and/or uploader into
`nereid_agent.outbox.OutboxDispatcher` and enable it explicitly:

```python
dispatcher = OutboxDispatcher(
    outbox,
    artifact_store=artifact_store,
    transport=transport,        # injected Link/Edge event client later
    uploader=uploader,          # injected Link/Edge chunk client later
    interval_s=1.0,
    retention_policy=ArtifactRetentionPolicy.from_env(),
)
dispatcher.start()   # explicit enable; idempotent while already running
dispatcher.run_once()  # deterministic single pass (artifacts then events)
dispatcher.stop()    # signals Event.wait and joins the single worker thread
```

`OutboxDispatcher` runs one pass on a single daemon worker: artifact upload and
success/failure events first, then ordered event replay (so newly emitted
artifact events are eligible in the same pass), plus optional retention
cleanup. It supports per-aggregate ordering through the existing outbox,
exponential event/artifact failure backoff, restart recovery and stale-lease
reclamation through the existing stores, and uses an interruptible
`threading.Event.wait` with no timer/thread leak after `stop()`. Tests provide
the stop hook and assert the worker thread is joined/gone. Real Link/Edge
transport and uploader clients are still not shipped; do not start a dispatcher
with a fake/no-op transport in production.

## 7. Inbound versus outgoing distinction

The existing inbound route remains:

```text
POST /api/v3/agent/delivery
operation = agent.event | artifact.upload
```

It keeps its current authenticated `501` boundary because the sibling ingest and
chunk APIs do not exist yet. That is the **cloud/Link → Agent** direction and is
different from this slice's **Agent → outbox → future Link/Edge transport**
direction. Do not interpret the new outbox/spool as implementing inbound
`artifact.upload` processing or a real northbound client.

## 8. Precise Link/Edge cross-repo handoff

The follow-up transport must provide:

1. authenticated Agent/Link machine identity for the outgoing
   `agent-events` ingress (mTLS/Link scopes or the production replacement for
   the current local bearer/loopback peer check);
2. idempotent event ingest by `event_id` and/or `(aggregate_key, seq)`, with
   per-aggregate ordering and a durable receiver ack;
3. an artifact streaming/chunk API with upload/session creation, chunk indices,
   resumable acknowledgement and completion, including the Link/Edge endpoint and
   request/response shape that an uploader adapter can call;
4. server-side SHA-256 and size verification against the manifest;
5. idempotent object completion by `artifact_id`/`idempotency_key`;
6. short-lived signed download URLs returned to authorized consumers without
   storing URL query secrets in events, audit records or manifests (Agent
   uploader receipts must stay stable-key/hash metadata only);
7. mapping of Link terminal acknowledgements back to `event_outbox.acked_at`
   and `artifacts.storage_status = available`;
8. inbound authenticated `POST /api/v3/agent/delivery` processing for
   `agent.event` (`agent.event.write`) and `artifact.upload`
   (`artifact.write`) — currently these remain authenticated-but-`501` until
   Link/Edge define the event-ingest and chunk/upload contracts;
9. final `POST /api/v3/agent/delivery` forward behavior/auth header contract for
   Edge and media-marker handoff expectations for real artifacts.

Until that API exists, `LocalSpoolUploader` is only a local receipt/test double,
`DeterministicLocalMediaProducer` is synthetic test/offline output, and neither
claims remote Link/Edge upload or real hardware evidence is complete.

## 9. Verification

```bash
make verify PYTHON=/tmp/opencode/nereidagent-venv/bin/python
```

Focused suites:

```bash
/tmp/opencode/nereidagent-venv/bin/python -m pytest -q \
  tests/test_media_executor.py \
  tests/test_dispatcher.py \
  tests/test_event_outbox.py \
  tests/test_audit_outbox.py \
  tests/test_artifact_spool.py \
  tests/test_mission_migrations.py \
  tests/test_mission_runner.py \
  tests/test_delivery.py
```

The Pilot parity tests read the sibling contracts when `../NereidPilot` is
present and skip only that cross-repository comparison when the checkout is
absent; the local operational tests always run.
