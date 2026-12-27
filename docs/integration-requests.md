<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# Integration Requests to Sibling Products

NereidAgent's contract surface is implemented and tested with fakes.
These are the concrete interfaces each sibling product must provide
for end-to-end integration. The shared contract is owned by
[`../../NereidPilot/docs/contract.md`](../../NereidPilot/docs/contract.md).

## NereidPilot — Plan producer and contract owner

> **2026-12-27 (Asia/Shanghai) slice status.** The v2 Plan schema,
> five-tool `meta-tools.json`, `robot-capabilities/v1@1.0.0`,
> `audit-event-v2.schema.json`, `mission-v1.schema.json` and the
> canonical-hash/state-mapping/capability-catalog/mission vectors are
> published under `../NereidPilot/contracts/`. The Agent consumes them
> read-only in `tests/test_contract_parity.py` (7 cases; explicit skip
> when the sibling checkout is absent). Audit records now emit the full
> v2 required field set with `wire_reference` and the combined
> `catalog_version` coordinate. Remaining Agent-side work is the durable
> Mission store/runner, delivery envelope route, event/audit outbox
> replay, artifact spool/upload and Link/Edge transport.

Provide:

1. A `POST /plans` (or equivalent) that turns an intent into a Plan
   envelope valid against
   [`../../NereidPilot/contracts/plan-envelope.schema.json`](../../NereidPilot/contracts/plan-envelope.schema.json).
   The Agent currently accepts both `schema_version: 1` (four tools) and
   `schema_version: 2` (adds `query_device`); the published JSON Schema
   must be amended to v2 accordingly.
2. Every Plan carries a `sage_evaluation` object
   (`decision_id`, `version`, `result`, `trace_ref`) from the Pilot-side
   Sage gate before dispatch.
3. Dispatch only through NereidLink northbound `command_task` /
   forwarders; never direct to the Agent HTTP run endpoint.
4. Confirm the `schema_version` evolution policy so the Agent can reject
   unknown versions deterministically.
5. **Capability contract (Option B review decision):** publish
   `contracts/capabilities/robot-capabilities-v1.json` containing the
   standard catalogue implemented in Agent
   `nereid_agent/capabilities/catalog.py`: reads `status.battery`,
   `status.pose`, `navigation.status`; writes `locomotion.velocity`
   (note the canonical parameter name **`wz_radps`**, range
   `[-pi, pi]`), `locomotion.stop`, `posture.set`, `navigation.goal`,
   `navigation.cancel`; safety `emergency_stop` (deterministic route
   only).
6. **Meta-tool contract:** add the permanent read-only `query_device`
   tool to `contracts/meta-tools.json` and the Plan schema tool enum,
   with arguments `{device_id, capability, args}`; keep
   `invoke_device` write-only. Amend `docs/contract.md` §2 to resolve
   the old "`invoke_device` never read_only" wording via the risk/tool
   split rather than overloading `function`.
7. **Audit contract:** published as
   `contracts/capabilities/audit-event-v2.schema.json` (Agent emits
   `audit_version: 2` with the full required correlation field set,
   `risk` in `read|write|stop|media|maintenance|safety`, combined
   `catalog_version` `robot-capabilities/v1@1.0.0`, `error_code`,
   redacted `wire_reference` and `artifact_refs`); parity is checked by
   `tests/test_contract_parity.py`.
8. **Canonical hash vectors:** published at
   `contracts/capabilities/vectors/canonical-hash.json` for the
   `{capability, device_id, params}` SHA-256 canonicalization
   (key order, `theta_rad` normalization to `(-pi, pi]`, integral-double
   rendering, angle table, invalid calls). The Agent parity test replays
   every case when the sibling checkout exists and skips with an explicit
   reason otherwise; the Agent serializer implements the published
   `nereid-canonical-json/v1` profile (a vector-verified JCS subset for
   the bounded SI parameter domain), not a claimed full RFC 8785
   implementation.
9. Define capability-catalogue versioning relative to the Plan envelope
   (`capability_catalog: "robot-capabilities/v1"` pin): independent
   catalog version referenced by Plans vs coupled schema bump.

Agent side: `POST /api/v3/agent/plan` validates and executes the
envelope; `POST /api/v3/agent/dispatch` validates and forwards to Link.
Design rationale and the reviewed 13-decision tree are in
[`capability-contract-proposal.md`](capability-contract-proposal.md);
implementation details in
[`capability-adapters.md`](capability-adapters.md).

## NereidSage — local edge re-evaluation

The Agent targets the observed NereidSage HTTP contract (verified against
the live lab service on `127.0.0.1:59752`, which currently exposes
`int-table v1`, `plan-gate v3` and **`step-gate v1`**):

- `POST /api/v1/sage/decisions/{decision_id}/evaluate`
- Request: `{"input": {...capability context...}, "dry_run": false,
  "trace": false}` where `input` includes `plan_id`/`run_id`,
  `device_id`, `capability`, `risk`, `canonical_hash`,
  `catalog_version` and normalized SI `params`.
- Response parsing is defensive: `output.result` first, then top-level
  `result` (`allow | deny | confirm_required`); `version` and the
  decision id are read when present (the live response uses `id`, which
  the Agent falls back to the request id for).

Requests to Sage:

1. Provision and document the **edge step-gate decision id/version**
   (candidate already present: `step-gate v1`) and confirm its JDM
   `input`/`output` field contract, including which verdicts are
   returned for ordinary writes vs `locomotion.stop`.
2. Document rule/decision version expiry: expired cached versions must
   force re-evaluation and block ordinary writes when the rule cannot
   be refreshed.
3. Provide the endpoint base URL and auth scheme (if any) for
   `NEREIDAGENT_SAGE_URL`, and set
   `NEREIDAGENT_SAGE_DECISION_ID` in the edge deployment. If Sage
   requires a Bearer credential, inject it through the secret store as
   `NEREIDAGENT_SAGE_TOKEN` (the Agent sends
   `Authorization: Bearer <token>` and never logs it).

Agent policy: ordinary writes fail closed when the URL or decision id is
unset, Sage is unreachable/malformed, or the verdict is not `allow`.
`locomotion.stop` is the protective exception — it is permitted with
audit result `sage_unavailable_permit_stop` when Sage cannot be
evaluated, while an explicit `deny` still blocks it. The deterministic
`/api/v3/agent/emergency-stop` route never depends on Sage.

Agent side: `nereid_agent/sage.py` `SageClient`; fake-server coverage in
`tests/test_sage_http.py`.

## End-to-end cloud operation channel — blocked

The capability slice is verified only with fake brand backends and fake
Sage HTTP. Cloud-to-Agent operation remains blocked by separate work:

- NereidLink northbound `command_task` transport and lifecycle
  callbacks are still mocked in the Agent (`nereid_agent/link.py`,
  `MockLinkClient` until `NEREIDAGENT_LINK_URL` is set).
- EdgeX/DC onboarding of real robots (profiles/commands or DC drivers)
  and the Link → Agent forwarder Spike are not done.

Do **not** claim end-to-end cloud dispatch or real-robot verification
until the Link/Edge Spike passes and at least one real (or staging)
brand adapter is validated against actual core-command payloads.

## NereidLink — northbound command_task transport

Provide:

1. The `command_task` endpoint URL and request envelope used to deliver
   a Plan to the edge Agent (topic / forwarder naming included).
2. Service-to-service auth: OIDC client credentials or token endpoint
   the Agent can use.
3. Delivery lifecycle callbacks/status fields matching the Pilot
   states: `QUEUED | DELIVERED | SUCCEEDED | FAILED | TIMEOUT |
   NOT_CONNECTED | EXPIRED`.
4. A test/staging Link instance and a mock device so the chain
   Pilot → Link → Agent can be exercised without real hardware.

Agent side: `nereid_agent/link.py` already implements `LinkClient`
(`POST {NEREIDAGENT_LINK_URL}/command_task`) and `MockLinkClient`
(default when the URL is empty).

Agent durable event/artifact transport handoff (2026-12-27): the Agent now
persists ordered `nereid.event/v1`/audit events, Artifact v1 spool/manifests,
upload-completion/failure events, an explicit stoppable `OutboxDispatcher`
seam and a spool retention cleaner. Link/Edge still need to provide:

1. authenticated Agent→Link event-ingest endpoint/client with idempotency by
   `event_id`/`(aggregate_key, seq)` and durable acks (map ack back to
   `event_outbox.acked_at`);
2. artifact streaming/chunk upload endpoint (+ resumable session/chunk fields)
   with server-side SHA-256/size verification, stable storage key (never a
   signed URL/secret persisted by Agent) and idempotent completion mapping to
   `artifacts.storage_status='available'`;
3. signed-URL retrieval owned by Link/consumers, never stored in events/audit;
4. inbound `POST /api/v3/agent/delivery` contracts for `agent.event`
   (`agent.event.write`) and `artifact.upload` (`artifact.write`) — the Agent
   keeps these authenticated-but-`501` until Link/Edge define them;
5. Edge forwarding/auth header and media-marker expectations for the final
   `POST /api/v3/agent/delivery` route and real media artifacts.

See [`outbox-artifacts.md`](outbox-artifacts.md) §8 for the exact handoff
list.

## NereidIdentity — service identity

Provide an OIDC client for `nereid-agent` (and the Pilot/Link/Sage
callers), including client id/secret issuance flow and the realm
(`nereidai`), so Agent ↔ Sage / Agent ↔ Link calls can authenticate.

## Deployment / operator — local predictor

Provide and inject via `.env` / compose:

1. A **local** OpenAI-compatible predictor base URL (localhost / LAN /
   local inference). Cloud endpoints are rejected by the Agent.
2. Verified tool-calling: for vLLM, start with
   `--enable-auto-tool-choice` and the correct `--tool-call-parser`;
   run `POST /api/v3/agent/verify` to confirm.
3. The Sage and Link base URLs once available.
4. Persistent volume for `/app/data/audit.jsonl` (already declared in
   `docker-compose.yaml` as `nereid-agent-data`).

## Suggested integration order

1. Local predictor + `/agent/verify` green (Agent self-test).
2. Sage endpoint replacing the fail-closed stub (writes unlock).
3. Link staging `command_task` replacing `MockLinkClient`.
4. Pilot emitting real Plan envelopes (end-to-end acceptance).
