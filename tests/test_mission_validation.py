# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Mission v1 validation/normalization and canonical hash persistence rules."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from mission_support import make_mission, make_step

from nereid_agent.missions.errors import MissionValidationError
from nereid_agent.missions.validator import (
    DEFAULT_MAX_CAPABILITY_CALLS,
    canonical_mission_bytes,
    mission_hash,
    validate_mission,
)

_PILOT_VECTORS = (
    Path(__file__).resolve().parents[2]
    / "NereidPilot"
    / "contracts"
    / "capabilities"
    / "vectors"
    / "mission-examples.json"
)


def test_valid_factory_mission_normalizes():
    mission = validate_mission(make_mission())
    assert mission["mission_schema_version"] == "mission/v1"
    assert mission["budget"]["max_capability_calls"] == 50
    assert mission["_normalized_steps"][0]["catalog_bound"] is True


def test_missing_required_top_level_field_rejected():
    raw = make_mission()
    del raw["authorization"]
    with pytest.raises(MissionValidationError, match="authorization"):
        validate_mission(raw)


def test_wrong_schema_version_rejected():
    with pytest.raises(MissionValidationError, match="mission/v1"):
        validate_mission(make_mission(mission_schema_version="mission/v0"))


def test_budget_calls_default_50_when_omitted():
    raw = make_mission(budget={"max_duration_s": 600})
    mission = validate_mission(raw)
    assert mission["budget"]["max_capability_calls"] == DEFAULT_MAX_CAPABILITY_CALLS == 50
    # The input object is not mutated.
    assert "max_capability_calls" not in raw["budget"]


def test_budget_duration_required_and_positive():
    with pytest.raises(MissionValidationError, match="max_duration_s"):
        validate_mission(make_mission(budget={"max_capability_calls": 10}))
    with pytest.raises(MissionValidationError):
        validate_mission(make_mission(budget={"max_capability_calls": 10, "max_duration_s": 0}))


def test_authorization_must_allow_with_grant_and_decision():
    raw = make_mission()
    raw["authorization"]["result"] = "deny"
    with pytest.raises(MissionValidationError, match="allow"):
        validate_mission(raw)

    raw = make_mission()
    raw["authorization"]["grant_id"] = ""
    with pytest.raises(MissionValidationError, match="grant_id"):
        validate_mission(raw)

    raw = make_mission()
    raw["authorization"]["decision_id"] = ""
    with pytest.raises(MissionValidationError, match="decision_id"):
        validate_mission(raw)

    # Empty trace_ref is allowed only as an explicit empty string key.
    raw = make_mission()
    raw["authorization"]["trace_ref"] = ""
    assert validate_mission(raw)["authorization"]["trace_ref"] == ""
    raw = make_mission()
    del raw["authorization"]["trace_ref"]
    with pytest.raises(MissionValidationError, match="trace_ref"):
        validate_mission(raw)


def test_emergency_stop_step_rejected_even_when_auth_denies():
    raw = make_mission(
        authorization={
            "mode": "mission_envelope",
            "decision_id": "d",
            "decision_version": 1,
            "result": "deny",
            "trace_ref": "t",
            "grant_id": "g",
        },
        steps=[
            make_step(
                "sx",
                "emergency_stop",
                risk="safety",
                on_failure="abort",
                retry={"max_attempts": 0, "backoff_s": 0},
            )
        ],
    )
    with pytest.raises(MissionValidationError) as ei:
        validate_mission(raw)
    assert ei.value.code == "emergency_stop_forbidden"
    assert "emergency_stop" in str(ei.value)


def test_safety_risk_with_other_capability_rejected():
    raw = make_mission(steps=[make_step("sx", "status.battery", risk="safety")])
    with pytest.raises(MissionValidationError) as ei:
        validate_mission(raw)
    assert ei.value.code == "safety_risk_forbidden"


def test_unknown_write_capability_rejected():
    raw = make_mission(steps=[make_step("s", "locomotion.teleport", risk="write")])
    with pytest.raises(MissionValidationError, match="unknown capability"):
        validate_mission(raw)


def test_local_media_catalog_matches_published_coordinates_and_classes():
    from nereid_agent.capabilities.media_catalog import (
        MEDIA_CAPABILITIES,
        MEDIA_CATALOG_COORDINATE,
        MEDIA_CATALOG_ID,
        MEDIA_CATALOG_VERSION,
    )

    assert MEDIA_CATALOG_ID == "media-capabilities/v1"
    assert MEDIA_CATALOG_VERSION == "1.0.0"
    assert MEDIA_CATALOG_COORDINATE == "media-capabilities/v1@1.0.0"
    assert {capability_id: spec.risk for capability_id, spec in MEDIA_CAPABILITIES.items()} == {
        "media.capture_still": "media",
        "media.record_clip": "media",
        "artifact.collect_logs": "maintenance",
    }


def test_published_media_capabilities_validate_and_bind():
    for capability, risk, params in (
        ("media.capture_still", "media", {"format": "png"}),
        ("media.record_clip", "media", {"duration_s": 5}),
        ("artifact.collect_logs", "maintenance", {"types": ["agent"]}),
    ):
        mission = make_mission(
            steps=[make_step("s", capability, risk=risk, params=params)]
        )
        normalized = validate_mission(mission)
        step = normalized["_normalized_steps"][0]
        assert step["capability"] == capability
        assert step["catalog_bound"] is True


def test_media_params_validation_rejects_missing_unknown_and_out_of_range():
    for capability, params in (
        ("media.record_clip", {}),
        ("media.capture_still", {"format": "gif"}),
        ("media.capture_still", {"unknown": 1}),
        ("media.record_clip", {"duration_s": 301}),
        ("artifact.collect_logs", {"types": "agent"}),
    ):
        risk = "maintenance" if capability == "artifact.collect_logs" else "media"
        mission = make_mission(
            steps=[make_step("s", capability, risk=risk, params=params)]
        )
        with pytest.raises(MissionValidationError) as ei:
            validate_mission(mission)
        assert ei.value.code == "invalid_media_params"

    # strict_catalog=True is robot-catalog-only and rejects the media mirror.
    media = make_mission(
        steps=[make_step("s3", "media.capture_still", risk="media")]
    )
    with pytest.raises(MissionValidationError, match="strict_catalog"):
        validate_mission(media, strict_catalog=True)


def test_unknown_media_or_maintenance_id_rejected_fail_closed():
    fake_media = make_mission(
        steps=[make_step("s", "media.fake_brand_upload", risk="media")]
    )
    with pytest.raises(MissionValidationError, match="unknown capability"):
        validate_mission(fake_media)

    fake_maint = make_mission(
        steps=[make_step("s", "artifact.reboot_to_service", risk="maintenance")]
    )
    with pytest.raises(MissionValidationError, match="unknown capability"):
        validate_mission(fake_maint)


def test_media_risk_mismatch_rejected():
    # media.capture_still is published as class "media", not "maintenance".
    raw = make_mission(
        steps=[make_step("s", "media.capture_still", risk="maintenance")]
    )
    with pytest.raises(MissionValidationError, match="does not match media catalog class"):
        validate_mission(raw)


_PILOT_MEDIA_CATALOG = (
    Path(__file__).resolve().parents[2]
    / "NereidPilot"
    / "contracts"
    / "capabilities"
    / "media-capabilities-v1.json"
)


@pytest.mark.skipif(
    not _PILOT_MEDIA_CATALOG.exists(),
    reason="Pilot media-capabilities-v1.json sibling checkout absent; "
    "cross-repository media parity skipped (local mirror tests still run)",
)
def test_pilot_media_catalog_parity():
    from nereid_agent.capabilities.media_catalog import MEDIA_CAPABILITIES

    catalog = json.loads(_PILOT_MEDIA_CATALOG.read_text(encoding="utf-8"))
    assert catalog["coordinate"] == "media-capabilities/v1"
    assert catalog["version"] == "1.0.0"
    pilot = {item["id"]: item["class"] for item in catalog["capabilities"]}
    assert pilot == {
        capability_id: spec.risk for capability_id, spec in MEDIA_CAPABILITIES.items()
    }


def test_step_risk_must_match_catalog():
    raw = make_mission(steps=[make_step("s", "locomotion.velocity", risk="read")])
    with pytest.raises(MissionValidationError, match="does not match catalog risk"):
        validate_mission(raw)


def test_duplicate_step_ids_rejected():
    raw = make_mission(
        steps=[
            make_step("same", "status.battery"),
            make_step("same", "navigation.status"),
        ]
    )
    with pytest.raises(MissionValidationError, match="unique"):
        validate_mission(raw)


def test_invalid_retry_bounds_and_on_failure():
    raw = make_mission(
        steps=[make_step("s", "status.battery", retry={"max_attempts": -1, "backoff_s": 0})]
    )
    with pytest.raises(MissionValidationError, match="max_attempts"):
        validate_mission(raw)

    raw = make_mission(steps=[make_step("s", "status.battery", on_failure="explode")])
    with pytest.raises(MissionValidationError, match="on_failure"):
        validate_mission(raw)


def test_canonical_bytes_are_deterministic_and_hash_stable():
    raw = make_mission()
    mission = validate_mission(raw)
    first = canonical_mission_bytes(mission)
    second = canonical_mission_bytes(validate_mission(raw))
    assert first == second
    assert mission_hash(mission) == mission_hash(validate_mission(raw))
    assert len(mission_hash(mission)) == 64
    # Transient normalized-step metadata never enters the canonical package.
    assert b"_normalized_steps" not in first


@pytest.mark.skipif(not _PILOT_VECTORS.exists(), reason="Pilot mission-examples vector absent")
def test_pilot_mission_examples_consumed_read_only():
    data = json.loads(_PILOT_VECTORS.read_text(encoding="utf-8"))
    valid = next(m for m in data["mission_examples"] if m["case_id"] == "MISSION-V1-MIXED-01")
    normalized = validate_mission(valid["instance"])
    assert [s["capability"] for s in normalized["steps"]] == [
        "status.battery",
        "navigation.goal",
        "media.capture_still",
        "locomotion.stop",
        "navigation.cancel",
    ]

    forbidden = next(
        m for m in data["mission_examples"] if m["case_id"].endswith("EMERGENCY-STOP-01")
    )
    with pytest.raises(MissionValidationError) as ei:
        validate_mission(forbidden["instance"])
    assert forbidden["expected_error_contains"] in str(ei.value)
