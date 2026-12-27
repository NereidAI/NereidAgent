# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Standard mobile-robot capability catalogue (Agent-local experimental copy).

The normative owner of the catalogue id, version and schemas is
NereidPilot (planned ``contracts/capabilities/robot-capabilities-v1.json``).
This module is the Agent's built-in interpretation of the reviewed
proposal (``docs/capability-contract-proposal.md`` + the Option B
decision adding the permanent ``query_device`` meta-tool).

Canonical units: SI — metres, radians, m/s, rad/s, percent. Coordinate
frames: ``map`` (default) or ``odom``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

#: Plan-envelope reference string (Plan field ``capability_catalog``).
CATALOG_ID = "robot-capabilities/v1"

#: Exact catalogue file SemVer owned by NereidPilot
#: (``contracts/capabilities/robot-capabilities-v1.json``).
CATALOG_VERSION = "1.0.0"

#: Combined coordinate required by the audit-event-v2 schema pattern,
#: e.g. ``robot-capabilities/v1@1.0.0``.
CATALOG_COORDINATE = f"{CATALOG_ID}@{CATALOG_VERSION}"

MISSING = object()


@dataclass(frozen=True)
class ParamSpec:
    name: str
    type: str  # number | integer | string | boolean
    required: bool = False
    default: Any = MISSING
    min: float | None = None
    max: float | None = None
    enum: tuple[Any, ...] | None = None
    unit: str = ""


@dataclass(frozen=True)
class CapabilitySpec:
    id: str
    #: Audit/step risk class from audit-event-v2 / mission-v1 enums:
    #: read | write | stop | media | maintenance | safety.
    risk: str
    params: tuple[ParamSpec, ...] = field(default_factory=tuple)
    #: Canonical response field names (value = expected JSON type).
    response: dict[str, str] = field(default_factory=dict)
    #: Confirmation token policy: always | never.
    token: str = "never"
    #: Sage policy: always | never | best_effort.
    sage: str = "never"


def _p(**kw: Any) -> ParamSpec:
    return ParamSpec(**kw)


CAPABILITIES: dict[str, CapabilitySpec] = {
    # -- write / stop ----------------------------------------------------
    "locomotion.velocity": CapabilitySpec(
        id="locomotion.velocity",
        risk="write",
        token="always",
        sage="always",
        params=(
            _p(name="vx_mps", type="number", required=True, min=-2.0, max=2.0, unit="m/s"),
            _p(name="vy_mps", type="number", default=0.0, min=-2.0, max=2.0, unit="m/s"),
            _p(
                name="wz_radps",
                type="number",
                required=True,
                min=-math.pi,
                max=math.pi,
                unit="rad/s",
            ),
        ),
    ),
    "locomotion.stop": CapabilitySpec(
        id="locomotion.stop",
        # Distinct audit-event-v2 risk class "stop" (contract section 4.1).
        risk="stop",
        token="never",  # protective action: no interactive token
        sage="best_effort",  # permit when Sage unavailable; explicit deny blocks
    ),
    "posture.set": CapabilitySpec(
        id="posture.set",
        risk="write",
        token="always",
        sage="always",
        params=(
            _p(
                name="posture",
                type="string",
                required=True,
                enum=("stand", "lie", "sit"),
            ),
        ),
    ),
    "navigation.goal": CapabilitySpec(
        id="navigation.goal",
        risk="write",
        token="always",
        sage="always",
        params=(
            _p(name="x_m", type="number", required=True, unit="m"),
            _p(name="y_m", type="number", required=True, unit="m"),
            _p(name="theta_rad", type="number", default=0.0, unit="rad"),
            _p(name="frame", type="string", default="map", enum=("map", "odom")),
            # Optional caller-chosen goal id; absent lets the stack assign one.
            _p(name="goal_id", type="string", required=False),
        ),
        response={"goal_id": "string"},
    ),
    "navigation.cancel": CapabilitySpec(
        id="navigation.cancel",
        risk="write",
        token="always",
        sage="always",
        params=(_p(name="goal_id", type="string", required=False),),
    ),
    # -- read (served by query_device) -----------------------------------
    "status.battery": CapabilitySpec(
        id="status.battery",
        risk="read",
        response={"level_pct": "number", "charging": "boolean"},
    ),
    "status.pose": CapabilitySpec(
        id="status.pose",
        risk="read",
        response={
            "x_m": "number",
            "y_m": "number",
            "theta_rad": "number",
            "frame": "string",
        },
    ),
    "navigation.status": CapabilitySpec(
        id="navigation.status",
        risk="read",
        response={
            "goal_id": "string",
            "state": "string",
            "progress_pct": "number",
        },
    ),
    # -- safety (deterministic route only) -------------------------------
    "emergency_stop": CapabilitySpec(
        id="emergency_stop",
        risk="safety",
        token="never",
        sage="never",
    ),
}

READ_CAPABILITIES = {cid for cid, c in CAPABILITIES.items() if c.risk == "read"}
WRITE_CAPABILITIES = {cid for cid, c in CAPABILITIES.items() if c.risk == "write"}
SAFETY_CAPABILITIES = {cid for cid, c in CAPABILITIES.items() if c.risk == "safety"}
STOP_CAPABILITIES = {"locomotion.stop"}

#: Canonical navigation status state enum (see proposal state mapping).
NAV_STATES = ("idle", "accepted", "executing", "succeeded", "failed", "canceled")
