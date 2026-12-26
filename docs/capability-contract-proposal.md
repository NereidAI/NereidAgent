<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# Proposal: Standard Robot Capabilities and Declarative Adapters

Status: **Proposal — pending NereidPilot review; not yet implemented.**
Date: 2026-12-26 (Asia/Shanghai).
Owner proposal: NereidAgent. Contract owner after acceptance:
**NereidPilot** (`NereidPilot/contracts/capabilities/`).

This document records the design tree agreed for a configuration-driven
capability layer. It is intentionally written before code so the
NereidPilot coding agent can review the contract surface first.

## 1. Problem

The four meta-tools (`describe_fleet`, `list_devices`,
`get_device_functions`, `invoke_device`) are device-agnostic atomic
primitives, but they carry only **syntactic** interoperability: EdgeX
profiles describe command names and parameter types. Cross-brand robots
expose different command names, parameter names, units and value ranges
for the same physical intent ("move forward at 0.5 m/s"). Today that gap
is bridged probabilistically by the local model in free-text mode, which
is not reproducible or auditable for Plans.

Goal: onboard a new brand or form factor (quadruped, wheeled base,
humanoid locomotion) by **adding a declarative adapter file**, without
changing NereidAgent code or rebuilding the image.

## 2. Two-layer model

1. **EdgeX Device Profile (existing, YAML):** syntax — commands,
   resource types, units, read/write direction. Owned by the device
   service / device onboarding.
2. **Capability Adapter (this proposal, experimental
   `nereidagent.capabilities/v1`):** semantics — maps a **standard
   capability** with SI-unit canonical parameters to one brand's
   concrete EdgeX command payload and response fields.

A Device Connect `@rpc` driver is an equivalent source of syntax on the
DC path; the adapter concept applies above both backends.

## 3. Standard mobile-robot capability catalogue (first set)

Version: `robot-capabilities/v0-experimental`. Only capabilities declared
by a device's adapter are callable on that device.

### 3.1 Write capabilities (`risk: write`; confirmation token + Sage gate)

| Capability | Canonical parameters (SI) | Notes |
|---|---|---|
| `locomotion.velocity` | `vx_mps: number [-2, 2]` required; `vy_mps: number = 0`; `wz_rps: number [-3.1416, 3.1416]` required | `vy` is rejected by adapters for differential-drive devices that cannot express lateral motion (adapter narrows the range/enum). |
| `locomotion.stop` | none | Soft stop (zero velocity or vendor stop command). **Not** the deterministic emergency stop. |
| `posture.set` | `posture: enum [stand, lie, sit]` | Only present when the robot supports it; adapters omit it otherwise. |
| `navigation.goal` | `x_m: number`; `y_m: number`; `theta_rad: number = 0`; `frame: enum [map, odom] = map` | **One synchronous call that only submits the goal.** Returns `goal_id`. No built-in polling/state machine (see §7). |

### 3.2 Read capabilities (`risk: read`; no token, audited)

| Capability | Canonical response fields |
|---|---|
| `status.battery` | `level_pct: number [0,100]`, `charging: boolean` |
| `status.pose` | `x_m: number`, `y_m: number`, `theta_rad: number`, `frame: string` |
| `navigation.status` | `goal_id: string`, `state: enum [idle, running, succeeded, failed, canceled]`, `progress_pct: number [0,100]` |

### 3.3 Safety capability (`risk: safety`)

| Capability | Semantics |
|---|---|
| `emergency_stop` | Adapter maps it to the vendor's deterministic stop source. **Only** the existing `POST /api/v3/agent/emergency-stop` deterministic route may trigger it. Calls through `invoke_device` (LLM/Plan path) are rejected. It must bypass confirmation tokens and Sage because both may be unavailable during an emergency. |

`manipulation.*` for humanoid arms/hands is explicitly out of this first
set.

## 4. Adapter file format (experimental `nereidagent.capabilities/v1`)

Files: `res/capabilities/*.yaml` in the image, overridable by
`NEREIDAGENT_CAPABILITIES_DIR` pointing at a mounted directory. Loaded
once at startup; any schema error fails startup (fail fast). Hot reload
is out of scope for v1 because of in-flight token and Sage-version
consistency.

```yaml
# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
version: "nereidagent.capabilities/v1"

match:
  profile: "A-Dog-Profile"        # exact EdgeX profileName (required)
  labels: ["quadruped", "brand-a"] # optional; all must be present

capabilities:
  locomotion.velocity:
    risk: write
    params:
      vx_mps: {type: number, required: true, min: -2.0, max: 2.0, unit: "m/s"}
      vy_mps: {type: number, required: false, default: 0.0, unit: "m/s"}
      wz_rps: {type: number, required: true, min: -3.1416, max: 3.1416, unit: "rad/s"}
    call:
      function: "cmd_vel"          # EdgeX core-command name
      method: PUT
      payload:                     # declarative template only
        linear_x: "${vx_mps}"
        linear_y: "${vy_mps}"
        angular_z: "${wz_rps}"

  status.battery:
    risk: read
    call:
      function: "get_battery"
      method: GET
    response:                      # simple dotted/JSON-path field map
      level_pct: "batteryLevel"
      charging: "isCharging"

  emergency_stop:
    risk: safety
    call:
      function: "emergencyStop"
      method: PUT
      payload: {"stop": true}
```

A second brand uses a separate file with different `function`,
`payload`, enum maps and unit conversion, for example
`velocity_mm_s: {scale: 1000, value: "${vx_mps}"}`.

### 4.1 Allowed mapping primitives (v1 boundary)

- Parameter validation: `type`, `required`, `default`, `min`, `max`,
  `enum`, `unit`.
- Template placeholders `${param}`.
- Declarative transforms only: `scale`, `offset`, `enum_map`.
- Response field mapping via simple dotted paths.
- One capability = **one synchronous backend call**.

Forbidden in v1: arbitrary expressions / `eval`, embedded Python/plugins,
conditionals, multi-command sequences, async action state machines.
Complex protocol logic belongs in an EdgeX Device Service or Device
Connect driver, not in YAML.

## 5. Invocation surface (no new meta-tool)

The four-tool catalogue is unchanged. `invoke_device.function` is
overloaded:

- If the device matches an adapter and `function` is a declared
  capability name → execute through the capability layer.
- If the device has **no** adapter → pass the raw EdgeX command name
  through (current behavior, e.g. virtual devices).
- If the device has an adapter, raw commands **not** declared by that
  adapter are rejected (allowlist, fail-closed). This prevents bypassing
  validation, unit conversion, risk policy and audit via the raw command
  name. Missing mapping means the command is not writable.

`get_device_functions` must return, per device: declared standard
capabilities (with canonical parameter schemas and risk) and the raw
command list, clearly separated.

## 6. Confirmation, Sage binding and audit

For `risk: write`:

1. Validate canonical parameters against the capability schema.
2. Compute a canonical hash over
   `{capability, device_id, params}` with SI-normalized values and sorted
   keys (canonical JSON, SHA-256).
3. First call issues a one-time token bound to `plan_id` (when present),
   `device_id`, `capability` and the canonical hash. The token is not
   bound to rendered vendor bytes.
4. `/api/v3/agent/confirm` re-computes the hash from the confirmed
   arguments and consumes the token only on match.
5. Sage receives the standard capability and canonical parameters (not
   vendor payload); local re-evaluation remains fail-closed when
   `NEREIDAGENT_SAGE_URL` is unset or unreachable.
6. The rendered wire payload (including scale/offset conversion results)
   is recorded in the audit entry as derived detail. The human-confirmed
   and Sage-evaluated intent stays at the standard layer, making audit
   portable across brands.

For `risk: read`: no token, no Sage gate (contract requires Sage before
**writes**); schema validation and structured audit still apply. An
experimental `allow_read_capabilities` switch defaults to enabled in lab
configuration and must be explicitly enabled in hardened deployments.

For `risk: safety`: see §3.3.

Audit additions proposed for contract parity: `capability`,
`canonical_hash`, `risk`, and the rendered `wire` payload reference,
alongside the existing `plan_id`, Sage `decision_id/version`,
`device_id`, token presence, result and timestamp.

## 7. Asynchronous actions

`navigation.goal` is deliberately split into a synchronous submit
(returns `goal_id`) and `navigation.status` (read). Polling cadence,
deadline, retry and cancellation belong to NereidPilot Plan steps or a
later capability version with explicit action semantics. The Agent
capability layer does not own a long-running state machine in v1.

## 8. Matching and failure policy

- Match by exact `profile` (`profileName`); optional `labels` must all be
  present.
- More than one adapter matching the same device is a startup error.
- Adapter references to commands absent from the EdgeX profile are
  checked at startup when core-metadata/core-command is reachable;
  otherwise they fail at call time with a clear 422/502 error.
- Unknown capability, invalid canonical parameters, raw-command bypass
  attempts and unmatched devices under an adapter all fail closed with
  structured errors and audit entries.

## 9. Verification plan (no real hardware required)

Two fake core-command HTTPServers represent two brands (e.g. quadruped A
and wheeled base B), each with its own adapter YAML. Tests prove:

1. The same canonical Plan (`locomotion.velocity`, `vx_mps=0.5`,
   `wz_rps=0`) renders different wire payloads per brand (field names
   and `m/s → mm/s` scaling).
2. Parameter range/enum violations are rejected before any HTTP call.
3. Write tokens are bound to the canonical hash and rejected when
   arguments change; token reuse fails.
4. Sage deny/unavailable blocks writes; reads do not require Sage.
5. Raw commands on an adapted device are rejected unless declared.
6. `emergency_stop` is executable only through the deterministic route.
7. Audit JSONL contains the parity fields and rendered wire detail.

Real-hardware verification is deferred to the Pilot/Sage/Link
integration phase.

## 10. Decisions requested from NereidPilot

1. Accept a future `NereidPilot/contracts/capabilities/robot-v1.json`
   (or YAML) owned by NereidPilot, with the catalogue in §3 as the
   initial content.
2. Clarify contract §2 wording: the current catalogue marks
   `invoke_device` as never read-only, while this proposal routes
   standard **read capabilities** through it with `risk: read`. Either
   amend the contract to define read-only behavior by capability risk,
   or request a separate read meta-tool (contract version bump).
3. Accept the audit-field extension (`capability`, `canonical_hash`,
   `risk`, `wire` reference) into contract §6 parity.
4. Define how capability-catalogue versioning relates to Plan envelope
   `schema_version` (independent catalog version referenced from Plan,
   versus a coupled envelope bump).
5. Confirm SI units and coordinate-frame conventions (`map`/`odom`,
   radians, `m/s`) as the canonical contract.
6. Confirm that `emergency_stop` remains an Agent-local deterministic
   route with no Plan/Sage dependency, and define how Pilot surfaces it
   to operators.

## 11. Implementation status

Not implemented. The agreed design tree (13 reviewed decisions) is
recorded in this document. Implementation in NereidAgent starts only
after NereidPilot review comments are resolved.
