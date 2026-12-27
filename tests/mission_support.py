# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Shared factories/fakes for the Mission/delivery test slice.

All Mission shapes track the Pilot mission-v1.schema.json and the neutral
fixtures in contracts/capabilities/vectors/mission-examples.json
(mission-examples-v1); the local factory uses only catalog-owned
capabilities so standalone CI needs no sibling checkout.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from typing import Any

from nereid_agent.missions.migrate import migrate_up
from nereid_agent.missions.store import MissionStore


def iso_offset(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def make_mission(**overrides: Any) -> dict[str, Any]:
    """A valid mission/v1 package with one read step."""
    mission: dict[str, Any] = {
        "mission_schema_version": "mission/v1",
        "mission_id": "mission-test-001",
        "tenant_id": "tenant-test",
        "device_id": "dog-1",
        "issued_by": "nereidpilot",
        "work_authority": {
            "product": "nereidfleet",
            "job_id": "job-test-001",
            "assignment_id": "assignment-test-001",
        },
        "issued_at": iso_offset(-1),
        "deadline": iso_offset(60),
        "correlation": {
            "session_id": "sess-test-1",
            "run_id": "run-test-1",
            "work_request_id": "wr-test-1",
            "work_set_id": "ws-test-1",
            "job_id": "job-test-001",
            "mission_id": "mission-test-001",
            "plan_id": "plan-test-1",
        },
        "authorization": {
            "mode": "mission_envelope",
            "decision_id": "sage-decision-test-1",
            "decision_version": 1,
            "result": "allow",
            "trace_ref": "trace/mission-test-001",
            "grant_id": "grant-test-001",
        },
        "budget": {"max_capability_calls": 50, "max_duration_s": 3600},
        "policy": {
            "offline_execution": True,
            "on_step_failure": "safe_pause",
            "retry": {"max_attempts": 1, "backoff_s": 0},
            "allow_skip": False,
        },
        "steps": [
            {
                "step_id": "s1-battery",
                "capability": "status.battery",
                "risk": "read",
                "params": {},
                "timeout_s": 30,
                "retry": {"max_attempts": 0, "backoff_s": 0},
                "on_failure": "continue",
                "artifacts": [],
            }
        ],
    }
    mission.update(overrides)
    return mission


def make_step(step_id: str, capability: str, **overrides: Any) -> dict[str, Any]:
    risk = overrides.pop("risk", "read")
    step: dict[str, Any] = {
        "step_id": step_id,
        "capability": capability,
        "risk": risk,
        "params": overrides.pop("params", {}),
        "timeout_s": 30,
        "retry": {"max_attempts": 0, "backoff_s": 0},
        "on_failure": "continue",
        "artifacts": [],
    }
    step.update(overrides)
    return step


def make_envelope(
    *,
    operation: str = "agent.mission",
    payload: Any = None,
    scope: str | None = None,
    message_id: str = "msg-test-001",
    idempotency_key: str = "idem-test-001",
    **overrides: Any,
) -> dict[str, Any]:
    if scope is None:
        scope = {
            "agent.mission": "agent.mission.invoke",
            "agent.plan": "agent.plan.invoke",
            "agent.event": "agent.event.write",
            "artifact.upload": "artifact.write",
        }[operation]
    envelope: dict[str, Any] = {
        "delivery_version": "nereid.delivery/v1",
        "message_id": message_id,
        "idempotency_key": idempotency_key,
        "issued_at": iso_offset(-1),
        "expires_at": iso_offset(5),
        "tenant_id": "tenant-test",
        "gateway_id": "gateway-test-1",
        "device_id": "dog-1",
        "operation": operation,
        "correlation": {"mission_id": "mission-test-001"},
        "payload_type": "agent.mission/v1" if operation == "agent.mission" else "agent.plan/v1",
        "payload_version": "1.0.0",
        "payload": payload if payload is not None else make_mission(),
        "auth": {
            "mode": "link_machine_bearer",
            "scope": scope,
            "cloud_decision_ref": "sage-decision-test-1:v1",
        },
    }
    envelope.update(overrides)
    return envelope


def migrated_store(tmp_path, name: str = "missions.db") -> MissionStore:
    db = tmp_path / name
    migrate_up(db)
    return MissionStore.open(str(db))


class FakeExecutor:
    """Scripted step executor recording calls and sleeping nothing."""

    def __init__(self, behavior: Any = None) -> None:
        # behavior: dict[capability] -> result/Exception, a list consumed in
        # order, or a callable(step, context).
        self.behavior = behavior
        self.calls: list[dict[str, Any]] = []
        self.sleeps: list[float] = []

    def execute(self, step: dict[str, Any], context: dict[str, Any]) -> Any:
        self.calls.append({"step": copy.deepcopy(step), "context": dict(context)})
        behavior = self.behavior
        if isinstance(behavior, BaseException):
            raise behavior
        if callable(behavior):
            return behavior(step, context)
        if isinstance(behavior, list):
            item = behavior[min(len(self.calls) - 1, len(behavior) - 1)]
        elif isinstance(behavior, dict):
            item = behavior.get(step["capability"], {"ok": True})
        else:
            item = {"ok": True}
        if isinstance(item, Exception):
            raise item
        return item


class RecordingSleeper:
    def __init__(self) -> None:
        self.seconds: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.seconds.append(seconds)
