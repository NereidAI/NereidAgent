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

Recognition is not execution: the corresponding media/artifact executors,
filesystem spool and chunk/upload pipeline land in the later artifact slice,
so the runner still returns ``capability_executor_deferred`` for these IDs.
The cross-repository parity test in ``tests/test_mission_validation.py``
compares this mirror against the Pilot JSON when the sibling checkout exists.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .catalog import ParamSpec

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
