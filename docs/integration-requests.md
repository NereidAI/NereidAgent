<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# Integration Requests to Sibling Products

NereidAgent's contract surface is implemented and tested with fakes.
These are the concrete interfaces each sibling product must provide
for end-to-end integration. The shared contract is owned by
[`../../NereidPilot/docs/contract.md`](../../NereidPilot/docs/contract.md).

## NereidPilot — Plan producer

Provide:

1. A `POST /plans` (or equivalent) that turns an intent into a Plan
   envelope valid against
   [`../../NereidPilot/contracts/plan-envelope.schema.json`](../../NereidPilot/contracts/plan-envelope.schema.json)
   (`schema_version = 1`).
2. Every Plan carries a `sage_evaluation` object
   (`decision_id`, `version`, `result`, `trace_ref`) from the Pilot-side
   Sage gate before dispatch.
3. Dispatch only through NereidLink northbound `command_task` /
   forwarders; never direct to the Agent HTTP run endpoint.
4. Confirm the `schema_version` evolution policy so the Agent can reject
   unknown versions deterministically.

Agent side: `POST /api/v3/agent/plan` validates and executes the
envelope; `POST /api/v3/agent/dispatch` validates and forwards to Link.

## NereidSage — local edge re-evaluation

Provide a local (edge/LAN) evaluation endpoint reachable from the
`edgex-edgex-network`:

- `POST /evaluate`
- Request: `{plan_id, device_id, function, args}`
- Response: `{result: "allow" | "deny" | "confirm_required",
  decision_id: string, version: integer}`
- Document rule/decision version expiry: expired cached versions must
  force re-evaluation and block writes when the rule cannot be refreshed.
- Provide the endpoint base URL and auth scheme (if any) for
  `NEREIDAGENT_SAGE_URL`.

Agent side: `nereid_agent/sage.py` `SageClient`; when the URL is unset
the Agent fails closed and blocks every physical write.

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
