<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# NereidAgent Roadmap

- Date: 2026-12-23 (Asia/Shanghai)
- Status: implemented in Python (EdgeX Python SDK + in-process
  `device-connect-agent-tools`).

## First scenario and first cut

1. Human natural-language control (not event-triggered autonomy).
2. Generic gateway device first: `list_devices`, `get_commands`,
   `read`, `write`. Dedicated EdgeX profile/command functions are a
   second batch, after a dynamic-registration check.
3. Entry via `AddCustomRoute("/api/v3/agent/run")` on
   `NewAppService("nereid-agent")`; no default pipeline.
4. Model loop in `nereid_agent/agent.py`; meta-tools in
   `nereid_agent/tools.py` call `device-connect-agent-tools` in-process.
5. Physical `write` requires a confirmation token; every invocation
   is audited. Emergency stop is a separate deterministic route.

## Next steps

1. Verify the model endpoint's tool-calling capability per deployment
   (vLLM startup currently has `--enable-auto-tool-choice` /
   `--tool-call-parser` absent).
2. Verify whether the Device Connect Python SDK supports dynamic
   registration of EdgeX devices/functions.
3. Built: `nereid_agent/` package, plus unit tests against a fake
   OpenAI endpoint and a fake Device Connect backend.

## Boundaries

- Separate from `NereidEdge` (service key `nereid-edge`): do not add
  agent features to `nereid-edge`, and do not change its MQTT
  telemetry or northbound/southbound data handling.
- EdgeX is one source of device data and commands, not the center of
  the design. No EdgeX data bridging, MQTT, or unified device
  governance.
- Model access is only an OpenAI-compatible **local** predictor
  endpoint. Cloud model access is forbidden: planning is
  `NereidPilot`'s job. No vLLM or llama.cpp-specific internals.
- Robot safety is deterministic and outside the LLM: emergency stop,
  obstacle avoidance, and collision protection must not depend on
  the model.
- The agent is the MCP client. It does not expose an `/mcp` server
  as the primary design.
- The shared execution contract (Plan envelope, meta-tool catalogue,
  Sage double gate, Link dispatch, audit) is owned by
  [`NereidPilot/docs/contract.md`](../../NereidPilot/docs/contract.md);
  this repo cross-references it and does not redefine it.

## Prototype acceptance

See `docs/design.md` section 5. A prototype is accepted only when a
natural-language request reaches `nereid-agent` through a separate
App Service using only the approved meta-tool set, the generic gateway
device works against a live EdgeX device, the model endpoint is
configured only with the section 3 contract with a passing
tool-calling check, a physical `write` requires confirmation and is
logged, and `NereidEdge` telemetry and northbound/southbound
behavior are unchanged.
