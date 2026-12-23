<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# Logging

## Purpose

`nereid-agent` logs to stdout. The audit log records each decision
and each invocation for the confirmation policy in
`docs/design.md` section 4. The audit log is not a telemetry change:
`NereidEdge` MQTT telemetry and northbound/southbound behavior are
unchanged.

## Design

- The agent keeps logging to stdout, unchanged.
- Physical `write` requires a confirmation token; every invocation
  is audited. Emergency stop is a separate deterministic route, not
  via the LLM.
- No secrets in the repository: use `<...>`-style placeholders.

## Status

Design only. The `cmd/nereid-agent` skeleton, entrypoint, and
`internal/confirm` audit-log implementation are the first
deliverable. Container log bounding (`json-file` `max-size` /
`max-file`) and any entrypoint log rotation are to be defined with
the skeleton, not assumed from `NereidEdge`.
