<!-- Copyright (C) 2026 NereidAI; SPDX-License-Identifier: Apache-2.0 -->

# Research: products similar to NereidAgent

Status: research only (2026-12-25, Asia/Shanghai). Primary sources only:
official documentation and first-party repositories/specs. Blog summaries
and third-party comparisons were not used. Where a claim could not be
confirmed in a primary source, it is marked **Not found** rather than
inferred.

NereidAgent, as defined locally, is an edge agent service that:

1. runs an LLM model loop over an OpenAI-compatible **local** predictor
   endpoint;
2. calls four Device Connect meta-tools (`describe_fleet`,
   `list_devices`, `get_device_functions`, `invoke_device`) via an
   MCP-style tool surface;
3. requires a one-time confirmation token before physical writes;
4. re-evaluates locally with a Sage gate before every write (fail-closed);
5. runs as an EdgeX App Service; and
6. keeps safety (emergency stop / collision) deterministic and outside
   the LLM.

See `docs/contract.md` §2–§6 and `docs/design.md` in this repo. The six
questions applied to every candidate below are the six properties above,
plus audit. **No candidate fits all six.** The useful references are
split: MCP SDKs for the tool surface, OpenAI Agents SDK / LangGraph /
Microsoft Agent Framework for pause-and-approve, Home Assistant for a
device-tool catalogue, and EdgeX for the App Service hosting shape.

## Summary table

| Candidate | (1) Local model loop | (2) Tool discovery / calling | (3) Confirmation for writes | (4) Local fail-closed re-evaluation | (5) EdgeX App Service | (6) Deterministic safety outside LLM | Verdict |
|---|---|---|---|---|---|---|---|
| MCP Python SDK | No — transport/SDK, no loop | Yes — `tools/list`, `tools/call` | No (host-level, not SDK) | No | No | No | Tool-surface reference only |
| MCP TypeScript SDK | No — transport/SDK, no loop | Yes — same | No | No | No | No | Same as Python SDK |
| OpenAI Agents SDK | Yes, provider-agnostic (incl. local via providers) | Function tools + MCP servers (`require_approval`) | Yes — `needs_approval`, pause/resume `RunState` | No Sage equivalent; approval is per-call, not re-evaluation | No | No | Best HITL pattern; not an edge/device product |
| LangChain `create_agent` + LangGraph | Yes — model/tool loop, Ollama supported | Function calling + MCP adapters | Yes — `HumanInTheLoopMiddleware`, LangGraph interrupts | Middleware only; no device/Sage gate | No | No | Best general loop + interrupt reference |
| AutoGen | Yes, multi-agent | `McpWorkbench`, `max_tool_iterations` | Not found as first-class write gate | No | No | No | **Dropped: archived**; superseded by MAF |
| CrewAI | Yes, multi-agent crew | `BaseTool` list, function calling | Not found as write-confirmation verdict | No | No | No | Loop bounds only (`max_iter`); no safety gate |
| Microsoft Agent Framework | Yes, multi-agent workflow | Tools + MCP, approval-required tools | Yes — `ToolApprovalRequestContent`, session-bound, fail-closed | No Sage equivalent | No | No | Strongest HITL semantics; cloud-oriented |
| Google ADK | Yes, graph workflow | Tools, OpenAPI, MCP | Yes — tool confirmation flow (HITL) | No | No | No | Confirmation reference; Gemini-optimised |
| Strands Agents | Yes, agent loop, Ollama providers | Tools + MCP, hooks | Hooks / guardrails; no write-token model found | No | No | No | Loop controls (turn/token limits) only |
| Home Assistant LLM / conversation agents | Yes — conversation agents over local/cloud providers (incl. Ollama) | AI-tool sets (`Device control`, `Home Assistant`), MCP server/client | **No — explicitly does not ask before acting** | No — admin-only access control, not re-evaluation | No — runs in HA Core, not EdgeX | No — warnings only | Closest device-catalogue analogue; a negative safety reference |
| EdgeX App Service (app-functions SDK) | No model loop | Data pipelines / functions over EdgeX events, not LLM tools | No | No | **Yes — this is the hosting shape** | No | Hosting reference only; no agent logic |
| ROS 2 / Nav2 / MoveIt 2 | No LLM loop | Actions/services/topics, not MCP | No LLM confirmation | Plan-then-execute separation, collision checking | No | Partial — deterministic control outside LLM | Safety/actuation reference, not an agent |
| Ollama (local predictor) | Predictor only, no agent loop | OpenAI-compatible `/v1` + native `/api` | No | No | No | No | Local-endpoint reference only |

## 1. MCP Python SDK

- **Model loop / step bounds:** Not found — the SDK provides server/client
  transports (stdio, Streamable HTTP, SSE) and schema generation from type
  hints; it runs no model loop and imposes no step bound. Source:
  https://github.com/modelcontextprotocol/python-sdk (README: "What is
  MCP?", "Features", "A client in 10 lines").
- **Tool discovery / calling:** `Client.call_tool(name, args)` over a
  transport; servers expose tools/resources/prompts whose schemas are
  generated from Python type hints and validated on call. Source: same
  README, server/client examples.
- **Confirmation / HITL:** Not found in the SDK itself. The SDK lists
  OAuth, authorization and OpenTelemetry as production concerns, but no
  confirmation-token or approval verdict. Source: same README, "Features".
- **Local re-evaluation / fail-closed safety:** Not found. No gate,
  policy or fail-closed behaviour is documented in the fetched README.
- **Audit:** OpenTelemetry tracing is listed as a feature; no audit-field
  contract (plan id, decision version, token presence) was found. Source:
  same README.
- **Fit:** Reference for the meta-tool surface only: a typed Python
  function becomes a schema-validated MCP tool, and a client calls it by
  exact name. The four Nereid meta-tools map naturally onto this, but the
  Sage gate, confirmation token and EdgeX hosting must be built around
  it, not taken from it.

## 2. MCP TypeScript SDK

- **Model loop / step bounds:** Not found — same position as the Python
  SDK: server/client libraries, transports, auth helpers. Source:
  https://github.com/modelcontextprotocol/typescript-sdk (README,
  "Overview", "Packages").
- **Tool discovery / calling:** `McpServer.registerTool` with a
  Standard-Schema `inputSchema`; client lists and calls tools. Source:
  same README, "Getting Started".
- **Confirmation / HITL:** Not found. **Local re-evaluation:** Not
  found. **Audit:** Not found beyond transport-level concerns.
- **Fit:** Same as §1. Choose Python or TypeScript by the EdgeX
  implementation language, not by agent semantics — neither SDK supplies
  them.

## 3. OpenAI Agents SDK (Python)

- **Model loop / step bounds:** `Agent` + `Runner.run` loops model and
  tool calls until completion; provider-agnostic (OpenAI Responses /
  Chat Completions plus 100+ other LLMs via LiteLLM / any-llm), so a
  local OpenAI-compatible predictor is reachable, but no edge step bound
  (e.g. `max_steps ≤ 3`) is a built-in concept. Source:
  https://github.com/openai/openai-agents-python (README, "Core
  concepts", "Get started").
- **Tool discovery / calling:** Function tools, MCP servers (local
  `MCPServerStdio`/`StreamableHttp`, hosted `HostedMCPTool`), hosted
  tools, handoffs, and agents-as-tools. Source: same README.
- **Confirmation / HITL:** Strongest open-source pattern found.
  `needs_approval=True` (or a per-call callable) pauses the run; the
  result surfaces `interruptions` with tool name and arguments; the
  caller `approve()`s or `reject()`s via a serialisable `RunState` and
  resumes the original run. Callable approval rules fail closed on
  malformed/uninspectable arguments. MCP servers support
  `require_approval`. Source:
  https://openai.github.io/openai-agents-python/human_in_the_loop/
  ("Marking tools that need approval", "How the approval flow works").
- **Local re-evaluation / fail-closed safety:** Not found as a
  re-evaluation gate. Approval is decided once per call (or sticky
  `always_approve`); there is no second, local, pre-write evaluation
  against a pinned policy version, and the docs warn that approval does
  not guarantee exactly-once execution — idempotency keys are the
  application's job. Source: same HITL page, "Recovering after a crash".
- **Audit:** Built-in tracing of runs (traces/spans) and session
  persistence; no `plan_id` / Sage `decision_id + version` contract.
  Source: same README, "Tracing", "Sessions".
- **Fit:** Copy the pause → `RunState` → approve/reject → resume shape
  for the confirmation token, and the fail-closed-on-uninspectable-
  arguments rule. Do not copy `always_approve`: NereidAgent's token is
  one-time and bound to `plan_id` + step + exact arguments, re-checked
  locally by Sage before the write.

## 4. LangChain `create_agent` + LangGraph

- **Model loop / step bounds:** `create_agent` is a model/tool loop
  ("model calling tools in a loop until a task is complete"); default
  recursion limit is 9,999 steps, with `ModelCallLimitMiddleware` /
  `recursion_limit` available to cap it — i.e. a bound exists but must be
  set deliberately, and the default is far above the edge `max_steps ≤ 3`.
  Source: https://docs.langchain.com/oss/python/langchain/agents
  ("Core components", "Fault tolerance").
- **Tool discovery / calling:** Python callables / LangChain tools,
  provider-prefixed model selection including `ollama:<model>`; MCP is
  via separate adapters. Source: same page, model and tools sections.
- **Confirmation / HITL:** `HumanInTheLoopMiddleware(interrupt_on=...)`
  pauses before named tools (e.g. `write_file`); LangGraph adds
  interrupts with checkpointed state and resume. Source: same page,
  "Steering"; https://docs.langchain.com/oss/python/langgraph/overview
  ("Human-in-the-loop").
- **Local re-evaluation / fail-closed safety:** Guardrails middleware
  (e.g. PII) intercepts data flow, but no device/Sage-style
  pre-write re-evaluation against a versioned decision was found.
- **Audit:** LangSmith tracing/evaluation is the audit story; no
  plan/decision parity contract. Source: LangGraph overview, "Integrations".
- **Fit:** The cleanest *general* loop + interrupt reference, and the
  Ollama example proves a local predictor fits the `provider:model`
  shape. But it is a harness, not a device agent: the four meta-tools,
  the token, and the Sage gate are all application code.

## 5. AutoGen — dropped

- **Status:** The first-party README marks the project archived and no
  longer maintained, advises against production use, and points new
  users to Microsoft Agent Framework. Source:
  https://github.com/microsoft/autogen (README, "AutoGen" banner).
- **Model loop / step bounds:** `AssistantAgent` with `max_tool_iterations`
  (e.g. 10 in the MCP example); MCP via `McpWorkbench`. Source: same
  README, "MCP Server".
- **Confirmation / fail-closed re-evaluation / audit:** Not found as a
  write-confirmation or local re-evaluation model in the fetched primary
  sources.
- **Fit:** Historical reference only. Any AutoGen pattern should be
  re-checked in its successor, §7.

## 6. CrewAI

- **Model loop / step bounds:** Agent loop bounded by `max_iter`
  (default 20), `max_execution_time`, `max_rpm`, `max_retry_limit`
  (default 2); tools are a `List[BaseTool]`. Source:
  https://docs.crewai.com/concepts/agents ("Agent Attributes").
- **Tool discovery / calling:** Static tool list per agent (CrewAI
  Toolkit, LangChain tools); no MCP discovery in the fetched primary
  source. **Confirmation / HITL:** Not found — no first-class
  confirmation verdict for writes in the fetched docs.
  **Local re-evaluation / fail-closed safety:** Not found.
  **Audit:** `step_callback`, `verbose` logs only.
- **Fit:** A bound-and-retry vocabulary (`max_iter`, retry limits) and
  nothing else. CrewAI's multi-agent crews are the opposite shape from
  NereidAgent's single, bounded, local loop.

## 7. Microsoft Agent Framework (successor to AutoGen)

- **Model loop / step bounds:** Graph-based multi-agent workflows
  (sequential, concurrent, handoff, group collaboration) with
  checkpointing, streaming, human-in-the-loop and time-travel; Python
  and .NET, providers including Foundry/Azure OpenAI/OpenAI. No
  edge-specific step bound found. Source:
  https://github.com/microsoft/agent-framework (README, "Key Features").
- **Tool discovery / calling:** Function tools and MCP integration;
  tools are wrapped as approval-required. Source: same README, plus
  https://learn.microsoft.com/en-us/agent-framework/agents/tools/tool-approval
  (fetched in the Sage research batch).
- **Confirmation / HITL:** Approval-required tools return a
  `ToolApprovalRequestContent` instead of executing; the caller approves
  or rejects and resumes the same session; fabricated or replayed
  responses are ignored (fail-closed). Source: same tool-approval page.
- **Local re-evaluation / fail-closed safety:** The approval binding is
  session-scoped; no second local re-evaluation against a pinned
  decision version was found. **Audit:** OpenTelemetry integration is
  built in; no plan/decision audit contract.
- **Fit:** The best HITL *semantics* found (bind approval to the pending
  request, ignore replays, re-validate after argument mutation), but a
  cloud multi-agent framework, not an EdgeX device agent. Borrow the
  binding rules; implement the Sage gate separately.

## 8. Google ADK

- **Model loop / step bounds:** Graph-based workflow runtime with
  routing, fan-out/fan-in, loops, retry, state, and nested workflows;
  model-agnostic but optimised for Gemini. No edge step bound found.
  Source: https://github.com/google/adk-python (README, "Key Features").
- **Tool discovery / calling:** Pre-built tools, custom functions,
  OpenAPI specs, MCP tools. Source: same README.
- **Confirmation / HITL:** A "Tool Confirmation" flow guards tool
  execution with explicit confirmation and custom input. Source: same
  README, "Key Features". **Local re-evaluation / fail-closed safety:**
  Not found beyond that confirmation. **Audit:** Built-in evaluation of
  final response and step-by-step trajectory; no decision-version
  contract.
- **Fit:** Confirmation-flow reference. The Gemini optimisation and
  Cloud Run / Agent Engine deployment targets make it a poor fit as the
  edge runtime; the confirmation idea is portable.

## 9. Strands Agents

- **Model loop / step bounds:** Agent loop with lifecycle controls:
  turn limits, token budgets, cancellation, stop reasons; model
  portability including Ollama. Source:
  https://github.com/strands-agents/sdk-python (README, "Why Strands").
- **Tool discovery / calling:** Tools plus MCP; hooks intercept steps
  to log, validate or redirect. Source: same README.
- **Confirmation / HITL:** Guardrails catch mistakes before they run;
  steering handlers correct the agent. No one-time confirmation-token
  model for writes was found. **Local re-evaluation / fail-closed
  safety:** Not found. **Audit:** Tracing of every decision by default.
- **Fit:** A good "own the loop" SDK with explicit limits, but the
  safety story is hooks and guardrails, not a pre-write gate. Useful
  only as a loop-controls reference.

## 10. Home Assistant — LLM / conversation agents

- **Model loop / step bounds:** Conversation agents (OpenAI, Anthropic,
  Gemini, Ollama integrations) call AI tools in a loop; no step bound
  documented in the fetched primary source. Source:
  https://www.home-assistant.io/integrations/llm/ ("Sets of AI tools").
- **Tool discovery / calling:** Two built-in AI-tool sets — **Device
  control** (exposed entities only) and **Home Assistant** (all
  entities, logs, config; admin-only). Tools are chosen per
  conversation agent; the MCP Server integration exposes the same sets
  to external AI apps, and the MCP Client integration adds a set per
  connected server. Source: same page, "Sets of AI tools" and
  "Supported functionality".
- **Confirmation / HITL:** **Negative reference.** The page warns:
  "The **Home Assistant** set of AI tools can control every entity and
  change Home Assistant itself. It doesn't ask you before it acts." The
  mitigation is scoping (separate assistant, Device control only), not
  a confirmation token. Source: same page, "Risk of unintended device
  actions".
- **Local re-evaluation / fail-closed safety:** Access control is
  admin-only for the Home Assistant set and entity-exposure scoping for
  Device control; there is no pre-write re-evaluation, and the page
  warns the agent can delete areas/floors or change entity IDs and
  break automations. Source: same page, "Who can use" and "Risk of
  automations that stop working".
- **Audit:** Action history exists for `call_action`; no decision or
  token audit contract. Source: same page.
- **Fit:** The closest real device-tool catalogue (discovery →
  per-type tools → `call_action`), and a concrete demonstration of why
  NereidAgent's confirmation token and Sage re-evaluation must exist:
  Home Assistant's own docs show what happens without them.

## 11. EdgeX App Service (app-functions SDK)

- **Model loop / step bounds:** None — the SDK provides plumbing for
  processing/transforming/exporting EdgeX data (event pipelines and
  functions), not an LLM loop. Source:
  https://github.com/edgexfoundry/app-functions-sdk-go (README).
- **Tool discovery / calling:** EdgeX events and application functions;
  no LLM tool surface. **Confirmation / re-evaluation / audit:** Not
  found. **Safety:** Not found.
- **Fit:** Hosting-shape reference only: this is what "runs as an
  EdgeX App Service" means mechanically. The agent loop, meta-tools
  and Sage gate are application code inside the service; nothing in
  the SDK supplies them.

## 12. ROS 2 / Nav2 / MoveIt 2

- **Model loop / step bounds:** No LLM loop. Nav2/MoveIt plan and
  execute motion deterministically. **Tool discovery / calling:** ROS 2
  topics/services/actions, not MCP. **Confirmation:** No LLM
  confirmation model. **Local re-evaluation:** Plan-then-execute
  separation (e.g. `plan()` then `execute()`), action goal acceptance
  checks, and collision checking by default in planning. **Audit:**
  Not found as an agent audit contract.
- **Fit:** Safety reference for property (6): deterministic control
  outside the LLM, with a checked plan separated from execution. This
  is the shape NereidAgent's emergency-stop / collision interlocks
  should follow, but it provides no agent, tool surface or gate.

## 13. Ollama (local predictor)

- **Model loop / step bounds:** None — a predictor server, not an
  agent. **Tool discovery / calling:** Not applicable; it serves
  models over a native API and an OpenAI-compatible `/v1` surface.
  Source: https://docs.ollama.com/api ("Base URLs", "OpenAI
  compatibility").
- **Confirmation / re-evaluation / audit:** Not found.
- **Fit:** Endpoint reference only: `http://localhost:11434/v1` is the
  shape of the local OpenAI-compatible predictor NereidAgent resolves
  from its predictor list. The loop, tools and gate sit above it.

## Implications for NereidAgent / NereidPilot

1. **Build the meta-tool surface on an MCP SDK, but do not expect it
   to supply safety.** The Python (or TS) SDK gives typed, schema-
   validated tools and a `tools/list` → `tools/call` client (§1–2).
   Confirmation, the token, and the Sage gate are application code
   around it — exactly the gap Home Assistant's warnings illustrate
   (§10).

2. **Copy the pause-and-approve shape, tighten it to one-time,
   argument-bound tokens.** OpenAI Agents SDK `needs_approval` +
   `RunState` (§3) and MAF session-bound approval (§7) are the best
   primary-source patterns. NereidAgent must go further: token bound
   to `plan_id` + `step_id` + exact arguments, single use, no
   `always_approve`, and re-checked locally before the write (§3, §7).

3. **The Sage re-evaluation is the differentiator — none of the
   surveyed frameworks has it.** HITL everywhere is "ask once, then
   run". NereidAgent's second, local, fail-closed evaluation against a
   pinned decision version (§4 of the contract) has no precedent in
   these sources; it must be designed and tested as first-party code,
   including expired-version blocking and uninspectable-argument
   fail-closed behaviour (§3).

4. **Keep the edge loop tiny and deterministic by default.**
   Framework defaults run to thousands of steps (§4) or 20 iterations
   (§6); the contract caps the edge at `max_steps ≤ 3` with the model
   intervening only on ambiguity or exception. Adopt the frameworks'
   *limit* mechanisms (turn limits, recursion caps, `max_iter`), not
   their defaults, and keep standard steps deterministic.

5. **EdgeX hosting is a pipeline, not an agent.** The app-functions
   SDK (§11) supplies event plumbing only. The App Service must wrap
   the predictor loop, meta-tool dispatch, token store and Sage
   re-evaluation itself; do not expect the SDK to contribute agent
   semantics.

6. **Deterministic safety stays outside the model.** ROS 2/Nav2/MoveIt
   (§12) show the correct split — checked plan, then execution, with
   collision checking in the planner. No surveyed agent framework
   provides an emergency-stop interlock; NereidAgent's must be
   deterministic code in the actuation path, not a prompt or a
   confirmation.

7. **Audit parity is a contract, not a tracing feature.** OpenAI
   tracing, LangSmith, ADK evaluation and Strands tracing (§3, §4, §8,
   §9) all record runs, but none records `plan_id` + Sage
   `decision_id + version` + confirmation-token presence + result per
   write. That field set must be emitted by NereidAgent itself and
   matched by Pilot (§6 of the contract).

8. **Local predictor is an endpoint, not a policy.** Ollama's
   OpenAI-compatible `/v1` (§13) confirms the wire shape; the
   local-only policy, predictor-list resolution, timeout and step
   bounds remain NereidAgent deployment policy, enforced outside the
   model.
