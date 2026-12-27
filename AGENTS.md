# AGENTS.md — NereidAgent

Read the NereidAI root treaty first (read-only, never edit it from here):

- `../NereidOverview/docs/treaty/AGENTS.treaty.nereidai-root.md`

This file holds only NereidAgent-specific rules. The design lives in
[`docs/roadmap.md`](docs/roadmap.md); the shared execution contract
lives in [`../NereidPilot/docs/contract.md`](../NereidPilot/docs/contract.md)
and is owned by `NereidPilot`. This repo implements the contract; it
never redefines it. Record decisions in those docs, not in chat only.

## Boundaries (non-negotiable)

- **Independent product.** NereidAgent is its own repository, its own
  image (`ghcr.io/nereidai/nereidagent`), its own release tags. It is
  not a feature of `NereidPilot`, `NereidEdge`, `NereidLink` or
  `NereidFleet`; sibling repos are read-only (treaty §6).
- **Edge only.** NereidAgent is an EdgeX 4.0.2 App Service
  (`NewAppService("nereid-agent")`, no default pipeline). It never
  plans: large-scale planning belongs to NereidPilot. It executes
  approved Plans through the five permanent meta-tools:
  `describe_fleet`, `list_devices`, `get_device_functions`,
  `query_device`, and `invoke_device`.
- **Local predictors only.** The model endpoint is a local predictor
  (localhost / LAN / local inference). Cloud model access is forbidden;
  `max_steps` ≤ 3 at the edge. No vLLM/llama.cpp internals.
- **Double gate.** Re-evaluate locally through NereidSage before every
  write; cloud approval does not imply edge permission. Physical
  writes require a one-time confirmation token or a durable Mission
  execution grant accepted by the local Mission service; every
  invocation is audited. Emergency stop is a separate deterministic
  route and is never exposed through Plan, Mission, or meta-tool calls.
- **Separate from `NereidEdge`** (service key `nereid-edge`): do not
  add agent features there, and do not change its MQTT telemetry or
  northbound/southbound data handling.

## Build baseline

- Python 3.10 (the only version where the EdgeX Python SDK runs).
  `make test` runs unit + lint + type check; `make verify` is the gate.
- No `VERSION` file; git tags (`v*`, bare SemVer) are the single
  version source. Makefile builds locally only — never pushes.
- Air-gapped by design: public image coordinates only; no internal
  registry hostname in tracked files.

## Verification before completion

- Contract tests: Plan envelope schema, meta-tool catalogue, Sage
  evaluation contract, audit field parity with `NereidPilot`.
- `make test` (unit + lint + type check).
- No secrets in the repo; operator tokens come from env/secret store
  at runtime.
