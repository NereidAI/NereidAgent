<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# Deployment Guide

## Overview

`nereid-agent` is an EdgeX 4.0.2 App Service (service key `nereid-agent`,
Python 3.10 + `app-functions-sdk-python`). It executes approved Plans
from NereidPilot through the four Device Connect meta-tools, backed by
the EdgeX generic gateway (core-metadata / core-command). It is
separate from `nereid-edge`: do not add agent features there, and do
not change its MQTT telemetry or northbound/southbound handling.

The shared execution contract (Plan envelope, meta-tool catalogue,
Sage double gate, audit parity) is owned by
[`../../NereidPilot/docs/contract.md`](../../NereidPilot/docs/contract.md).

## Run with Docker Compose

```bash
cp .env.example .env   # set a LOCAL predictor BaseURL
docker compose up -d --build nereid-agent
curl http://localhost:59751/api/v3/ping
```

The service joins the external `edgex_edgex-network` and talks to
`edgex-core-metadata:59881` / `edgex-core-command:59882`.

## Routes (port 59751)

| Method + path | Purpose |
|---|---|
| `GET /api/v3/ping` | SDK liveness |
| `GET/POST /api/v3/agent/ping` | Agent liveness (no SDK work) |
| `POST /api/v3/agent/plan` | Contract entry: validate + execute a Plan envelope |
| `POST /api/v3/agent/run` | Free-text local debugging loop (not the cloud path) |
| `POST /api/v3/agent/confirm` | Consume a one-time write confirmation token |
| `POST /api/v3/agent/verify` | Probe the predictor's tool-calling capability |
| `POST /api/v3/agent/dispatch` | Validate a Plan and send via Link (or Mock) |
| `POST /api/v3/agent/emergency-stop` | Deterministic stop, never via the LLM |

## Configuration

All runtime settings are environment variables (see `.env.example`):

- `NEREIDAGENT_MODEL_BASEURL` / `_MODEL` / `_PROTOCOL` /
  `_TOOLCALLING` / `_TIMEOUTS` / `_MAXSTEPS` — local predictor only;
  `MAXSTEPS` is capped at 3 by the contract. Cloud BaseURLs are
  rejected at startup.
- `NEREIDAGENT_BACKEND` — `edgex` (default) or `dc`.
- `NEREIDAGENT_EDGE_X_CORE_METADATA_URL` / `_COMMAND_URL`.
- `NEREIDAGENT_SAGE_URL` — local Sage `/evaluate`; empty fails closed
  (writes blocked).
- `NEREIDAGENT_LINK_URL` — Link `command_task`; empty uses the mock.
- `NEREIDAGENT_AUDIT_PATH` — JSONL audit file, default
  `/app/data/audit.jsonl` on the `nereid-agent-data` volume.

## Confirmation and audit

Every physical write requires a one-time confirmation token issued on
the first `invoke_device` call and consumed by `/api/v3/agent/confirm`.
Each invocation is appended as a structured JSON line with
`plan_id`, Sage `decision_id`/`version`, `device_id`, token presence,
result and UTC timestamp.

## Verification

```bash
make install   # pip install -r requirements.txt -e ".[dev]"
make verify    # py_compile + pytest
```

Live smoke: `POST /api/v3/agent/plan` with a read-only
`list_devices` step returns the devices from core-metadata.
