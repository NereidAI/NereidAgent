<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# NereidAgent — Agent Guide

## Status

Design only. No runtime code yet. The first deliverable is the
`cmd/nereid-agent` skeleton described in `docs/design.md` §1.2.

## Boundaries (do not break)

- This is a separate EdgeX App Service (`nereid-agent`), not a feature
  of `nereid-edge`. Do not change `NereidEdge` or `NereidForge`.
- No changes to NereidEdge MQTT telemetry or northbound/southbound
  data handling. No EdgeX data bridging, MQTT, or unified device
  governance.
- Model access is only an OpenAI-compatible endpoint (`BaseURL`,
  `Model`, `Protocol`, `ToolCalling`, timeout, max steps). No
  vLLM/llama.cpp-specific internals.
- The agent is the MCP client. Do not expose an `/mcp` server as the
  primary design.
- Robot safety (emergency stop, obstacle avoidance, collision
  protection) is deterministic and outside the LLM.

## First cut

1. `NewAppService("nereid-agent")` + `AddCustomRoute("/api/v4/agent/run")`;
   no default pipeline.
2. `internal/agent`: model loop, `tool_calls` parsing, `max_steps`.
3. `internal/tools` + `internal/edgex`: four meta-tools backed by a
   generic gateway device (`list_devices`, `get_commands`, `read`,
   `write`).
4. `internal/mcpclient`: stdio JSON-RPC adapter to a Device Connect
   MCP bridge, behind the same `ToolProvider` interface.
5. `internal/confirm`: confirmation tokens for physical `write`, audit
   log, deterministic emergency-stop route.

## Verification

- Unit tests with a fake OpenAI endpoint and a fake EdgeX
  core-command before claiming done.
- One live run on a lab device for the generic gateway device.
- Tool-calling capability must be verified per deployment before the
  agent relies on it.
- No secrets in the repository: use `<...>`-style placeholders.

## Documentation

- `docs/design.md` — decisions, naming, model endpoint contract,
  confirmation policy, prototype acceptance.
- `docs/device-connect-evaluation.md` — Device Connect evaluation
  (source: `NereidRobot`).
- `docs/edgex-sdk-go-analysis.md` — EdgeX SDK analysis (source:
  `NereidEdge`).
