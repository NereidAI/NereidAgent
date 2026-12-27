<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# Capability adapters

Place production brand adapter files here as top-level `*.yaml` / `*.yml`
files using the experimental `nereidagent.capabilities/v1` format.

- Files in this directory are loaded **once at startup**; malformed
  adapters or duplicate profile matches fail startup fast.
- Override the directory with `NEREIDAGENT_CAPABILITIES_DIR` (for example
  a mounted volume).
- This directory intentionally ships **no fake-brand adapters**: test
  fixtures live under `tests/fixtures/capabilities/` so they can never
  match a real EdgeX profile in the default load path.

See [`../../docs/capability-adapters.md`](../../docs/capability-adapters.md)
for the format and security policy.
