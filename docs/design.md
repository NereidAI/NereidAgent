<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# `NereidAgent`: natural-language control via MCP and Device Connect

- **Date**: 2026-12-23 (Asia/Shanghai)
- **Status**: design decision record; no runtime code in this repository.
- **First scenario**: human natural-language control. Event-triggered autonomous
  action is a later, separate trigger; it is not part of the first acceptance.
- **Device mapping**: a generic gateway device first (`list_devices`,
  `get_commands`, `read`, `write`); dedicated EdgeX profile/command functions
  are a second batch.
- **Delivery boundary**: this document plus a handoff for a separate EdgeX App
  Service (`nereid-agent`). `NereidEdge` and `NereidForge` are not changed by
  this design; their MQTT, telemetry, and northbound/southbound paths stay as
  they are.

## 1. Decision summary

| Question | Decision |
|---|---|
| What is the agent? | A separate EdgeX App Service, `nereid-agent` (new repo
  `NereidAgent`), not a feature added to `nereid-edge`. |
| Who is the MCP client? | `nereid-agent` is the MCP client. It calls the four
  Device Connect meta-tools. It does not expose an `/mcp` server as the
  primary design. |
| Where do device functions come from? | Device Connect, backed by a generic
  gateway device that maps to EdgeX `list_devices` / `get_commands` / `read` /
  `write`. Dedicated functions are added only after the generic path works. |
| Where does the model come from? | NereidForge, through an OpenAI-compatible
  endpoint only: `BaseURL`, `Model`, `Protocol`, `ToolCalling`, timeout, and
  max steps. No vLLM or llama.cpp-specific internals. |
| Is EdgeX the center? | No. EdgeX is one source of device data and commands.
  Other systems keep their own work; this design does not bridge EdgeX data,
  MQTT, or unified device governance. |
| What is safety? | Deterministic, outside the LLM: emergency stop, obstacle
  avoidance, and collision protection must not depend on the model. |

## 1.1 Naming (decided)

| Artifact | Name | Why |
|---|---|---|
| Repo | `NereidAgent` | Independent, deployable like `NereidEdge` /
  `NereidLink`. |
| Service key | `nereid-agent` | Distinct from `nereid-edge` (existing
  service key in `NereidEdge/cmd/nereid-edge/main.go`). |
| Binary / entry | `cmd/nereid-agent` | Same layout as `nereid-edge`. |
| Go module | `github.com/nereidai/nereidagent` | Follows the lowercase
  `nereidedge` module pattern. |
| Config section | `NereidAgent` via `LoadCustomConfig` | Same pattern as
  `NereidEdge`. |

Rejected: `NereidEdgeAgent` (too close to `nereid-edge`, invites merging
back), `NereidMCP` (protocol name, not a product), `NereidDeviceAgent`
(verbose, no benefit).

## 1.2 Concrete implementation (first cut)

```text
NereidAgent/
  cmd/nereid-agent/          # main.go, serviceKey = "nereid-agent"
  internal/agent/            # model loop: chat + tool_calls, max_steps
  internal/model/            # OpenAI-compatible client (no vendor specifics)
  internal/tools/            # ToolProvider interface + 4 meta-tools
  internal/edgex/            # generic gateway: list_devices/get_commands/read/write
  internal/mcpclient/        # MCP client adapter (stdio JSON-RPC to a DC bridge)
  internal/confirm/          # confirmation tokens, allow-list, audit log
  internal/config/           # NereidAgent config struct
```

1. **Entry**: `NewAppService("nereid-agent")` + `AddCustomRoute("/api/v4/agent/run")`
   (same pattern as `nereid-edge`'s `/api/v4/ping`). No default pipeline;
   no MQTT telemetry change.
2. **Model loop** (`internal/agent`): POST `/v1/chat/completions` with
   `tools` = the four meta-tools, parse `tool_calls`, execute, feed results
   back, repeat up to `max_steps`. Only the contract in section 3.
3. **Tools first**: `internal/tools` + `internal/edgex` implement the four
   meta-tools natively against EdgeX core-command / core-metadata clients.
   `internal/mcpclient` wraps a Device Connect MCP bridge (Python, stdio)
   behind the same `ToolProvider` interface — so the agent consumes MCP
   tools, but the first prototype does not depend on Python dynamic
   registration of EdgeX devices.
4. **Confirmation** (`internal/confirm`): `write` to physical state requires
   a second request with a confirmation token; every invocation is logged.
   Emergency stop is a separate deterministic route, not via the LLM.
5. **Config**: only `base_url`, `model`, `protocol`, `tool_calling`,
   `timeout_s`, `max_steps` (section 3). No vLLM / llama.cpp flags.

Verification before claiming done: unit tests with a fake OpenAI endpoint
and a fake EdgeX core-command, plus one live run on a lab device; the
tool-calling check must pass for the deployment in use.

## 2. Boundaries

- `nereid-agent` depends on the OpenAI-compatible endpoint. It does not assume
  that vLLM or llama.cpp RPC exposes tool calling; that capability must be
  verified per deployment before the agent relies on it.
- NereidForge-generated OpenAI endpoints default to no login and no TLS. They
  must not be exposed directly to untrusted networks.
- The four meta-tools are the constant tool surface regardless of fleet size:

  ```text
  describe_fleet()
    -> list_devices(device_type, location)
      -> get_device_functions(device_id)
        -> invoke_device(device_id, function, args)
  ```

  Source: Arm `device-connect-agent-tools` README (2026-12-23, fetched from
  `https://raw.githubusercontent.com/arm/device-connect/main/...`; no proxy
  needed). The MCP bridge registers exactly these four tools, not one per
  device function.
- The generic gateway device is deliberately coarse:

  | DC function | EdgeX operation |
  |---|---|
  | `list_devices` | enumerate devices |
  | `get_commands` | enumerate commands for a device |
  | `read` | read a device/command value |
  | `write` | write a device/command value |

  This is the first batch. A dedicated mapping (EdgeX profile/command to a
  named DC function) is a second batch and requires a dynamic-registration
  check first: the current DC SDK exposes `DeviceDriver` with `@rpc` / `@emit`
  / `@periodic` and `DeviceRuntime`, and `DeviceConnectMCP` with `@tool` /
  `@event` decorators. No dynamic registration of EdgeX devices/functions was
  confirmed in the upstream README on 2026-12-23.

## 3. Model endpoint contract

`nereid-agent` configuration must carry only:

```yaml
model:
  base_url: <openai-compatible base url>
  model: model
  protocol: openai-compatible
  tool_calling: <verified per deployment>
  timeout_s: <int>
  max_steps: <int>
```

The default model name is `model`, matching the NereidForge
`openai_endpoint_info` output (`openai_base_url`, `openai_cluster_url`,
`openai_model`). vLLM startup currently does not enable tool calling
(`--enable-auto-tool-choice`, `--tool-call-parser` absent in
`NereidForge/python-backend/app/clients/k8s.py`); do not assume it works
until verified.

## 4. Confirmation policy

The first release requires human confirmation for:

- any `write` that changes robot motion, gripper, or other physical state;
- any action whose target device or parameters are ambiguous after
  `describe_fleet` / `list_devices` / `get_device_functions`;
- any action outside a pre-declared allow-list.

Read-only actions (`describe_fleet`, `list_devices`, `get_device_functions`,
`read`) proceed without confirmation. The agent records each decision and
each invocation in an audit log. The audit log is not a telemetry change.

## 5. Prototype acceptance

A prototype is accepted only when all of the following hold:

1. A natural-language request reaches `nereid-agent` through a separate App
   Service and is answered using only the four meta-tools.
2. The generic gateway device supports `list_devices`, `get_commands`,
   `read`, and `write` against a live EdgeX device.
3. The model endpoint is configured only with the contract in section 3,
   and a tool-calling check passes for that deployment.
4. A `write` to a physical state requires confirmation and is logged.
5. `NereidEdge` telemetry and northbound/southbound behavior are unchanged.

D2D mode is for isolated lab testing only. Production cross-network use
requires router/infrastructure mode.

## 6. Handoff

The implementation belongs in a new `nereid-agent` App Service, not in
`NereidEdge`. The handoff must include:

- the model-endpoint contract from section 3;
- the generic gateway device mapping from section 2;
- the confirmation policy from section 4;
- the acceptance checks from section 5.

No change to `NereidEdge` MQTT telemetry or northbound/southbound data
handling is part of this work. Do not redesign EdgeX data bridging, MQTT, or
unified device governance.
