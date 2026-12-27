# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Deterministic Mission state machine and step runner.

The runner executes persisted Missions step by step through an injectable
executor (production: :class:`ProviderStepExecutor` over ``DcProvider``;
tests: fake executors). It implements:

* append-only attempts/results and state events via :class:`MissionStore`;
* the capability-call budget checked before every call;
* per-step attempts with injected backoff sleeping (tests never really sleep);
* ``safe_pause`` / ``abort`` / ``continue`` failure policy and policy-driven
  skip;
* cooperative cancellation observed between steps and attempts, with
  best-effort ``navigation.cancel`` / ``locomotion.stop`` compensation;
* deadline expiry checks.

It deliberately does NOT implement arbitrary workflow-variable substitution,
parallel steps, scheduling or a background worker thread; the service runs
one Mission to its next terminal/paused point synchronously per call.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from . import states
from .control import MissionControl
from .errors import MissionError
from .store import MissionStore, snapshot_mission
from .validator import parse_timestamp

logger = logging.getLogger(__name__)

#: Internal-only context key. Only the server-side Mission runner may set it;
#: DcProvider rejects underscore keys arriving in tool *args*, and the HTTP
#: route never builds provider context from the JSON body.
GRANT_CONTEXT_KEY = "mission_grant_verified"


class StepExecutor(Protocol):
    def execute(self, step: dict[str, Any], context: dict[str, Any]) -> Any: ...


def build_mission_context(
    mission: dict[str, Any],
    step_id: str = "",
    *,
    envelope_correlation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct the server-verified provider context for a Mission step.

    Correlation comes from the persisted Mission ``correlation`` object,
    falling back to the delivery envelope correlation for fields the Mission
    left empty. The verified-grant marker is added here only.
    """
    correlation = dict(mission.get("correlation") or {})
    envelope_correlation = envelope_correlation or {}
    for key in (
        "session_id",
        "run_id",
        "work_request_id",
        "work_set_id",
        "job_id",
        "plan_id",
    ):
        if not correlation.get(key) and envelope_correlation.get(key):
            correlation[key] = envelope_correlation[key]
    authority = mission.get("authorization") or {}
    edge_id = str(
        mission.get("edge_id")
        or correlation.get("edge_id")
        or os.environ.get("NEREIDAGENT_EDGE_ID", "edge-local")
    )
    return {
        "tenant_id": mission["tenant_id"],
        "session_id": str(correlation.get("session_id", "")),
        "run_id": str(correlation.get("run_id", "")),
        "work_request_id": str(correlation.get("work_request_id", "")),
        "work_set_id": str(correlation.get("work_set_id", "")),
        "job_id": str(correlation.get("job_id", "") or ""),
        "mission_id": mission["mission_id"],
        "plan_id": str(correlation.get("plan_id", "")),
        "step_id": step_id,
        "edge_id": edge_id,
        "grant_id": str(mission.get("grant_id") or authority.get("grant_id") or ""),
        "mission_version": "mission/v1",
        GRANT_CONTEXT_KEY: True,
    }


class ProviderStepExecutor:
    """Execute one Mission step through the meta-tool provider or media seam.

    Read steps use ``query_device``; robot write/stop steps use
    ``invoke_device``. Recognized media/maintenance capabilities are routed to
    the injected :class:`nereid_agent.media.MediaExecutor`, which fails closed
    when no media producer adapter is configured for the device. The Mission
    grant context lets ordinary writes skip the interactive confirmation token
    while canonical hash, Sage gate and audit remain unchanged.
    """

    def __init__(self, provider: Any, *, media_executor: Any = None) -> None:
        self._provider = provider
        self._media_executor = media_executor

    def execute(self, step: dict[str, Any], context: dict[str, Any]) -> Any:
        from ..capabilities.catalog import CAPABILITIES
        from ..capabilities.media_catalog import MEDIA_CAPABILITIES

        capability = step["capability"]
        if capability in MEDIA_CAPABILITIES:
            if self._media_executor is None:
                raise MissionError(
                    f"no media executor is configured for {capability!r}; "
                    "media/maintenance execution fails closed",
                    code="media_adapter_unavailable",
                )
            return self._media_executor.execute(step, context)
        if self._provider is None:
            raise MissionError(
                f"no device provider is configured for {capability!r}",
                code="capability_executor_unavailable",
            )
        if capability not in CAPABILITIES:
            raise MissionError(
                f"no executor is configured for capability {capability!r}",
                code="capability_executor_unavailable",
            )
        # device_id is injected into the server context by MissionRunner.
        device_id = str(context.get("device_id", ""))
        if step["risk"] == "read":
            return self._provider.call(
                "query_device",
                {
                    "device_id": device_id,
                    "capability": capability,
                    "args": step["params"],
                },
                context,
            )
        result = self._provider.call(
            "invoke_device",
            {
                "device_id": device_id,
                "function": capability,
                "args": step["params"],
            },
            context,
        )
        if isinstance(result, dict) and result.get("confirmation_required"):
            # The grant bridge must prevent this; reaching it means the
            # context was not recognized as a server-verified Mission grant.
            raise MissionError(
                "provider requested an interactive confirmation despite "
                "verified Mission grant context",
                code="grant_bridge_rejected",
            )
        return result


def _artifact_refs_from_result(result: Any) -> list[dict[str, Any]]:
    """Extract safe artifact refs from a step result for events/audit."""
    if not isinstance(result, dict):
        return []
    refs = result.get("artifact_refs")
    if isinstance(refs, list) and all(isinstance(ref, dict) for ref in refs):
        return [dict(ref) for ref in refs]
    artifacts = result.get("artifacts")
    if isinstance(artifacts, list):
        out: list[dict[str, Any]] = []
        for manifest in artifacts:
            if not isinstance(manifest, dict):
                continue
            if "artifact_id" in manifest and "sha256" in manifest and "kind" in manifest:
                from ..outbox.artifacts import artifact_ref_from_manifest

                try:
                    out.append(artifact_ref_from_manifest(manifest))
                except KeyError:
                    continue
        return out
    return []


class MissionRunner:
    """Runs one persisted Mission deterministically to its next stopping point."""

    def __init__(
        self,
        store: MissionStore,
        *,
        executor: StepExecutor | None = None,
        provider: Any = None,
        media_executor: Any = None,
        sleeper: Callable[[float], None] | None = None,
        clock: Callable[[], datetime] | None = None,
        control: MissionControl | None = None,
    ) -> None:
        self.store = store
        self._provider = provider
        self.control = control or MissionControl.from_store(store)
        self._executor = executor or (
            ProviderStepExecutor(provider, media_executor=media_executor)
            if provider is not None or media_executor is not None
            else None
        )
        if self._executor is None:
            raise ValueError(
                "MissionRunner requires an executor, a provider or a media executor"
            )
        # Injected sleepers (tests) keep their exact call semantics; the
        # default real sleeper is replaced by an event-interruptible wait.
        self._sleep_injected = sleeper is not None
        self._sleep = sleeper or time.sleep
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    # -- public entry -----------------------------------------------------
    def run(self, mission_id: str) -> dict[str, Any]:
        self.control.mark_active(mission_id)
        try:
            return self._run_active(mission_id)
        finally:
            self.control.mark_inactive(mission_id)

    def _run_active(self, mission_id: str) -> dict[str, Any]:
        mission = self.store.require_mission(mission_id)
        if mission["state"] in states.TERMINAL_STATES:
            return self.snapshot(mission_id)

        if mission["state"] == states.ACCEPTED:
            self.store.update_state(
                mission_id, states.STARTED, mark_started=True
            )
            self.store.add_event(mission_id, states.EVENT_STARTED, state=states.STARTED)
            mission = self.store.require_mission(mission_id)

        deadline = parse_timestamp(mission["deadline"], "deadline")
        max_calls = int(mission["budget"]["max_capability_calls"])
        policy = mission["policy"]
        envelope_correlation = None  # persisted correlation is authoritative

        for step in self.store.list_steps(mission_id):
            if step["state"] == states.STEP_SUCCEEDED:
                continue  # idempotent resume after a pause/recovery

            if self._cancel_signaled(mission_id):
                self._finalize_canceled(mission_id, mission)
                return self.snapshot(mission_id)

            if self._clock() > deadline:
                self.store.update_state(
                    mission_id,
                    states.EXPIRED,
                    error_code="deadline_exceeded",
                    error_message="mission deadline passed before completion",
                    mark_finished=True,
                )
                self.store.add_event(
                    mission_id, states.EVENT_EXPIRED, state=states.EXPIRED
                )
                return self.snapshot(mission_id)

            # Budget is checked before the next provider call (attempt).
            mission = self.store.require_mission(mission_id)
            if int(mission["calls_used"]) >= max_calls:
                self._halt_on_policy(
                    mission_id,
                    mission,
                    code="budget_exhausted",
                    message=f"max_capability_calls={max_calls} reached",
                    policy=policy,
                    step_id=step["step_id"],
                )
                return self.snapshot(mission_id)

            outcome = self._run_step(mission, step, envelope_correlation, max_calls)
            if outcome == "canceled":
                return self.snapshot(mission_id)
            if outcome in ("paused", "failed"):
                return self.snapshot(mission_id)
            # "continue" / "succeeded" -> next ordered step

        final_steps = self.store.list_steps(mission_id)
        bad = [s for s in final_steps if s["state"] in (states.STEP_FAILED, states.STEP_SKIPPED)]
        if bad:
            terminal = states.PARTIAL
            event = states.EVENT_PARTIAL
        else:
            terminal = states.COMPLETED
            event = states.EVENT_COMPLETED
        self.store.update_state(mission_id, terminal, mark_finished=True)
        self.store.add_event(
            mission_id,
            event,
            state=terminal,
            payload={"steps_completed": sum(
                1 for s in final_steps if s["state"] == states.STEP_SUCCEEDED
            )},
        )
        return self.snapshot(mission_id)

    def snapshot(self, mission_id: str) -> dict[str, Any]:
        return snapshot_mission(self.store, mission_id)

    # -- cancellation control ---------------------------------------------
    def _cancel_signaled(self, mission_id: str) -> bool:
        """In-process event (prompt) OR durable DB flag (cross-process)."""
        if self.control.is_cancel_set(mission_id):
            return True
        return self.store.cancel_requested(mission_id)

    def _interruptible_sleep(self, mission_id: str, seconds: float) -> None:
        """Retry backoff that cancel can wake immediately.

        Injected test sleepers keep their exact recorded-call behaviour.
        The default real wait blocks on the Mission's sticky cancel event;
        a timeout is a normal backoff expiry and the attempt loop continues.
        """
        if self._sleep_injected:
            self._sleep(seconds)
            return
        self.control.event(mission_id).wait(timeout=seconds)

    # -- internals --------------------------------------------------------
    def _context_for(
        self, mission: dict[str, Any], step_id: str, envelope_correlation: dict[str, Any] | None
    ) -> dict[str, Any]:
        context = build_mission_context(
            mission, step_id, envelope_correlation=envelope_correlation
        )
        context["device_id"] = mission["device_id"]
        return context

    def _run_step(
        self,
        mission: dict[str, Any],
        step: dict[str, Any],
        envelope_correlation: dict[str, Any] | None,
        max_calls: int,
    ) -> str:
        """Run attempts for one step.

        Returns one of: ``succeeded``, ``continued``, ``skipped``,
        ``paused``, ``failed``, ``canceled``.
        """
        mission_id = mission["mission_id"]
        step_id = step["step_id"]
        retry = step["retry"]
        total_attempts = int(retry["max_attempts"]) + 1
        last_code = "step_failed"
        last_message = ""

        for attempt_no in range(1, total_attempts + 1):
            if self._cancel_signaled(mission_id):
                self._finalize_canceled(mission_id, mission)
                return "canceled"

            # Re-check budget immediately before each provider call too.
            current = self.store.require_mission(mission_id)
            if int(current["calls_used"]) >= max_calls:
                self._halt_on_policy(
                    mission_id,
                    current,
                    code="budget_exhausted",
                    message=f"max_capability_calls={max_calls} reached",
                    policy=mission["policy"],
                    step_id=step_id,
                )
                return "paused"

            self.store.increment_calls(mission_id)
            self.store.update_step(
                mission_id, step_id, state=states.STEP_STARTED, attempts=attempt_no
            )
            if attempt_no == 1:
                self.store.add_event(
                    mission_id,
                    states.EVENT_STEP_STARTED,
                    state=states.STARTED,
                    step_id=step_id,
                    payload={"capability": step["capability"], "attempt": attempt_no},
                )
            started_at = self.store._ts()  # noqa: SLF001 - same-package timestamp
            try:
                context = self._context_for(mission, step_id, envelope_correlation)
                result = self._executor.execute(step, context)
            except Exception as exc:  # noqa: BLE001 - recorded as a failed attempt
                last_code = str(getattr(exc, "code", "") or "step_failed")
                last_message = str(exc)
                self.store.add_attempt(
                    mission_id,
                    step_id,
                    attempt_no,
                    "failed",
                    error_code=last_code,
                    error_message=last_message,
                    started_at=started_at,
                    finished_at=self.store._ts(),  # noqa: SLF001
                )
                if attempt_no < total_attempts:
                    self.store.update_step(
                        mission_id, step_id, state=states.STEP_RETRYING,
                        attempts=attempt_no, last_error=f"{last_code}: {last_message}",
                    )
                    self.store.add_event(
                        mission_id,
                        states.EVENT_RETRYING,
                        step_id=step_id,
                        payload={
                            "next_attempt": attempt_no + 1,
                            "backoff_s": retry["backoff_s"],
                            "error_code": last_code,
                        },
                    )
                    if retry["backoff_s"] > 0:
                        self._interruptible_sleep(
                            mission_id, float(retry["backoff_s"])
                        )
                continue

            self.store.add_attempt(
                mission_id,
                step_id,
                attempt_no,
                "succeeded",
                result=result,
                started_at=started_at,
                finished_at=self.store._ts(),  # noqa: SLF001
            )
            self.store.update_step(
                mission_id,
                step_id,
                state=states.STEP_SUCCEEDED,
                attempts=attempt_no,
                result=result,
            )
            event_payload: dict[str, Any] = {"attempts": attempt_no}
            artifact_refs = _artifact_refs_from_result(result)
            if artifact_refs:
                event_payload["artifact_refs"] = artifact_refs
            self.store.add_event(
                mission_id,
                states.EVENT_STEP_SUCCEEDED,
                state=states.STARTED,
                step_id=step_id,
                payload=event_payload,
            )
            return "succeeded"

        # All attempts exhausted.
        self.store.update_step(
            mission_id,
            step_id,
            state=states.STEP_FAILED,
            attempts=total_attempts,
            last_error=f"{last_code}: {last_message}",
        )
        self.store.add_event(
            mission_id,
            states.EVENT_STEP_FAILED,
            state=states.STARTED,
            step_id=step_id,
            payload={"error_code": last_code, "error_message": last_message},
        )
        return self._apply_failure_policy(mission, step, last_code, last_message)

    def _apply_failure_policy(
        self,
        mission: dict[str, Any],
        step: dict[str, Any],
        code: str,
        message: str,
    ) -> str:
        mission_id = mission["mission_id"]
        step_id = step["step_id"]
        on_failure = step["on_failure"]
        allow_skip = bool(mission["policy"].get("allow_skip"))

        if on_failure == "abort":
            self.store.update_state(
                mission_id,
                states.FAILED,
                error_code=code,
                error_message=message,
                mark_finished=True,
            )
            self.store.add_event(
                mission_id, states.EVENT_FAILED, state=states.FAILED, step_id=step_id,
                payload={"error_code": code, "error_message": message},
            )
            return "failed"

        if on_failure == "continue":
            # Step stays failed; later steps still run; Mission ends partial.
            return "continued"

        # safe_pause (step-level)
        if allow_skip:
            self.store.update_step(mission_id, step_id, state=states.STEP_SKIPPED)
            self.store.add_event(
                mission_id,
                states.EVENT_SKIPPED,
                step_id=step_id,
                payload={"reason": "allow_skip", "error_code": code},
            )
            return "skipped"

        return self._pause(
            mission_id,
            code=code,
            message=message,
            reason=f"step_failed:{step_id}:{code}",
        )

    def _halt_on_policy(
        self,
        mission_id: str,
        mission: dict[str, Any],
        *,
        code: str,
        message: str,
        policy: dict[str, Any],
        step_id: str = "",
    ) -> str:
        """Budget/deadline-style halt honours the Mission-level policy."""
        if policy.get("on_step_failure") == "abort":
            self.store.update_state(
                mission_id, states.FAILED, error_code=code, error_message=message,
                mark_finished=True,
            )
            self.store.add_event(
                mission_id, states.EVENT_FAILED, state=states.FAILED, step_id=step_id,
                payload={"error_code": code},
            )
            return "failed"
        return self._pause(mission_id, code=code, message=message, reason=code)

    def _pause(self, mission_id: str, *, code: str, message: str, reason: str) -> str:
        self.store.update_state(
            mission_id,
            states.SAFETY_PAUSED,
            error_code=code,
            error_message=message,
            pause_reason=reason,
        )
        self.store.add_event(
            mission_id,
            states.EVENT_SAFETY_PAUSED,
            state=states.SAFETY_PAUSED,
            payload={"reason": reason, "error_code": code, "error_message": message},
        )
        return "paused"

    # -- cancellation -----------------------------------------------------
    def request_cancel(self, mission_id: str, reason: str = "") -> dict[str, Any]:
        # Signal the in-process event too; the service control plane normally
        # does this first, but direct runner callers stay supported.
        self.control.event(mission_id).set()
        mission = self.store.require_mission(mission_id)
        if mission["state"] in states.TERMINAL_STATES:
            return self.snapshot(mission_id)
        self.store.set_cancel_requested(mission_id)
        self.store.add_event(
            mission_id,
            states.EVENT_CANCEL_REQUESTED,
            step_id="",
            payload={"reason": reason},
        )
        return self.snapshot(mission_id)

    def _finalize_canceled(self, mission_id: str, mission: dict[str, Any]) -> None:
        compensation = self._best_effort_stop(mission)
        self.store.update_state(
            mission_id,
            states.CANCELED,
            pause_reason="cancel_requested",
            mark_finished=True,
        )
        self.store.add_event(
            mission_id,
            states.EVENT_CANCELED,
            state=states.CANCELED,
            payload={"compensation": compensation},
        )

    def _best_effort_stop(self, mission: dict[str, Any]) -> dict[str, Any]:
        """Best-effort navigation cancel + protective stop via the provider."""
        if self._provider is None:
            return {"attempted": False, "reason": "no_provider"}
        mission_id = mission["mission_id"]
        context = self._context_for(mission, "", None)
        context["step_id"] = "cancel-compensation"
        actions: list[dict[str, Any]] = []

        for step in self.store.list_steps(mission_id):
            if step["capability"] != "navigation.goal":
                continue
            goal_id = str(step["params"].get("goal_id") or "")
            if not goal_id and isinstance(step.get("result"), dict):
                goal_id = str(
                    (step["result"].get("result") or {}).get("goal_id")
                    or step["result"].get("goal_id")
                    or ""
                )
            try:
                self._provider.call(
                    "invoke_device",
                    {
                        "device_id": mission["device_id"],
                        "function": "navigation.cancel",
                        "args": {"goal_id": goal_id} if goal_id else {},
                    },
                    context,
                )
                actions.append({"action": "navigation.cancel", "goal_id": goal_id, "ok": True})
            except Exception as exc:  # noqa: BLE001 - best effort
                actions.append(
                    {"action": "navigation.cancel", "ok": False, "error": str(exc)}
                )

        try:
            self._provider.call(
                "invoke_device",
                {
                    "device_id": mission["device_id"],
                    "function": "locomotion.stop",
                    "args": {},
                },
                context,
            )
            actions.append({"action": "locomotion.stop", "ok": True})
        except Exception as exc:  # noqa: BLE001 - best effort
            actions.append({"action": "locomotion.stop", "ok": False, "error": str(exc)})
        return {"attempted": True, "actions": actions}
