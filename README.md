<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# NereidAgent

Status: **design only — no runtime code yet.** This repository is the
handoff target for a separate EdgeX App Service named `nereid-agent`
(new repo `NereidAgent`, service key `nereid-agent`, binary
`cmd/nereid-agent`, Go module `github.com/nereidai/nereidagent`).

## Purpose

Natural-language control of sensors and robots through MCP and Device
Connect, with model serving from NereidForge. The agent is the MCP
client; it calls the four Device Connect meta-tools
(`describe_fleet`, `list_devices`, `get_device_functions`,
`invoke_device`). It does not expose an `/mcp` server as the primary
design.

## Boundaries

- Separate from `NereidEdge` (service key `nereid-edge`): do not add
  agent features to `nereid-edge`, and do not change its MQTT telemetry
  or northbound/southbound data handling.
- EdgeX is one source of device data and commands, not the center of
  the design. No EdgeX data bridging, MQTT, or unified device governance.
- Model access is only an OpenAI-compatible endpoint (`BaseURL`,
  `Model`, `Protocol`, `ToolCalling`, timeout, max steps). No vLLM or
  llama.cpp-specific internals. NereidForge-generated endpoints default
  to no login / no TLS and must not be exposed to untrusted networks.
- Robot safety is deterministic and outside the LLM: emergency stop,
  obstacle avoidance, and collision protection must not depend on the
  model.

## First scenario and first cut

1. Human natural-language control (not event-triggered autonomy).
2. Generic gateway device first: `list_devices`, `get_commands`,
   `read`, `write`. Dedicated EdgeX profile/command functions are a
   second batch, after a dynamic-registration check.
3. Entry via `AddCustomRoute("/api/v4/agent/run")` on
   `NewAppService("nereid-agent")`; no default pipeline.
4. Model loop in `internal/agent`; tools in `internal/tools` +
   `internal/edgex` (native EdgeX clients); `internal/mcpclient`
   wraps a Device Connect MCP bridge (Python, stdio) behind the same
   `ToolProvider` interface.
5. Physical `write` requires a confirmation token; every invocation is
   audited. Emergency stop is a separate deterministic route.

## Documentation

- [Design](docs/design.md) — decisions, naming, model endpoint
  contract, confirmation policy, prototype acceptance.
- [Device Connect evaluation](docs/device-connect-evaluation.md) —
  source: `NereidRobot/docs/development/device-connect-evaluation.md`.
- [EdgeX SDK Go analysis](docs/edgex-sdk-go-analysis.md) — source:
  `NereidEdge/docs/research/edgex-sdk-go-analysis.md`.

## Next steps

1. Verify the model endpoint's tool-calling capability per deployment
   (vLLM startup currently has `--enable-auto-tool-choice` /
   `--tool-call-parser` absent).
2. Verify whether the Device Connect Python SDK supports dynamic
   registration of EdgeX devices/functions.
3. Build the `cmd/nereid-agent` skeleton with the layout in
   `docs/design.md` §1.2, plus unit tests against a fake OpenAI
   endpoint and a fake EdgeX core-command.
