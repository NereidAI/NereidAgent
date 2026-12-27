# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Generic media/artifact/maintenance capability catalogue (Agent mirror).

Agent-local mirror of the Pilot-owned normative contract
``contracts/capabilities/media-capabilities-v1.json`` with coordinate
``media-capabilities/v1@1.0.0``. It recognizes the three published
device-neutral capabilities at Mission validation time:

* ``media.capture_still``  (class ``media``)
* ``media.record_clip``    (class ``media``)
* ``artifact.collect_logs`` (class ``maintenance``)

Execution is owned by :mod:`nereid_agent.media` through an explicitly
registered media producer adapter and :class:`nereid_agent.outbox.ArtifactStore`;
a device/capability without a registered producer fails closed.
The cross-repository parity test in ``tests/test_mission_validation.py``
compares this mirror against the Pilot JSON when the sibling checkout exists.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .catalog import MISSING, ParamSpec
from .canonical import CanonicalError

#: Catalog coordinate identifiers kept identical to the Pilot contract.
MEDIA_CATALOG_ID = "media-capabilities/v1"
MEDIA_CATALOG_VERSION = "1.0.0"
MEDIA_CATALOG_COORDINATE = f"{MEDIA_CATALOG_ID}@{MEDIA_CATALOG_VERSION}"


@dataclass(frozen=True)
class MediaCapabilitySpec:
    id: str
    #: Contract class / Mission step risk: media | maintenance.
    risk: str
    params: tuple[ParamSpec, ...] = field(default_factory=tuple)
    #: Basic response field metadata (value = expected JSON type).
    response: dict[str, str] = field(default_factory=dict)


def _p(**kw: object) -> ParamSpec:
    return ParamSpec(**kw)  # type: ignore[arg-type]


MEDIA_CAPABILITIES: dict[str, MediaCapabilitySpec] = {
    "media.capture_still": MediaCapabilitySpec(
        id="media.capture_still",
        risk="media",
        params=(
            _p(name="sensor_id", type="string", required=False),
            # Device-specific resolution token, e.g. "1920x1080".
            _p(name="resolution", type="string", required=False),
            _p(
                name="format",
                type="string",
                required=False,
                enum=("jpeg", "png"),
            ),
            _p(name="artifact_alias", type="string", required=False),
        ),
        response={
            "artifact_id": "string",
            "sha256": "string",
            "content_type": "string",
        },
    ),
    "media.record_clip": MediaCapabilitySpec(
        id="media.record_clip",
        risk="media",
        params=(
            _p(
                name="duration_s",
                type="number",
                required=True,
                min=1,
                max=300,
                unit="s",
            ),
            _p(name="sensor_id", type="string", required=False),
            _p(name="include_audio", type="boolean", required=False, default=False),
            _p(name="artifact_alias", type="string", required=False),
        ),
        response={"artifact_id": "string"},
    ),
    "artifact.collect_logs": MediaCapabilitySpec(
        id="artifact.collect_logs",
        risk="maintenance",
        params=(
            _p(name="since", type="string", required=False),
            _p(name="types", type="array", required=False),
        ),
        response={"artifacts": "array"},
    ),
}

#: Risk/class lookup used by the Mission validator.
MEDIA_RISK_BY_ID: dict[str, str] = {
    capability_id: spec.risk for capability_id, spec in MEDIA_CAPABILITIES.items()
}


def _check_media_type(spec: ParamSpec, value: Any) -> Any:
    if spec.type == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise CanonicalError(
                "invalid_type", f"param {spec.name!r} must be a number"
            )
        value = float(value)
        if not math.isfinite(value):
            raise CanonicalError("non_finite", f"param {spec.name!r} must be finite")
    elif spec.type == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise CanonicalError(
                "invalid_type", f"param {spec.name!r} must be an integer"
            )
    elif spec.type == "string":
        if not isinstance(value, str):
            raise CanonicalError(
                "invalid_type", f"param {spec.name!r} must be a string"
            )
    elif spec.type == "boolean":
        if not isinstance(value, bool):
            raise CanonicalError(
                "invalid_type", f"param {spec.name!r} must be a boolean"
            )
    elif spec.type == "array":
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise CanonicalError(
                "invalid_type", f"param {spec.name!r} must be an array of strings"
            )
        value = list(value)
    else:
        raise CanonicalError(
            "unsupported_type", f"param {spec.name!r} has unsupported type {spec.type!r}"
        )
    if spec.name == "since" and isinstance(value, str) and value:
        text = value[:-1] + "+00:00" if value.endswith("Z") else value
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise CanonicalError(
                "invalid_format", "param 'since' must be an ISO-8601 date-time"
            ) from exc
        if parsed.tzinfo is None:
            raise CanonicalError(
                "invalid_format", "param 'since' must include a timezone offset"
            )
    return value


def normalize_media_params(capability: str, params: dict[str, Any] | None) -> dict[str, Any]:
    """Validate media/maintenance params against the Agent catalog mirror.

    Applies catalog defaults, rejects unknown parameters and non-finite or
    out-of-range values, and mirrors the robot capability normalization
    boundary. Empty optional strings are preserved because ``artifact_alias``
    and ``sensor_id`` have caller-defined semantics.
    """
    spec = MEDIA_CAPABILITIES.get(capability)
    if spec is None:
        raise CanonicalError("unknown_capability", f"unknown media capability {capability!r}")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise CanonicalError("invalid_params", "args must be an object")
    by_name = {p.name: p for p in spec.params}
    for key in params:
        if key not in by_name:
            raise CanonicalError(
                "unknown_parameter",
                f"unknown parameter {key!r} for {capability!r}",
            )
    normalized: dict[str, Any] = {}
    for pspec in spec.params:
        if pspec.name in params:
            value = _check_media_type(pspec, params[pspec.name])
        elif pspec.default is not MISSING:
            value = pspec.default
        elif pspec.required:
            raise CanonicalError(
                "missing_parameter",
                f"missing required parameter {pspec.name!r} for {capability!r}",
            )
        else:
            continue
        if pspec.enum is not None and value not in pspec.enum:
            raise CanonicalError(
                "invalid_enum",
                f"param {pspec.name!r}={value!r} not in {list(pspec.enum)}",
            )
        if pspec.min is not None and value < pspec.min:
            raise CanonicalError(
                "out_of_range",
                f"param {pspec.name!r}={value!r} < min {pspec.min}",
            )
        if pspec.max is not None and value > pspec.max:
            raise CanonicalError(
                "out_of_range",
                f"param {pspec.name!r}={value!r} > max {pspec.max}",
            )
        normalized[pspec.name] = value
    return normalized
