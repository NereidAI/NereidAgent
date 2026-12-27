<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# Coding Agent Prompt — NereidAgent

You are implementing **NereidAgent**, the edge-side execution product
of the Nereid suite. Read these first, in order:

1. `../NereidOverview/docs/treaty/AGENTS.treaty.nereidai-root.md`
   (root treaty — read-only, never edit it from here).
2. `../NereidPilot/docs/contract.md` + `../NereidPilot/contracts/`
   (the shared execution contract — **owned by NereidPilot**; you
   implement it, never redefine it).
3. `README.md` and `docs/roadmap.md` (this repo's boundaries).
4. `nereid_agent/` (existing implementation — model loop, meta-tools,
   confirmation, EdgeX backend).

## What you build

An **EdgeX 4.0.2 App Service** (Python 3.10, `app-functions-sdk-python`)
that executes approved Plans from NereidPilot through the five permanent
Device Connect meta-tools (`describe_fleet`, `list_devices`,
`get_device_functions`, `query_device`, `invoke_device`). Agent decides
**how to do it**.

## Hard boundaries

- **Local predictors only.** The model endpoint is a local predictor
  (localhost / LAN / local inference). Cloud model access is
  forbidden: large-scale planning belongs to NereidPilot. `max_steps`
  ≤ 3 at the edge.
- **No re-planning.** Fill Plan parameters and select among
  pre-approved tools only. Standard steps execute deterministically;
  the local model intervenes only on ambiguity or exception. Never
  invent new device commands or targets.
- **Double gate.** Re-evaluate locally through NereidSage before
  every write; cloud approval does not imply edge permission.
- **Physical writes need a one-time confirmation token or a durable
  Mission execution grant** accepted by the local Mission service; every
  invocation is audited. Emergency stop is a separate deterministic route.
- **Separate from `NereidEdge`** (service key `nereid-edge`): do not
  add agent features there, and do not change its MQTT telemetry or
  northbound/southbound data handling.
- **No sibling imports.** Sibling repos are read-only.

## First cut

1. `AddCustomRoute("/api/v3/agent/run")` on
   `NewAppService("nereid-agent")`; no default pipeline.
2. Model loop in `nereid_agent/agent.py`; the five meta-tools in
   `nereid_agent/tools.py` call `device-connect-agent-tools`
   (`discover` / `invoke`) in-process — no stdio bridge.
3. Generic gateway device first; dedicated EdgeX profile/command
   functions second, after a dynamic-registration check.

## Verification

- Unit tests against a fake OpenAI endpoint and a fake Device Connect
  backend; contract tests against `NereidPilot/contracts/`.
- `make test`. No secrets in the repo.
- Commit with `git commit -s` (DCO sign-off). Draft PRs by default.
