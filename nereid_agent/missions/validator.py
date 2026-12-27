# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Mission v1 validation, normalization and canonical hashing.

Implements the Agent boundary around the Pilot-owned
``contracts/capabilities/mission-v1.schema.json`` (mission/v1). The JSON
Schema file remains normative in NereidPilot; this module performs the
operational checks the runner needs (catalog binding, safety prohibition,
bounds) and normalizes the one field the Agent accepts more leniently than
the committed schema: ``budget.max_capability_calls`` defaults to ``50``
when omitted.

Catalog binding uses two published mirrors:

* ``robot-capabilities/v1@1.0.0`` (the nine read/write/stop/safety
  capabilities) in :data:`nereid_agent.capabilities.catalog.CAPABILITIES`;
* ``media-capabilities/v1@1.0.0`` (``media.capture_still``,
  ``media.record_clip`` and ``artifact.collect_logs``) in
  :data:`nereid_agent.capabilities.media_catalog.MEDIA_CAPABILITIES`.

A media/maintenance step is accepted only when its capability is in the
media catalog, its risk matches the published class, and its parameters pass
the media catalog validation; any unknown media/maintenance id or invalid
parameter is rejected fail-closed. Execution requires a registered media
producer adapter at runtime and otherwise fails closed.
``strict_catalog=True`` restricts binding to the robot catalog only (used by
owner review/standalone checks).
"""
from __future__ import annotations

import copy
import hashlib
from datetime import datetime
from typing import Any

from ..capabilities.canonical import CanonicalError, canonical_json
from ..capabilities.catalog import CAPABILITIES
from ..capabilities.media_catalog import (
    MEDIA_CAPABILITIES,
    MEDIA_CATALOG_COORDINATE,
    normalize_media_params,
)
from .errors import MissionValidationError

MISSION_SCHEMA_VERSION = "mission/v1"

#: Mission step risk enum from mission-v1.schema.json (safety intentionally
#: absent: emergency/safety capabilities are forbidden as Mission steps).
STEP_RISKS = ("read", "write", "stop", "media", "maintenance")

#: Mission-level failure policy enum.
MISSION_ON_FAILURE = ("safe_pause", "abort")

#: Step-level failure policy enum (adds continue).
STEP_ON_FAILURE = ("safe_pause", "abort", "continue")

#: Risk classes whose executors are delivered by later slices
#: (artifact spool/upload and maintenance workflows).
DEFERRED_STEP_RISKS = ("media", "maintenance")

#: Boundary default for budget.max_capability_calls when omitted.
DEFAULT_MAX_CAPABILITY_CALLS = 50

_REQUIRED_TOP_LEVEL = (
    "mission_schema_version",
    "mission_id",
    "tenant_id",
    "device_id",
    "issued_by",
    "work_authority",
    "issued_at",
    "deadline",
    "correlation",
    "authorization",
    "budget",
    "policy",
    "steps",
)


def parse_timestamp(value: Any, field: str) -> datetime:
    """Parse an ISO-8601 timestamp (accepts the trailing ``Z`` form)."""
    if not isinstance(value, str) or not value:
        raise MissionValidationError(f"{field} must be a non-empty ISO-8601 string")
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise MissionValidationError(f"{field} is not a valid ISO-8601 timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise MissionValidationError(f"{field} must include a timezone offset")
    return parsed


def _require_nonempty_str(obj: dict[str, Any], key: str, where: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value:
        raise MissionValidationError(f"{where}.{key} must be a non-empty string")
    return value


def _validate_retry(retry: Any, where: str) -> dict[str, Any]:
    if not isinstance(retry, dict):
        raise MissionValidationError(f"{where}.retry must be an object")
    max_attempts = retry.get("max_attempts")
    backoff_s = retry.get("backoff_s")
    # bool is an int subclass; reject it explicitly for numeric fields.
    if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or max_attempts < 0:
        raise MissionValidationError(f"{where}.retry.max_attempts must be an integer >= 0")
    if (
        not isinstance(backoff_s, (int, float))
        or isinstance(backoff_s, bool)
        or backoff_s < 0
    ):
        raise MissionValidationError(f"{where}.retry.backoff_s must be a number >= 0")
    return {"max_attempts": max_attempts, "backoff_s": float(backoff_s)}


def _validate_step(step: Any, index: int, strict_catalog: bool) -> dict[str, Any]:
    where = f"steps[{index}]"
    if not isinstance(step, dict):
        raise MissionValidationError(f"{where} must be an object")
    step_id = _require_nonempty_str(step, "step_id", where)
    capability = _require_nonempty_str(step, "capability", where)
    risk = _require_nonempty_str(step, "risk", where)

    if risk not in STEP_RISKS:
        raise MissionValidationError(
            f"{where} ({step_id}): risk {risk!r} invalid; "
            f"Mission steps allow {', '.join(STEP_RISKS)} (no safety)"
        )

    # Hard safety boundary, in addition to the risk enum: emergency_stop and
    # any namespaced emergency_stop.* variant can never be Mission steps.
    if capability == "emergency_stop" or capability.startswith("emergency_stop."):
        raise MissionValidationError(
            f"{where} ({step_id}): emergency_stop is forbidden in Mission steps; "
            "it is reachable only via POST /api/v3/agent/emergency-stop"
        )

    params = step.get("params")
    if not isinstance(params, dict):
        raise MissionValidationError(f"{where} ({step_id}): params must be an object")

    timeout_s = step.get("timeout_s")
    if not isinstance(timeout_s, int) or isinstance(timeout_s, bool) or timeout_s < 1:
        raise MissionValidationError(
            f"{where} ({step_id}): timeout_s must be a positive integer"
        )

    retry = _validate_retry(step.get("retry"), f"{where} ({step_id})")

    on_failure = step.get("on_failure")
    if on_failure not in STEP_ON_FAILURE:
        raise MissionValidationError(
            f"{where} ({step_id}): on_failure must be one of {', '.join(STEP_ON_FAILURE)}"
        )

    artifacts = step.get("artifacts")
    if not isinstance(artifacts, list) or not all(isinstance(a, str) for a in artifacts):
        raise MissionValidationError(
            f"{where} ({step_id}): artifacts must be a list of strings"
        )

    # Catalog binding. A capability must be in either the robot catalog or
    # the published media catalog, and the step risk must match the catalog
    # class. Unknown ids are rejected fail-closed for every risk class.
    spec = CAPABILITIES.get(capability)
    media_spec = None if spec is not None else MEDIA_CAPABILITIES.get(capability)
    if spec is not None:
        if spec.risk == "safety":
            raise MissionValidationError(
                f"{where} ({step_id}): capability {capability!r} is safety-only "
                "and forbidden in Mission steps"
            )
        if spec.risk != risk:
            raise MissionValidationError(
                f"{where} ({step_id}): risk {risk!r} does not match catalog risk "
                f"{spec.risk!r} for {capability!r}"
            )
        catalog_bound = True
    elif media_spec is not None and not strict_catalog:
        if media_spec.risk != risk:
            raise MissionValidationError(
                f"{where} ({step_id}): risk {risk!r} does not match media catalog "
                f"class {media_spec.risk!r} for {capability!r} "
                f"({MEDIA_CATALOG_COORDINATE})"
            )
        try:
            normalize_media_params(capability, params)
        except CanonicalError as exc:
            raise MissionValidationError(
                f"{where} ({step_id}): invalid params for {capability!r}: {exc}",
                code="invalid_media_params",
            ) from exc
        catalog_bound = True
    else:
        if strict_catalog:
            raise MissionValidationError(
                f"{where} ({step_id}): capability {capability!r} is not in the "
                "robot catalog under strict_catalog=True"
            )
        raise MissionValidationError(
            f"{where} ({step_id}): unknown capability {capability!r} is in neither "
            "robot-capabilities/v1@1.0.0 nor "
            f"{MEDIA_CATALOG_COORDINATE}"
        )

    return {
        "step_id": step_id,
        "capability": capability,
        "risk": risk,
        "params": copy.deepcopy(params),
        "timeout_s": timeout_s,
        "retry": retry,
        "on_failure": on_failure,
        "artifacts": list(artifacts),
        "catalog_bound": catalog_bound,
    }


def validate_mission(raw: Any, *, strict_catalog: bool = False) -> dict[str, Any]:
    """Validate and normalize a Mission package.

    Returns a deep-copied normalized package safe to persist as the accepted
    canonical package. Raises :class:`MissionValidationError` on any violation.
    """
    if not isinstance(raw, dict):
        raise MissionValidationError("Mission payload must be a JSON object")

    missing = [key for key in _REQUIRED_TOP_LEVEL if key not in raw]
    if missing:
        raise MissionValidationError(f"Mission missing required fields: {', '.join(missing)}")

    if raw.get("mission_schema_version") != MISSION_SCHEMA_VERSION:
        raise MissionValidationError(
            "mission_schema_version must be const 'mission/v1', "
            f"got {raw.get('mission_schema_version')!r}"
        )

    # Hard safety scan first: regardless of any other invalid field (including
    # a deny authorization), emergency_stop/safety steps are rejected with
    # the stable emergency_stop reason (Pilot MISSION-V1-FORBIDDEN-* vector).
    raw_steps = raw.get("steps")
    if isinstance(raw_steps, list):
        for raw_step in raw_steps:
            if isinstance(raw_step, dict):
                cap = str(raw_step.get("capability", ""))
                if cap == "emergency_stop" or cap.startswith("emergency_stop."):
                    raise MissionValidationError(
                        "emergency_stop is forbidden in Mission steps; it is "
                        "reachable only via POST /api/v3/agent/emergency-stop",
                        code="emergency_stop_forbidden",
                    )
                if raw_step.get("risk") == "safety":
                    raise MissionValidationError(
                        "risk 'safety' is forbidden in Mission steps; the "
                        "emergency route is the only safety path",
                        code="safety_risk_forbidden",
                    )

    mission_id = _require_nonempty_str(raw, "mission_id", "mission")
    tenant_id = _require_nonempty_str(raw, "tenant_id", "mission")
    device_id = _require_nonempty_str(raw, "device_id", "mission")
    issued_by = raw.get("issued_by")
    if issued_by not in ("nereidpilot", "nereidfleet"):
        raise MissionValidationError("issued_by must be 'nereidpilot' or 'nereidfleet'")

    authority = raw.get("work_authority")
    if not isinstance(authority, dict):
        raise MissionValidationError("work_authority must be an object")
    if authority.get("product") != "nereidfleet":
        raise MissionValidationError("work_authority.product must be const 'nereidfleet'")
    _require_nonempty_str(authority, "job_id", "work_authority")
    _require_nonempty_str(authority, "assignment_id", "work_authority")

    issued_at = parse_timestamp(raw.get("issued_at"), "issued_at")
    deadline = parse_timestamp(raw.get("deadline"), "deadline")
    if deadline <= issued_at:
        raise MissionValidationError("deadline must be later than issued_at")

    correlation = raw.get("correlation")
    if not isinstance(correlation, dict):
        raise MissionValidationError("correlation must be an object (may be empty)")

    authorization = raw.get("authorization")
    if not isinstance(authorization, dict):
        raise MissionValidationError("authorization must be an object")
    if authorization.get("mode") != "mission_envelope":
        raise MissionValidationError("authorization.mode must be const 'mission_envelope'")
    if authorization.get("result") != "allow":
        raise MissionValidationError(
            "Mission intake requires authorization.result == 'allow'; "
            f"got {authorization.get('result')!r}"
        )
    _require_nonempty_str(authorization, "decision_id", "authorization")
    decision_version = authorization.get("decision_version")
    if (
        not isinstance(decision_version, int)
        or isinstance(decision_version, bool)
        or decision_version < 0
    ):
        raise MissionValidationError(
            "authorization.decision_version must be an integer >= 0"
        )
    _require_nonempty_str(authorization, "grant_id", "authorization")
    # trace_ref is schema-required as a key; the schema permits "" for an
    # explicitly allowed empty trace reference.
    if "trace_ref" not in authorization or not isinstance(authorization["trace_ref"], str):
        raise MissionValidationError(
            "authorization.trace_ref must be a string (empty string allowed "
            "only as an explicit empty trace)"
        )

    budget_raw = raw.get("budget")
    if not isinstance(budget_raw, dict):
        raise MissionValidationError("budget must be an object")
    max_duration_s = budget_raw.get("max_duration_s")
    if (
        not isinstance(max_duration_s, int)
        or isinstance(max_duration_s, bool)
        or max_duration_s < 1
    ):
        raise MissionValidationError("budget.max_duration_s must be a positive integer")
    max_calls = budget_raw.get("max_capability_calls", DEFAULT_MAX_CAPABILITY_CALLS)
    if not isinstance(max_calls, int) or isinstance(max_calls, bool) or max_calls < 1:
        raise MissionValidationError("budget.max_capability_calls must be an integer >= 1")
    budget = {
        "max_capability_calls": max_calls,
        "max_duration_s": max_duration_s,
    }

    policy = raw.get("policy")
    if not isinstance(policy, dict):
        raise MissionValidationError("policy must be an object")
    if not isinstance(policy.get("offline_execution"), bool):
        raise MissionValidationError("policy.offline_execution must be a boolean")
    if policy.get("on_step_failure") not in MISSION_ON_FAILURE:
        raise MissionValidationError(
            f"policy.on_step_failure must be one of {', '.join(MISSION_ON_FAILURE)}"
        )
    if not isinstance(policy.get("allow_skip"), bool):
        raise MissionValidationError("policy.allow_skip must be a boolean")
    policy_retry = _validate_retry(policy.get("retry"), "policy")
    policy_norm = {
        "offline_execution": policy["offline_execution"],
        "on_step_failure": policy["on_step_failure"],
        "retry": policy_retry,
        "allow_skip": policy["allow_skip"],
    }

    steps_raw = raw.get("steps")
    if not isinstance(steps_raw, list) or not steps_raw:
        raise MissionValidationError("steps must be a non-empty ordered array")
    steps = [_validate_step(step, i, strict_catalog) for i, step in enumerate(steps_raw)]
    step_ids = [s["step_id"] for s in steps]
    if len(set(step_ids)) != len(step_ids):
        raise MissionValidationError("step_id values must be unique within a Mission")

    # Persist the normalized accepted package (deep copy; never mutate input).
    normalized = copy.deepcopy(raw)
    normalized["budget"] = budget
    normalized["policy"] = policy_norm
    normalized["steps"] = [
        {k: v for k, v in step.items() if k != "catalog_bound"} for step in steps
    ]
    # Keep parsed/normalized step metadata available without re-validating.
    normalized["_normalized_steps"] = steps
    return normalized


def canonical_mission_bytes(mission: dict[str, Any]) -> bytes:
    """Deterministic canonical JSON bytes of the accepted package.

    The transient ``_normalized_steps`` convenience key is stripped first so
    only contract fields are hashed/persisted.
    """
    package = {k: v for k, v in mission.items() if not k.startswith("_")}
    return canonical_json(package).encode("utf-8")


def mission_hash(mission: dict[str, Any]) -> str:
    """sha256 hex digest of :func:`canonical_mission_bytes`."""
    return hashlib.sha256(canonical_mission_bytes(mission)).hexdigest()
