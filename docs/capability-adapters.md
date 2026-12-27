<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# Declarative Robot Capability Adapters

Status: **Agent-local implementation aligned to the published Pilot
contracts** (2026-12-27 Asia/Shanghai). The five-tool Option B decision is
implemented: a permanent fifth meta-tool `query_device` for reads, while
`invoke_device` stays write/stop/media/maintenance-only. The normative
contracts are owned by NereidPilot at
`../NereidPilot/contracts/capabilities/`
(`robot-capabilities-v1.json` `robot-capabilities/v1@1.0.0`,
`audit-event-v2.schema.json`, `mission-v1.schema.json` and the shared
vectors under `vectors/`). This repository does not copy or fork them;
`tests/test_contract_parity.py` consumes the sibling checkout read-only
and skips with an explicit reason when it is absent.

Catalog id pinned in Plans: **`robot-capabilities/v1`**; exact file
version **`1.0.0`**; the audit `catalog_version` field carries the
combined coordinate **`robot-capabilities/v1@1.0.0`** required by the
audit-event-v2 schema. Adapter file format:
**`nereidagent.capabilities/v1`**.

## 1. Five-tool boundary

| Tool | Class | Purpose |
|---|---|---|
| `describe_fleet` | read | fleet summary |
| `list_devices` | read | device enumeration/filter |
| `get_device_functions` | read | capabilities + raw commands for a device |
| `query_device` | **read-only, new in Plan schema v2** | execute one standard **read** capability |
| `invoke_device` | **write/stop only** | standard write/stop capability or legacy raw command |

Invariants enforced independently by the Agent (model/Plan-supplied
flags are never trusted):

- `query_device` Plan steps require `read_only: true` and
  `confirmation_required: false`.
- `invoke_device` Plan steps require `read_only: false`.
- `query_device` rejects write/safety capabilities; `invoke_device`
  rejects read capabilities.
- `emergency_stop` is rejected by **both** meta-tools. It is reachable
  only through `POST /api/v3/agent/emergency-stop`
  (`DcProvider.emergency_stop_all`), with no token and no Sage
  dependency.
- Unknown tools and inconsistent step flags are rejected at Plan
  validation.

`query_device` arguments:

```json
{ "device_id": "dog-1", "capability": "status.battery", "args": {} }
```

`invoke_device` keeps:

```json
{
  "device_id": "dog-1",
  "function": "locomotion.velocity",
  "args": { "vx_mps": 0.5, "wz_radps": 0.0 },
  "confirm_token": "optional one-time token"
}
```

### Envelope compatibility

- `schema_version: 1` — original four tools, legacy behaviour unchanged.
- `schema_version: 2` — allows `query_device`.
- Optional top-level `capability_catalog`; if present it must equal
  `robot-capabilities/v1` or the Plan is rejected. Any `query_device`
  step or dotted capability id (`locomotion.velocity`, …) in
  `invoke_device` **requires** the pin. Legacy raw command names (no dot)
  on v1 Plans do not.
- `query_device` steps require non-empty `args.device_id` and
  `args.capability` naming a catalogued read capability; unknown or
  write/safety capabilities are rejected at validation and at execution.
- For v2 `invoke_device` steps targeting a catalogued capability, the
  Agent recomputes `confirmation_required` from the catalog token policy
  (`locomotion.stop` → `false`; other writes → `true`); a model-supplied
  boolean that disagrees is rejected. v1 legacy raw-command Plans keep
  the existing write-default behaviour.
- `emergency_stop` (and any `emergency_stop.*` name) is rejected at Plan
  validation for every tool, in addition to the provider/meta-tool
  rejection; it exists only on the deterministic HTTP route.

## 2. Two-layer model and what is configurable

1. **EdgeX Device Profile / DC driver** supplies syntax: command names,
   resource types, read/write direction, protocol details.
2. **Capability adapter YAML** supplies semantics: the mapping from a
   standard capability with canonical SI parameters to one brand's
   concrete command, payload and response fields.

The mapping/validation/hashing/audit machinery is generic. The built-in
catalogue in `nereid_agent/capabilities/catalog.py` is the Agent's local
mirror of the Pilot-owned
`contracts/capabilities/robot-capabilities-v1.json` (the image is
air-gapped and must not read a sibling checkout at runtime).
`tests/test_contract_parity.py` asserts id/risk/version parity with the
published file and replays the shared hash/state/Plan vectors, so drift
fails CI; if the catalog grows a loader for the JSON file it must remain
an optional, explicitly supplied path rather than a runtime sibling
dependency.

Onboarding a new brand/form factor for an existing capability set is
**YAML-only**: no Python change, no image rebuild (mount the directory).
A genuinely new standard *semantic* capability (`manipulation.grasp`,
…) requires a Pilot contract extension and a catalogue entry; protocol
logic (private signing, async actions, multi-command sequences) belongs
in the EdgeX Device Service / Device Connect driver, never in YAML.

## 3. Adapter file format

Directory: `res/capabilities/*.yaml` (top-level `*.yaml`/`*.yml` only),
overridable with `NEREIDAGENT_CAPABILITIES_DIR`. Files load once at
startup; schema errors and duplicate exact-profile matches fail startup
fast. There is no hot reload in v1. The default directory ships no
fake-brand adapters; test fixtures live in
`tests/fixtures/capabilities/`.

```yaml
version: "nereidagent.capabilities/v1"

match:
  profile: "FakeQuadruped-A"        # exact EdgeX profileName
  labels: ["brand-a", "quadruped"]  # optional; all must be present

capabilities:
  locomotion.velocity:
    risk: write                     # must match the standard catalogue
    params:                         # optional narrowing rules
      vx_mps: {type: number, required: true, min: -2.0, max: 2.0, unit: "m/s"}
      vy_mps: {type: number, required: false, default: 0.0, min: -2.0, max: 2.0}
      wz_radps: {type: number, required: true, min: -3.141592653589793, max: 3.141592653589793}
    call:
      function: "cmd_vel"           # EdgeX core-command name
      method: PUT                   # GET for reads, PUT for writes
      payload:                      # declarative template only
        linear_x: "${vx_mps}"
        linear_y: "${vy_mps}"
        angular_z: "${wz_radps}"

  status.battery:
    risk: read
    call: {function: "get_battery", method: GET}
    response:                       # canonical field -> dotted vendor path
      level_pct: "battery.level"
      charging: "battery.charging"

  emergency_stop:
    risk: safety
    call: {function: "emergency_stop", method: PUT, payload: {"stop": true}}
```

### Allowed transforms (v1)

- Parameter schema/narrowing: `type`, `required`, `default`, `min`,
  `max`, `enum`, `unit`, and `supported: false` for a canonical parameter
  the device cannot express (e.g. `vy_mps` on a differential drive;
  non-default values are rejected, the canonical default `0` is allowed).
- `${param}` placeholders; a whole-string placeholder keeps the native
  JSON type, embedded placeholders stringify.
- Numeric transform node:
  `{value: "${vx_mps}", scale: 1000, offset: 0}` → `vx_mps*1000 + offset`.
- Enum mapping node:
  `{value: "${posture}", enum_map: {stand: 1, lie: 2, sit: 3}}`.
- Optional parameters absent from the normalized params cause their
  placeholder keys to be omitted from the rendered payload.
- Response mapping via simple dotted paths (`battery.level`, `pose.x`;
  numeric list indices supported).

Forbidden: arbitrary expressions/`eval`, embedded Python/plugins,
conditionals, multi-command sequences, long-running action state
machines. One capability equals one synchronous backend call.

### Matching and allowlist

- Match is exact `profileName` plus every adapter label present in the
  device labels. Multiple adapters matching one device is a
  configuration error (`adapter_match_conflict`).
- An adapted device may call **only** capabilities declared by its
  adapter. Undeclared raw commands are rejected
  (`raw_command_allowlist_denied`); a standard capability omitted by the
  adapter is rejected (`capability_not_declared`). Missing mapping fails
  closed — there is no heuristic fallback to GET/PUT by function name.
- A device with **no matching adapter** keeps the legacy raw-command
  path and the existing token + Sage write gates (transition mode).

### `get_device_functions` response

The legacy raw discovery payload is preserved under `raw`/`results`; the
normalized extension is:

```json
{
  "device_id": "dog-1",
  "profile": "FakeQuadruped-A",
  "adapted": true,
  "capabilities": [
    {
      "id": "status.battery",
      "version": "1.0.0",
      "risk": "read",
      "policy": {"token": "never", "sage": "never", "audit": true},
      "params_schema": {},
      "response_schema": {"level_pct": "number", "charging": "boolean"}
    }
  ],
  "raw_commands": ["cmd_vel", "get_battery"]
}
```

## 4. Canonical parameters, units and hashing

Canonical units are SI: metres, radians, m/s, rad/s, percent; frames are
`map` (default) or `odom`. `wz_radps` is the canonical angular-rate
parameter name (radians/second, range `[-pi, pi]`); the earlier
rotations-per-second-style draft name was corrected by the Pilot-reviewed
task decision and is rejected as an unknown parameter.

Before token issuance or Sage evaluation, parameters are validated
against the catalogue with `additionalProperties: false` (unknown
parameters rejected), defaults filled, enums/ranges checked, numbers
made finite, and `theta_rad` normalized to the half-open interval
`(-pi, pi]`.

```text
canonical_hash = sha256_hex(canonical_json({
  "capability": "<id>",
  "device_id": "<id>",
  "params": <normalized SI params>
}))
```

`canonical_json` follows the Pilot-published **nereid-canonical-json/v1**
encoding: object keys sorted by Unicode code point, compact separators,
UTF-8 strings, finite numbers only, and integral doubles rendered without
a `.0` suffix (`0.0` → `0`; `-0.0` → `0`). This is a strict,
vector-verified subset of RFC 8785/JCS for the bounded SI parameter
domain; `tests/test_contract_parity.py` replays every published
`canonical-hash/v1` case (reordered keys, default equivalence, unit
normalization, angle wrapping, mutation and invalid calls) and the
`CH-05` angle table. The one local known-answer hash kept for standalone
CI is the `CH-01` empty-params vector.

The one-time token binds `{device_id, capability, canonical_hash}`.
Confirmation recomputes the hash from submitted arguments and consumes
the token only when every field matches. A mismatch does not consume the
token; reuse of a consumed token is rejected. Vendor payload bytes,
tokens and secrets are never hashed into the binding or logged.

## 5. Confirmation, Sage and safety policy

| Class | Token | Sage | Failure policy |
|---|---|---|---|
| ordinary write (`locomotion.velocity`, `posture.set`, `navigation.goal`, `navigation.cancel`) | one-time canonical-bound token | required before backend write | fail closed when Sage URL/decision id missing, unreachable, malformed, denies, or returns unsupported verdict |
| `locomotion.stop` (audit risk class **`stop`**) | **none** (protective) | best effort | Sage unreachable/timeout/misconfigured → **permit**, audit `sage_unavailable_permit_stop`; explicit `deny` blocks |
| read (`status.battery`, `status.pose`, `navigation.status`) | none | none | schema validation + audit only |
| `emergency_stop` (risk class `safety`) | none | none | deterministic HTTP route only; Plan steps and meta-tool/LLM calls rejected and audited |

Sage client (`nereid_agent/sage.py`) targets the observed contract:

```text
POST {NEREIDAGENT_SAGE_URL}/api/v1/sage/decisions/{NEREIDAGENT_SAGE_DECISION_ID}/evaluate
{ "input": { ...capability context... }, "dry_run": false, "trace": false }
```

`input` carries `plan_id`/`run_id`, `device_id`, `capability`, `risk`,
`canonical_hash`, `catalog_version` (combined coordinate) and normalized
`params`. The verdict is parsed defensively from `output.result` first,
then top-level `result`. When Sage is enabled for ordinary writes but
`NEREIDAGENT_SAGE_DECISION_ID` is empty, the write fails closed. An
optional `NEREIDAGENT_SAGE_TOKEN` adds an `Authorization: Bearer
<token>` header for Sage deployments that require one; the token is
configuration/secret material and is never logged or audited.

Navigation is split into synchronous primitives: `navigation.goal`
submits only and maps the returned `goal_id`; `navigation.status` is a
read; `navigation.cancel` cancels (optionally a specific `goal_id`,
otherwise the active goal). Polling cadence, deadlines and retries are
Plan responsibilities; there is no Agent-side action state machine.

### Canonical navigation state mapping

| Canonical | NereidRobot `GoalStatus` | NereidFleet `JobState` |
|---|---|---|
| `idle` | no active goal | — |
| `accepted` | `accepted` | `DISPATCHED` |
| `executing` | `executing` | `RUNNING` |
| `succeeded` | `succeeded` | `SUCCEEDED` |
| `failed` | `aborted`, `rejected` | `FAILED`, `TIMEOUT` |
| `canceled` | `canceled`, `canceling` | `CANCELED` |

## 6. Audit (JSONL, `audit_version: 2`, audit-event-v2 parity)

Every capability call (including reads and denials) emits a structured
record containing the full normative required field set from
`audit-event-v2.schema.json`:

`audit_version`, `timestamp`, `tenant_id`, `session_id`, `run_id`,
`work_request_id`, `work_set_id`, `job_id`, `mission_id`, `plan_id`,
`step_id`, `device_id`, `tool`, `capability`, `canonical_hash`, `risk`
(`read|write|stop|media|maintenance|safety`), `catalog_version`
(`robot-capabilities/v1@1.0.0`, or `""`), `mission_version` (`mission/v1`
inside Mission execution, otherwise `""`), `decision_id`,
`decision_version`, `token_present`, `grant_id`, `result`, `error_code`,
`wire_reference`, `artifact_refs` (always an array, never `null`).

Correlation ids arrive through the provider call context (`plan_id`,
`run_id`, `step_id` from Plan execution; Mission/delivery wiring supplies
the remaining ids in a later slice). `error_code` carries the stable
policy code on denial/failure records; successful records use `null`.

`wire_reference` is a redacted reference, never the full secret-bearing
payload (the earlier WIP field name `wire` was renamed to the normative
schema name):

```json
{
  "adapter": "brand_a_dog.yaml",
  "function": "cmd_vel",
  "method": "PUT",
  "rendered_sha256": "<sha256 of canonical rendered body; sha256 of empty string for GET>",
  "redacted": true
}
```

Token values, `Authorization` headers, passwords and secret material are
never written to the audit log. Free-text `audit()` operational lines are
also stamped with `audit_version: 2` but are not schema records; the
structured `audit_event()` stream is the parity contract.
`tests/test_contract_parity.py` validates an emitted record against every
required key and pattern in the Pilot schema.

## 7. Local verification

Unit tests use fake backends and fake HTTP services; no real robot:

```bash
# Repository gate (Python 3.10; py_compile + full pytest):
make verify PYTHON=python3.10

# Workstation without the SDK/dev dependencies in system python3.10:
python3.10 -m venv /tmp/opencode/nereidagent-venv
/tmp/opencode/nereidagent-venv/bin/pip install -r requirements.txt -e ".[dev]"
make verify PYTHON=/tmp/opencode/nereidagent-venv/bin/python

# Focused iteration:
python3.10 -m pytest -q tests/test_capabilities.py tests/test_plan_v2.py \
  tests/test_contract_parity.py tests/test_sage_http.py
```

`tests/test_main_import.py` imports the EdgeX App Service SDK, so it only
runs where `app-functions-sdk-py` and its requirements are installed (the
repository image or a venv prepared with `requirements.txt`). In a
standalone checkout without `../NereidPilot`, the seven
`tests/test_contract_parity.py` cases skip with the explicit reason
recorded in the module docstring; the local CH-01 known-answer hash and
two-brand tests still run.

Coverage includes: two-brand rendering with m/s→mm/s scaling and a
`scale`/`enum_map` transform; range/enum/unknown-parameter rejection
(including the forbidden rotations-per-second parameter name) before any
backend call; all three reads; read/write tool
separation; exact profile+label matching, missing-label no-match and
overlapping-adapter ambiguity; allowlist rejection; legacy passthrough;
canonical hash Pilot vectors (key order/defaults/angle wrapping/mutation/
invalid calls) plus local CH-01; token binding, mutation and one-time
consumption; Sage allow/deny/unavailable/malformed/HTTP-500/Bearer-header;
soft-stop permit-on-unavailable and explicit deny; emergency-stop Plan/
meta-tool rejection plus the deterministic route; navigation goal/status/
cancel; audit-v2 schema field/pattern parity and absence of token secrets;
Plan v1 compatibility and v2 validation including the Pilot Plan
examples.
