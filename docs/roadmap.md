<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# NereidAgent Roadmap

- Date: 2026-12-23 (Asia/Shanghai)
- Status: design only. No runtime code yet.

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
5. Physical `write` requires a confirmation token; every invocation
   is audited. Emergency stop is a separate deterministic route.

## Next steps

1. Verify the model endpoint's tool-calling capability per deployment
   (vLLM startup currently has `--enable-auto-tool-choice` /
   `--tool-call-parser` absent).
2. Verify whether the Device Connect Python SDK supports dynamic
   registration of EdgeX devices/functions.
3. Build the `cmd/nereid-agent` skeleton with the layout in
   `docs/design.md` section 1.2, plus unit tests against a fake
   OpenAI endpoint and a fake EdgeX core-command.

## Boundaries

- Separate from `NereidEdge` (service key `nereid-edge`): do not add
  agent features to `nereid-edge`, and do not change its MQTT
  telemetry or northbound/southbound data handling.
- EdgeX is one source of device data and commands, not the center of
  the design. No EdgeX data bridging, MQTT, or unified device
  governance.
- Model access is only an OpenAI-compatible endpoint. No vLLM or
  llama.cpp-specific internals.
- Robot safety is deterministic and outside the LLM: emergency stop,
  obstacle avoidance, and collision protection must not depend on
  the model.
- The agent is the MCP client. It does not expose an `/mcp` server
  as the primary design.

## Prototype acceptance

See `docs/design.md` section 5. A prototype is accepted only when a
natural-language request reaches `nereid-agent` through a separate
App Service using only the four meta-tools, the generic gateway
device works against a live EdgeX device, the model endpoint is
configured only with the section 3 contract with a passing
tool-calling check, a physical `write` requires confirmation and is
logged, and `NereidEdge` telemetry and northbound/southbound
behavior are unchanged.
