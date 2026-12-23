<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# Deployment Guide

## Overview

`nereid-agent` is an EdgeX App Service (service key `nereid-agent`,
binary `cmd/nereid-agent`, Go module `github.com/nereidai/nereidagent`).
It provides natural-language control of sensors and robots through MCP
and Device Connect. It is separate from `nereid-edge`: do not add agent
features to `nereid-edge`, and do not change its MQTT telemetry or
northbound/southbound data handling.

Status: design only. The `cmd/nereid-agent` skeleton, `Makefile`,
`Dockerfile`, `docker-compose.yaml`, and `res/configuration.yaml` are
the first deliverable. This document records the deployment shape to
implement; it does not describe a runnable service yet.

## Entry point

- `NewAppService("nereid-agent")` + `AddCustomRoute("/api/v4/agent/run")`.
  No default pipeline.
- Model loop in `internal/agent`; tools in `internal/tools` +
  `internal/edgex` (native EdgeX clients); `internal/mcpclient` wraps a
  Device Connect MCP bridge (Python, stdio) behind the same
  `ToolProvider` interface.

## Configuration

`NereidAgent` config section via `LoadCustomConfig`, carrying only the
model endpoint contract from `docs/design.md` section 3:

```yaml
NereidAgent:
  base_url: <openai-compatible base url>
  model: model
  protocol: openai-compatible
  tool_calling: <verified per deployment>
  timeout_s: <int>
  max_steps: <int>
```

No vLLM or llama.cpp-specific flags. NereidForge-generated OpenAI
endpoints default to no login / no TLS and must not be exposed to
untrusted networks.

## Confirmation

Physical `write` requires a confirmation token; every invocation is
audited. Emergency stop is a separate deterministic route, not via the
LLM. See `docs/design.md` section 4.

## Verification before claiming done

- Unit tests with a fake OpenAI endpoint and a fake EdgeX core-command.
- One live run on a lab device for the generic gateway device
  (`list_devices`, `get_commands`, `read`, `write`).
- Tool-calling capability verified per deployment.
- `NereidEdge` telemetry and northbound/southbound behavior unchanged.

## Deployment modes

To be filled once the skeleton lands: bare metal, Docker, and Docker
Compose (external EdgeX network, `edgex_edgex-network`) against
`edgex-compose`. D2D mode is for isolated lab testing only; production
cross-network use requires router/infrastructure mode.
