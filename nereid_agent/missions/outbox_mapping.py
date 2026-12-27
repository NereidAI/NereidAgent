# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Map internal Mission journal events to ``nereid.event/v1`` envelopes."""
from __future__ import annotations

import json
import os
from typing import Any

from . import states

#: Internal journal vocabulary -> published agent-event-v1 event_type.
#: ``cancel_requested`` and ``recovery_paused`` are Agent-internal journal
#: details; the normative lifecycle still emits ``mission.canceled`` /
#: ``mission.safety_paused`` when the state transition completes.
MISSION_EVENT_TYPE_MAP = {
    states.EVENT_RECEIVED: "agent.accepted",
    states.EVENT_ACCEPTED: "mission.accepted",
    states.EVENT_PERSISTED: "mission.persisted",
    states.EVENT_STARTED: "mission.started",
    states.EVENT_STEP_STARTED: "mission.step.started",
    states.EVENT_STEP_SUCCEEDED: "mission.step.succeeded",
    states.EVENT_STEP_FAILED: "mission.step.failed",
    states.EVENT_RETRYING: "mission.step.retrying",
    states.EVENT_SKIPPED: "mission.step.skipped",
    states.EVENT_SAFETY_PAUSED: "mission.safety_paused",
    states.EVENT_COMPLETED: "mission.completed",
    states.EVENT_PARTIAL: "mission.partial",
    states.EVENT_FAILED: "mission.failed",
    states.EVENT_CANCELED: "mission.canceled",
    states.EVENT_EXPIRED: "mission.expired",
}


def _loads(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def build_mission_event_envelope(
    store: Any,
    *,
    journal_seq: int,
    mission_id: str,
    internal_type: str,
    state: str,
    step_id: str,
    payload: dict[str, Any],
    occurred_at: str,
) -> dict[str, Any] | None:
    """Build the normative outbox envelope for one journal row.

    Returns ``None`` for internal-only journal events that are not in the
    published ``agent-event/v1`` enum.
    """
    event_type = MISSION_EVENT_TYPE_MAP.get(internal_type)
    if event_type is None:
        return None

    mission = store.get_mission(mission_id) or {}
    correlation = dict(mission.get("correlation") or {})
    if mission.get("message_id"):
        correlation.setdefault("message_id", mission["message_id"])
    if mission.get("idempotency_key"):
        correlation.setdefault("idempotency_key", mission["idempotency_key"])

    capability = ""
    risk: str | None = None
    if step_id:
        step = store.get_step(mission_id, step_id)
        if step:
            capability = str(step.get("capability") or "")
            risk = str(step.get("risk") or "") or None

    result: Any = None
    error: dict[str, Any] | None = None
    if isinstance(payload, dict):
        if payload.get("result") is not None:
            result = payload["result"]
        error_code = payload.get("error_code")
        if error_code:
            error = {
                "code": str(error_code),
                "message": str(payload.get("error_message") or payload.get("reason") or ""),
            }
        elif internal_type == states.EVENT_SAFETY_PAUSED and payload.get("reason"):
            error = {"code": "safety_paused", "message": str(payload["reason"])}

    if internal_type == states.EVENT_STEP_SUCCEEDED and result is None and step_id:
        attempts = store.list_attempts(mission_id, step_id)
        succeeded = [a for a in attempts if a.get("state") == "succeeded"]
        if succeeded:
            result = succeeded[-1].get("result")
    if result is None and event_type in {
        "mission.completed",
        "mission.partial",
        "mission.canceled",
    }:
        result = dict(payload or {})
    if result is None:
        result = None

    edge_id = str(
        mission.get("edge_id")
        or correlation.get("edge_id")
        or os.environ.get("NEREIDAGENT_EDGE_ID", "edge-local")
    )
    envelope: dict[str, Any] = {
        # Leave event_id unset: EventOutboxStore assigns a real UUID while
        # keeping the persisted row stable for replay/idempotency.
        "event_type": event_type,
        "occurred_at": occurred_at,
        "source": {
            "product": "nereidagent",
            "device_id": str(mission.get("device_id") or "device-local"),
            "edge_id": edge_id,
        },
        "tenant_id": str(mission.get("tenant_id") or "tenant-local"),
        "correlation": correlation,
        "mission_id": mission_id,
        "state": state or str(mission.get("state") or ""),
        "canonical_hash": str(mission.get("canonical_hash") or ""),
        "artifact_refs": list((payload or {}).get("artifact_refs") or []),
        "result": result,
        "error": error,
    }
    if step_id:
        envelope["step_id"] = step_id
    if capability:
        envelope["capability"] = capability
    if risk:
        envelope["risk"] = risk
    return envelope
