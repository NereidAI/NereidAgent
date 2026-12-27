# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Read-only parity against the NereidPilot normative contracts/vectors.

The normative source lives in the sibling checkout at
``NereidPilot/contracts/capabilities/`` (owned by NereidPilot under root
treaty section 6). This repository must NOT copy or fork the normative
contracts: when the sibling checkout is absent (standalone Agent CI), the
whole module skips with an explicit reason. The exact-hash local known
answer that standalone CI still runs lives in
``tests/test_capabilities.py::test_pilot_ch01_known_empty_params_hash``.

Consumed vector files (contract versions):

- ``vectors/canonical-hash.json``  canonical-hash/v1
- ``vectors/state-mapping.json``   state-mapping/v1
- ``vectors/capability-catalog.json`` capability-catalog-v1
- ``robot-capabilities-v1.json``   robot-capabilities/v1@1.0.0
- ``audit-event-v2.schema.json``   audit-event-v2
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from nereid_agent.capabilities.canonical import (
    CanonicalError,
    canonical_hash,
    canonical_json,
    normalize_params,
    wrap_angle,
)
from nereid_agent.capabilities.catalog import (
    CAPABILITIES,
    CATALOG_COORDINATE,
    CATALOG_ID,
    CATALOG_VERSION,
    NAV_STATES,
)
from nereid_agent.confirm import Manager
from nereid_agent.plan import PlanError, validate_plan

_CONTRACTS = (
    Path(__file__).resolve().parents[2]
    / "NereidPilot"
    / "contracts"
    / "capabilities"
)

pytestmark = pytest.mark.skipif(
    not _CONTRACTS.is_dir(),
    reason="NereidPilot contracts/capabilities sibling checkout absent; "
    "cross-repository contract parity skipped (standalone Agent CI)",
)

#: Pilot vector error labels map to the Agent's stable CanonicalError codes.
_ERROR_CODE_FAMILIES = {
    "unknown_parameter": {"unknown_parameter"},
    "invalid_parameter": {
        "missing_parameter",
        "invalid_type",
        "out_of_range",
        "invalid_enum",
        "invalid_parameter",
    },
    "not_callable": {"not_callable", "emergency_route_only"},
}

_CATALOG_VERSION_RE = re.compile(r"^[a-z0-9-]+/v[0-9]+@[0-9]+\.[0-9]+\.[0-9]+$")
_MISSION_VERSION_RE = re.compile(r"^mission/v[0-9]+$")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def _load(relative: str) -> dict:
    return json.loads((_CONTRACTS / relative).read_text(encoding="utf-8"))


# -- canonical-hash/v1 -----------------------------------------------------

def test_pilot_canonical_hash_vectors():
    data = _load("vectors/canonical-hash.json")
    cases = data["cases"]
    assert cases, "vector file contains no cases"
    for case in cases:
        cid = case["case_id"]
        if "expected_error" in case:
            family = _ERROR_CODE_FAMILIES[case["expected_error"]]
            for call in case["calls"]:
                with pytest.raises(CanonicalError) as exc_info:
                    normalize_params(call["capability"], call["params"])
                assert exc_info.value.code in family, (
                    f"{cid}: {exc_info.value.code!r} not in {family}"
                )
            continue

        assert "expected_sha256" in case, cid
        for call in case["calls"]:
            normalized = normalize_params(call["capability"], call["params"])
            intent = {
                "capability": call["capability"],
                "device_id": call["device_id"],
                "params": normalized,
            }
            assert canonical_json(intent) == case["canonical"], cid
            actual = canonical_hash(
                call["capability"], call["device_id"], normalized
            )
            assert actual == case["expected_sha256"], cid
            assert _HASH_RE.match(actual)


def test_pilot_angle_wrapping_vectors():
    data = _load("vectors/canonical-hash.json")
    case = next(c for c in data["cases"] if c["case_id"] == "CH-05-angle-wrapping")
    for vector in case["angle_vectors"]:
        assert wrap_angle(vector["input"]) == vector["expected"], vector


# -- state-mapping/v1 ------------------------------------------------------

def test_pilot_state_mapping_vectors():
    data = _load("vectors/state-mapping.json")
    assert list(NAV_STATES) == data["canonical_states"]
    mapped = {entry["canonical"]: entry for entry in data["mappings"]}
    for state in NAV_STATES:
        assert state in mapped
    # canceled collapses the canceling intermediate robot status too.
    assert "canceling" in mapped["canceled"]["robot_goal_statuses"]
    assert mapped["failed"]["fleet_job_states"] == ["FAILED", "TIMEOUT"]


# -- robot-capabilities/v1@1.0.0 ------------------------------------------

def test_pilot_robot_catalog_coordinate_and_ids():
    catalog = _load("robot-capabilities-v1.json")
    assert catalog["coordinate"] == CATALOG_ID
    assert catalog["version"] == CATALOG_VERSION
    pilot_ids = {item["id"] for item in catalog["capabilities"]}
    assert set(CAPABILITIES) == pilot_ids
    for item in catalog["capabilities"]:
        # The Agent risk vocabulary is the audit-event-v2 class enum, which
        # matches the Pilot catalog "class" values for v1.
        assert CAPABILITIES[item["id"]].risk == item["class"], item["id"]


# -- capability-catalog-v1 Plan and render vectors -------------------------

def test_pilot_plan_examples_match_agent_validation():
    data = _load("vectors/capability-catalog.json")
    coordinates = {(c["coordinate"], c["version"]) for c in data["catalog_coordinates"]}
    assert (CATALOG_ID, CATALOG_VERSION) in coordinates

    for example in data["plan_examples"]:
        instance = example["instance"]
        if example["valid"]:
            assert validate_plan(instance)["plan_id"] == instance["plan_id"], (
                example["case_id"]
            )
        else:
            with pytest.raises(PlanError):
                validate_plan(instance)


def test_pilot_adapter_render_vector_hashes():
    data = _load("vectors/capability-catalog.json")
    for vector in data["adapter_render_vectors"]:
        actual = canonical_hash(
            vector["capability"],
            vector["device_id"],
            vector["canonical_params"],
        )
        assert actual == vector["expected_sha256"], vector["case_id"]
        assert canonical_json(
            {
                "capability": vector["capability"],
                "device_id": vector["device_id"],
                "params": vector["canonical_params"],
            }
        ) == vector["canonical"]


# -- five meta-tools parity with meta-tools.json --------------------------

def test_meta_tools_match_pilot_catalogue():
    from nereid_agent.plan import READ_ONLY_TOOLS
    from nereid_agent.tools import meta_tools

    pilot_doc = json.loads((_CONTRACTS.parent / "meta-tools.json").read_text("utf-8"))
    # The published document is either a bare tool list or an object
    # wrapping it under "tools".
    pilot_tools = pilot_doc["tools"] if isinstance(pilot_doc, dict) else pilot_doc
    pilot_names = [tool["name"] for tool in pilot_tools]
    agent_wrappers = meta_tools()
    agent_names = [tool["function"]["name"] for tool in agent_wrappers]

    # Exactly the accepted Option B five, in catalogue order.
    assert agent_names == pilot_names == [
        "describe_fleet",
        "list_devices",
        "get_device_functions",
        "query_device",
        "invoke_device",
    ]
    pilot_read_only = {tool["name"] for tool in pilot_tools if tool["read_only"]}
    assert pilot_read_only == READ_ONLY_TOOLS
    assert "invoke_device" not in pilot_read_only

    by_name = {tool["function"]["name"]: tool["function"] for tool in agent_wrappers}
    assert by_name["query_device"]["parameters"]["required"] == ["device_id", "capability"]
    assert by_name["invoke_device"]["parameters"]["required"] == ["device_id", "function"]


# -- audit-event-v2 parity shape ------------------------------------------

def test_audit_event_matches_pilot_required_fields(tmp_path):
    schema = _load("audit-event-v2.schema.json")
    manager = Manager(str(tmp_path / "audit.jsonl"))
    manager.audit_event(
        tenant_id="tenant-neutral",
        session_id="sess-1",
        run_id="run-1",
        work_request_id="wr-1",
        work_set_id="ws-1",
        job_id="job-1",
        mission_id="",
        plan_id="plan-1",
        step_id="s1",
        device_id="dev-neutral-01",
        tool="invoke_device",
        capability="locomotion.velocity",
        canonical_hash="a" * 64,
        risk="write",
        catalog_version=CATALOG_COORDINATE,
        mission_version="",
        decision_id="sage-decision-1",
        decision_version=3,
        token_present=True,
        grant_id="",
        result="ok",
        error_code=None,
        wire_reference={
            "adapter": "brand_a_dog.yaml",
            "function": "cmd_vel",
            "method": "PUT",
            "rendered_sha256": "b" * 64,
            "redacted": True,
        },
        artifact_refs=[],
    )
    event = json.loads(manager.audit_log()[-1])

    for required in schema["required"]:
        assert required in event, required
    assert event["audit_version"] == schema["properties"]["audit_version"]["const"] == 2
    assert _HASH_RE.match(event["canonical_hash"])
    assert _CATALOG_VERSION_RE.match(event["catalog_version"])
    assert event["mission_version"] == "" or _MISSION_VERSION_RE.match(
        event["mission_version"]
    )
    wire = event["wire_reference"]
    for key in schema["properties"]["wire_reference"]["required"]:
        assert key in wire, key
    assert wire["redacted"] is True
    assert _HASH_RE.match(wire["rendered_sha256"])
    assert event["artifact_refs"] == []
    # The schema's negative secret-property assertion.
    for forbidden in (
        "token",
        "access_token",
        "authorization",
        "password",
        "secret",
        "api_key",
        "cookie",
        "set_cookie",
    ):
        assert forbidden not in event
