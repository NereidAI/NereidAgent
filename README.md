<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# NereidAgent

[![CI](https://github.com/NereidAI/NereidAgent/actions/workflows/ci.yml/badge.svg)](https://github.com/NereidAI/NereidAgent/actions/workflows/ci.yml)
[![Dev Images](https://github.com/NereidAI/NereidAgent/actions/workflows/publish-dev.yml/badge.svg)](https://github.com/NereidAI/NereidAgent/actions/workflows/publish-dev.yml)
[![Release](https://github.com/NereidAI/NereidAgent/actions/workflows/release.yml/badge.svg)](https://github.com/NereidAI/NereidAgent/actions/workflows/release.yml)
[![DCO](https://github.com/NereidAI/NereidAgent/actions/workflows/dco.yml/badge.svg)](https://github.com/NereidAI/NereidAgent/actions/workflows/dco.yml)
[![Go Report Card](https://goreportcard.com/badge/github.com/nereidai/nereidagent)](https://goreportcard.com/report/github.com/nereidai/nereidagent)
[![License](https://img.shields.io/github/license/NereidAI/NereidAgent)](LICENSE)
[![Architectures](https://img.shields.io/badge/arch-amd64%20%7C%20arm64-627185?logo=linux&logoColor=white)](https://github.com/NereidAI/NereidAgent/actions/workflows/release.yml)
[![Python](https://img.shields.io/badge/Python-3.10-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Go Reference](https://pkg.go.dev/badge/github.com/nereidai/nereidagent.svg)](https://pkg.go.dev/github.com/nereidai/nereidagent)
[![Conventional Commits](https://img.shields.io/badge/Conventional%20Commits-1.0.0-fe519e?logo=conventionalcommits&logoColor=white)](https://www.conventionalcommits.org/)
[![GHCR image](https://img.shields.io/badge/GHCR-image-2496ED?logo=docker&logoColor=white)](https://github.com/NereidAI/NereidAgent/pkgs/container/nereidagent)
[![EdgeX Foundry](https://img.shields.io/badge/EdgeX-4.0-blue.svg)](https://www.edgexfoundry.org/)

Status: **implemented in Python.** `nereid-agent` is an EdgeX App Service
built on the Python SDK (`app-functions-sdk-python`), importing
`device-connect-agent-tools` in-process. Python 3.10 is required:
the EdgeX Python SDK fails on 3.11, while Device Connect imports on
3.10 despite declaring `>=3.11` (see `requirements.txt`).

## Purpose

Natural-language control of sensors and robots through MCP and Device
Connect, with model serving from NereidForge. The agent is the MCP
client; it calls the five permanent Device Connect meta-tools
(`describe_fleet`, `list_devices`, `get_device_functions`,
`query_device`, `invoke_device`). It does not expose an `/mcp` server
as the primary design.

## Boundaries

- Separate from `NereidEdge` (service key `nereid-edge`): do not add
  agent features to `nereid-edge`, and do not change its MQTT telemetry
  or northbound/southbound data handling.
- EdgeX is one source of device data and commands, not the center of
  the design. No EdgeX data bridging, MQTT, or unified device governance.
- Model access is only an OpenAI-compatible **local** predictor
  endpoint (`BaseURL`, `Model`, `Protocol`, `ToolCalling`, timeout,
  max steps). Cloud model access is forbidden: large-scale planning is
  `NereidPilot`'s job; this service fills Plan parameters and selects
  among pre-approved tools. No vLLM or llama.cpp-specific internals.
  NereidForge-generated endpoints default to no login / no TLS and
  must not be exposed to untrusted networks.
- Robot safety is deterministic and outside the LLM: emergency stop,
  obstacle avoidance, and collision protection must not depend on the
  model.

## Contract (owned by NereidPilot)

The shared execution contract — Plan envelope, meta-tool catalogue,
Sage double gate, dispatch via NereidLink, and audit parity — is
defined in [`NereidPilot/docs/contract.md`](../NereidPilot/docs/contract.md)
with machine-readable schemas in
[`NereidPilot/contracts/`](../NereidPilot/contracts/). This repo
**cross-references** that contract; it does not redefine it. Changes
to the contract go through `NereidPilot` first, then are adopted here.

## First scenario and first cut

1. Human natural-language control (not event-triggered autonomy).
2. Generic gateway device first: `list_devices`, `get_commands`,
   `read`, `write`. Dedicated EdgeX profile/command functions are a
   second batch, after a dynamic-registration check.
3. Entry via `AddCustomRoute("/api/v3/agent/run")` on
   `NewAppService("nereid-agent")`; no default pipeline.
4. Model loop in `nereid_agent/agent.py`; the five meta-tools in
   `nereid_agent/tools.py` call `device-connect-agent-tools`
   (`discover` / `invoke`) in-process — no stdio bridge.
5. Physical `write` requires a one-time confirmation token or a durable
   Mission execution grant; every invocation is audited. Emergency stop
   is a separate deterministic route.

## Durable Mission delivery

The v0.0.1 slice adds SQLite-backed `mission/v1` intake, idempotent
`nereid.delivery/v1` handling, cooperative cancellation, and status
routes. Operators initialize the paired migration explicitly; see
[`docs/mission-delivery.md`](docs/mission-delivery.md) for the API,
trust boundary, recovery behavior, and current limitations.

The durable outgoing event/audit outbox, local Artifact v1 spool/manifest,
media/maintenance executors, explicit stoppable dispatcher seam and spool
retention cleaner are documented in
[`docs/outbox-artifacts.md`](docs/outbox-artifacts.md). The Agent persists,
executes and replays these records through injectable seams; the deterministic
local media producer is synthetic test/offline output only, and real Link/Edge
network transport, chunk upload clients and real media hardware producers
remain cross-repo follow-up work.

## Next steps

1. Verify the model endpoint's tool-calling capability per deployment
   (vLLM startup currently has `--enable-auto-tool-choice` /
   `--tool-call-parser` absent).
2. Verify whether the Device Connect Python SDK supports dynamic
   registration of EdgeX devices/functions.
3. The Python package is built; unit tests cover a fake OpenAI
   endpoint and a fake Device Connect backend.

## License

NereidAgent is licensed under the Apache License, Version 2.0. See
[LICENSE](LICENSE) and [NOTICE](NOTICE) for the license and
attribution notices.

## Acknowledgments

NereidAgent builds on [EdgeX Foundry](https://www.edgexfoundry.org/),
the vendor-neutral open-source edge IoT framework hosted by the Linux
Foundation. It is implemented as an EdgeX Application Service on top
of `app-functions-sdk-go` and the `go-mod-*` support libraries. The
EdgeX source code is available at
[github.com/edgexfoundry](https://github.com/edgexfoundry). NereidAgent
is an independent work, not part of, or endorsed by, EdgeX Foundry.
