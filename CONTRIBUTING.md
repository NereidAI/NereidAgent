<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# Contributing to NereidAgent

Thanks for taking the time to contribute. NereidAgent is an EdgeX Foundry
Application Service (`nereid-agent`) that provides natural-language control
of sensors and robots through MCP and Device Connect. This guide covers the
local toolchain, the commit rules, and the repository-specific conventions.

## Development setup

- Go, matching the `go.mod` directive and the Dockerfile base image once
  the skeleton lands.
- golangci-lint is required by `make lint` and `make verify` once the
  Makefile lands. The exact version is pinned in CI.

## Build and test commands

Only commands that exist in the repository are listed below. The
`cmd/nereid-agent` skeleton, `Makefile`, `Dockerfile`, and
`res/configuration.yaml` are the first deliverable; until they land, there
is no build or test target to run.

Once the skeleton lands, the expected gates are:

```bash
# Aggregate local gate: gofmt check, go vet, golangci-lint, the full test
# suite, and a linux/amd64 build. Run this before every submission.
make verify

# Individual gates.
make test          # Go unit tests via the project's test flags
make vet           # go vet
make lint          # golangci-lint
go test ./...      # Run the full test suite directly with the go tool
```

Container images, built locally only. Make never performs a docker login
or a push; GHCR publication is owned exclusively by the GitHub Actions
release workflows.

## Developer Certificate of Origin

Every contribution must be signed under the Developer Certificate of Origin.
Create commits with `git commit -s`, which adds a `Signed-off-by` trailer
using your configured git identity:

```bash
git -c user.name='Your Name' -c user.email='you@example.com' commit -s
```

The `Signed-off-by` trailer must match the commit author exactly. The
`DCO` GitHub Actions workflow (`.github/workflows/dco.yml`) checks every
non-merge commit in a pull request and fails the build when a matching
trailer is missing.

## SPDX license headers

Every hand-written source file starts with an SPDX header using the comment
form of its language:

- Go, shell, YAML, workflows, the Makefile, and dotfiles use the `//` or `#`
  comment form with `Copyright (C) 2026 NereidAI` and
  `SPDX-License-Identifier: Apache-2.0`.
- Markdown files use an HTML comment on the first line:
  `<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->`.
- Shell scripts place the header immediately after the shebang line.

Exceptions that intentionally carry no header: the `LICENSE` and `NOTICE`
legal texts, JSON files, `go.mod`/`go.sum` and other generated lock files.

## Language rules

- All code comments, committed documentation, commit messages, API response
  messages, and log messages are written in English.

## Boundaries

- This is a separate EdgeX App Service (`nereid-agent`), not a feature of
  `nereid-edge`. Do not change `NereidEdge` or `NereidForge`.
- No changes to NereidEdge MQTT telemetry or northbound/southbound data
  handling. No EdgeX data bridging, MQTT, or unified device governance.
- Model access is only an OpenAI-compatible endpoint (`BaseURL`, `Model`,
  `Protocol`, `ToolCalling`, timeout, max steps). No vLLM/llama.cpp-specific
  internals.
- The agent is the MCP client. Do not expose an `/mcp` server as the
  primary design.
- Robot safety (emergency stop, obstacle avoidance, collision protection)
  is deterministic and outside the LLM.

## Pull request checklist

- [ ] `make verify` passes locally once the skeleton lands.
- [ ] Every commit carries a matching `Signed-off-by` trailer.
- [ ] New source files carry the SPDX header in the correct comment form.
- [ ] Comments, docs, and user-facing strings are English-only.
- [ ] No secrets, credentials, internal hostnames, or private network
      addresses are committed; `.env.example` contains placeholders only.
- [ ] `NereidEdge` telemetry and northbound/southbound behavior are
      unchanged.
