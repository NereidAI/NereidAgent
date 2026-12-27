# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Tests for the declarative capability/adapter layer (fake brands)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from nereid_agent.capabilities import (
    CanonicalError,
    PolicyError,
    canonical_hash,
    load_registry,
    normalize_params,
)
from nereid_agent.capabilities.catalog import CATALOG_COORDINATE, CATALOG_VERSION
from nereid_agent.confirm import Manager
from nereid_agent.sage import SageUnavailable, Verdict
from nereid_agent.tools import DcProvider

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "capabilities"

_FUNCTION_RE = re.compile(r"^device\((?P<device>[^)]*)\)\.function\((?P<fn>[^)]*)\)$")


class FakeSage:
    def __init__(self, result="allow"):
        self.result = result
        self.calls: list[dict] = []

    def evaluate(self, payload, decision_id=None):  # noqa: ANN001
        self.calls.append(payload)
        if isinstance(self.result, Exception):
            raise self.result
        return Verdict(result=self.result, decision_id="d-edge", version=7)


class FakeBrandBackend:
    def __init__(self):
        self.devices = [
            {
                "device_id": "dog-1",
                "name": "dog-1",
                "profileName": "FakeQuadruped-A",
                "labels": ["brand-a", "quadruped"],
            },
            {
                "device_id": "car-1",
                "name": "car-1",
                "profileName": "FakeWheeled-B",
                "labels": ["brand-b", "wheeled"],
            },
            {
                "device_id": "legacy-1",
                "name": "legacy-1",
                "profileName": "Virtual-Profile",
                "labels": [],
            },
        ]
        self.calls: list[dict] = []

    def discover(self, selector, **kwargs):
        if ".function(" in selector:
            return {"results": [], "count": 0}
        return {"results": list(self.devices), "count": len(self.devices)}

    def invoke(self, selector, params=None, **kwargs):
        m = _FUNCTION_RE.match(selector)
        fn = m.group("fn") if m else selector
        self.calls.append(
            {"selector": selector, "function": fn, "params": params, "method": kwargs.get("method")}
        )
        responses = {
            "get_battery": {"battery": {"level": 81.5, "charging": True}},
            "get_pose": {"pose": {"x": 1.0, "y": 2.0, "theta": 3.0, "frame": "map"}},
            "get_nav_state": {"goalId": "g-9", "state": "executing", "progress": 42},
            "battery": {"soc": 64, "charge": False},
            "odom": {"x": 4.0, "y": 5.0, "yaw": 1.2, "frame": "odom"},
            "wheel_nav_state": {"goal_id": "g-2", "status": "accepted", "percent": 10},
            "nav_goal": {"goalId": "g-123"},
            "wheel_nav_goal": {"id": "g-b-1"},
        }
        return responses.get(fn, {"ok": True})


@pytest.fixture()
def harness(tmp_path):
    registry = load_registry(FIXTURES)
    backend = FakeBrandBackend()
    manager = Manager(str(tmp_path / "audit.jsonl"))
    sage = FakeSage("allow")
    provider = DcProvider(backend, manager, sage, registry=registry)
    return {
        "registry": registry,
        "backend": backend,
        "manager": manager,
        "sage": sage,
        "provider": provider,
        "audit_path": tmp_path / "audit.jsonl",
    }


def _invoke(provider, device, capability, args, token=None, plan_id="plan-x"):
    call_args = {"device_id": device, "function": capability, "args": args}
    if token:
        call_args["confirm_token"] = token
    return provider.call("invoke_device", call_args, context={"plan_id": plan_id})


def _confirmed_write(h, device, capability, args):
    pending = _invoke(h["provider"], device, capability, args)
    assert pending["confirmation_required"] is True
    return _invoke(
        h["provider"], device, capability, args, token=pending["confirm_token"]
    )


def _calls_for(backend, function):
    return [c for c in backend.calls if c["function"] == function]


# -- loading / matching --------------------------------------------------

def test_registry_loads_two_brand_adapters(harness):
    profiles = {a.profile for a in harness["registry"].adapters}
    assert profiles == {"FakeQuadruped-A", "FakeWheeled-B"}
    dog = harness["registry"].adapter_for_device(harness["backend"].devices[0])
    assert dog is not None and dog.profile == "FakeQuadruped-A"
    assert "locomotion.velocity" in dog.capabilities
    assert "posture.set" in dog.capabilities
    car = harness["registry"].adapter_for_device(harness["backend"].devices[1])
    assert "posture.set" not in car.capabilities  # wheeled base omits posture
    legacy = harness["registry"].adapter_for_device(harness["backend"].devices[2])
    assert legacy is None


def test_invalid_adapter_fails_fast(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "version: wrong\nmatch: {profile: X}\ncapabilities: {}\n", encoding="utf-8"
    )
    from nereid_agent.capabilities import AdapterConfigError

    with pytest.raises(AdapterConfigError):
        load_registry(tmp_path)


def test_duplicate_profile_fails_fast(tmp_path):
    good = (FIXTURES / "brand_a_dog.yaml").read_text(encoding="utf-8")
    (tmp_path / "a.yaml").write_text(good, encoding="utf-8")
    (tmp_path / "b.yaml").write_text(good, encoding="utf-8")
    from nereid_agent.capabilities import AdapterConfigError

    with pytest.raises(AdapterConfigError):
        load_registry(tmp_path)


# -- two-brand rendering + canonical hash --------------------------------

def test_same_canonical_intent_renders_different_wire(harness):
    reg = harness["registry"]
    dog = reg.adapter_for_device(harness["backend"].devices[0])
    car = reg.adapter_for_device(harness["backend"].devices[1])
    dog_norm = reg.validate(
        dog.capabilities["locomotion.velocity"], {"vx_mps": 0.5, "wz_radps": 0.0}
    )
    car_norm = reg.validate(
        car.capabilities["locomotion.velocity"], {"vx_mps": 0.5, "wz_radps": 0.0}
    )
    assert dog_norm == {"vx_mps": 0.5, "vy_mps": 0.0, "wz_radps": 0.0}
    assert car_norm == dog_norm
    # Vendor units never enter the hash: same canonical intent + same device
    # identity hashes identically regardless of the adapter that renders it.
    h1 = canonical_hash("locomotion.velocity", "shared-device", dog_norm)
    h2 = canonical_hash("locomotion.velocity", "shared-device", car_norm)
    assert h1 == h2 and len(h1) == 64

    _confirmed_write(harness, "dog-1", "locomotion.velocity", {"vx_mps": 0.5, "wz_radps": 0})
    _confirmed_write(harness, "car-1", "locomotion.velocity", {"vx_mps": 0.5, "wz_radps": 0})

    dog_call = _calls_for(harness["backend"], "cmd_vel")[-1]
    car_call = _calls_for(harness["backend"], "wheel_cmd")[-1]
    assert dog_call["method"] == "PUT"
    assert dog_call["params"] == {
        "linear_x": 0.5,
        "linear_y": 0.0,
        "angular_z": 0.0,
    }
    assert car_call["params"] == {"linear_mm_s": 500.0, "angular_mrad_s": 0.0}


def test_differential_drive_rejects_lateral_velocity(harness):
    with pytest.raises(PolicyError) as ei:
        _confirmed_write(
            harness, "car-1", "locomotion.velocity", {"vx_mps": 0.5, "wz_radps": 0, "vy_mps": 0.2}
        )
    assert ei.value.code == "parameter_not_supported"
    assert _calls_for(harness["backend"], "wheel_cmd") == []


# -- canonical hash vectors ----------------------------------------------

def test_hash_key_order_invariant():
    a = normalize_params(
        "locomotion.velocity", {"vx_mps": 0.5, "vy_mps": 0.0, "wz_radps": 0.1}
    )
    b = normalize_params(
        "locomotion.velocity", {"wz_radps": 0.1, "vy_mps": 0.0, "vx_mps": 0.5}
    )
    assert canonical_hash("locomotion.velocity", "d1", a) == canonical_hash(
        "locomotion.velocity", "d1", b
    )


def test_hash_theta_normalization_and_mutation():
    base = normalize_params("navigation.goal", {"x_m": 1.0, "y_m": 2.0, "theta_rad": 3 * 3.141592653589793})
    assert -3.141592653589793 < base["theta_rad"] <= 3.141592653589793
    wrapped = normalize_params("navigation.goal", {"x_m": 1.0, "y_m": 2.0, "theta_rad": -3 * 3.141592653589793})
    assert wrapped["theta_rad"] == base["theta_rad"]
    h1 = canonical_hash("navigation.goal", "d1", base)
    changed = normalize_params("navigation.goal", {"x_m": 1.1, "y_m": 2.0})
    assert canonical_hash("navigation.goal", "d1", changed) != h1


def test_unknown_parameter_rejected_before_hash():
    with pytest.raises(CanonicalError) as ei:
        normalize_params("locomotion.velocity", {"vx_mps": 0.5, "wz_radps": 0, "bogus": 1})
    assert ei.value.code == "unknown_parameter"


# -- validation before any backend call ----------------------------------

@pytest.mark.parametrize(
    "device,cap,args",
    [
        ("dog-1", "locomotion.velocity", {"vx_mps": 5.0, "wz_radps": 0}),
        ("dog-1", "locomotion.velocity", {"vx_mps": 0.5, "wz_radps": 9.0}),
        ("dog-1", "posture.set", {"posture": "jump"}),
        ("dog-1", "locomotion.velocity", {"vx_mps": "fast", "wz_radps": 0}),
        ("dog-1", "locomotion.velocity", {"vx_mps": 0.5, "wz_radps": 0, "extra": 1}),
    ],
)
def test_invalid_params_block_before_backend(harness, device, cap, args):
    with pytest.raises(Exception):
        _invoke(harness["provider"], device, cap, args)
    assert harness["backend"].calls == []


# -- query_device reads ---------------------------------------------------

def test_query_read_capabilities_no_token_no_sage(harness):
    p = harness["provider"]
    battery = p.call(
        "query_device", {"device_id": "dog-1", "capability": "status.battery", "args": {}}
    )
    assert battery["result"] == {"level_pct": 81.5, "charging": True}
    pose = p.call(
        "query_device", {"device_id": "dog-1", "capability": "status.pose", "args": {}}
    )
    assert pose["result"]["x_m"] == 1.0 and pose["result"]["theta_rad"] == 3.0
    nav = p.call(
        "query_device", {"device_id": "dog-1", "capability": "navigation.status", "args": {}}
    )
    assert nav["result"] == {"goal_id": "g-9", "state": "executing", "progress_pct": 42}

    car_battery = p.call(
        "query_device", {"device_id": "car-1", "capability": "status.battery", "args": {}}
    )
    assert car_battery["result"] == {"level_pct": 64, "charging": False}
    assert harness["sage"].calls == []
    gets = [c for c in harness["backend"].calls if c["method"] == "GET"]
    assert {c["function"] for c in gets} == {
        "get_battery",
        "get_pose",
        "get_nav_state",
        "battery",
    }


def test_query_rejects_write_capability(harness):
    with pytest.raises(PolicyError) as ei:
        harness["provider"].call(
            "query_device",
            {"device_id": "dog-1", "capability": "locomotion.velocity", "args": {}},
        )
    assert ei.value.code == "not_read_capability"


def test_invoke_rejects_read_capability(harness):
    with pytest.raises(PolicyError) as ei:
        _invoke(harness["provider"], "dog-1", "status.battery", {})
    assert ei.value.code == "not_write_capability"


# -- allowlist ------------------------------------------------------------

def test_adapted_device_rejects_raw_and_undeclared(harness):
    with pytest.raises(PolicyError) as ei1:
        _invoke(harness["provider"], "dog-1", "raw_weird_command", {})
    assert ei1.value.code == "raw_command_allowlist_denied"
    with pytest.raises(PolicyError) as ei2:
        _invoke(harness["provider"], "car-1", "posture.set", {"posture": "stand"})
    assert ei2.value.code == "capability_not_declared"
    assert harness["backend"].calls == []


# -- legacy unadapted path ------------------------------------------------

def test_unadapted_device_keeps_legacy_write_gate(harness):
    pending = _invoke(harness["provider"], "legacy-1", "move", {"value": 1})
    assert pending["confirmation_required"] is True
    assert harness["backend"].calls == []
    out = _invoke(
        harness["provider"], "legacy-1", "move", {"value": 1}, token=pending["confirm_token"]
    )
    assert out["ok"] is True
    call = _calls_for(harness["backend"], "move")[-1]
    assert call["selector"] == "device(legacy-1).function(move)"
    assert call["params"] == {"value": 1}


# -- token/hash binding ---------------------------------------------------

def test_token_bound_to_canonical_hash_rejects_mutation_and_reuse(harness):
    pending = _invoke(
        harness["provider"], "dog-1", "locomotion.velocity", {"vx_mps": 0.5, "wz_radps": 0}
    )
    token = pending["confirm_token"]
    assert pending["canonical_hash"]

    # Mutated arguments with the same token: mismatch, token NOT consumed.
    with pytest.raises(PolicyError) as ei:
        _invoke(
            harness["provider"],
            "dog-1",
            "locomotion.velocity",
            {"vx_mps": 0.6, "wz_radps": 0},
            token=token,
        )
    assert ei.value.code == "token_binding_mismatch"
    assert _calls_for(harness["backend"], "cmd_vel") == []

    # Correct arguments confirm and consume the token.
    ok = _invoke(
        harness["provider"],
        "dog-1",
        "locomotion.velocity",
        {"vx_mps": 0.5, "wz_radps": 0},
        token=token,
    )
    assert ok == {"ok": True}
    assert len(_calls_for(harness["backend"], "cmd_vel")) == 1

    # Reuse is rejected.
    with pytest.raises(PolicyError) as ei2:
        _invoke(
            harness["provider"],
            "dog-1",
            "locomotion.velocity",
            {"vx_mps": 0.5, "wz_radps": 0},
            token=token,
        )
    assert ei2.value.code == "invalid_token"
    assert len(_calls_for(harness["backend"], "cmd_vel")) == 1


def test_token_cannot_bind_other_device_or_capability(harness):
    pending = _invoke(
        harness["provider"], "dog-1", "posture.set", {"posture": "stand"}
    )
    with pytest.raises(PolicyError) as ei:
        _invoke(
            harness["provider"],
            "dog-1",
            "posture.set",
            {"posture": "sit"},
            token=pending["confirm_token"],
        )
    assert ei.value.code == "token_binding_mismatch"


# -- Sage policy ----------------------------------------------------------

def test_sage_deny_blocks_ordinary_write(harness):
    harness["sage"].result = "deny"
    pending = _invoke(
        harness["provider"], "dog-1", "locomotion.velocity", {"vx_mps": 0.5, "wz_radps": 0}
    )
    with pytest.raises(PolicyError) as ei:
        _invoke(
            harness["provider"],
            "dog-1",
            "locomotion.velocity",
            {"vx_mps": 0.5, "wz_radps": 0},
            token=pending["confirm_token"],
        )
    assert ei.value.code == "sage_denied"
    assert _calls_for(harness["backend"], "cmd_vel") == []


def test_sage_unavailable_blocks_ordinary_write(harness):
    harness["sage"].result = SageUnavailable("down")
    pending = _invoke(
        harness["provider"], "dog-1", "locomotion.velocity", {"vx_mps": 0.5, "wz_radps": 0}
    )
    with pytest.raises(PolicyError) as ei:
        _invoke(
            harness["provider"],
            "dog-1",
            "locomotion.velocity",
            {"vx_mps": 0.5, "wz_radps": 0},
            token=pending["confirm_token"],
        )
    assert ei.value.code == "sage_unavailable"
    assert _calls_for(harness["backend"], "cmd_vel") == []


def test_soft_stop_permitted_when_sage_unavailable(harness):
    harness["sage"].result = SageUnavailable("network partition")
    out = _invoke(harness["provider"], "dog-1", "locomotion.stop", {})
    assert out == {"ok": True}
    stop_calls = _calls_for(harness["backend"], "stop_motion")
    assert len(stop_calls) == 1
    assert stop_calls[0]["params"] == {"stop": True}
    lines = [json.loads(x) for x in harness["manager"].audit_log()]
    gate = [
        e
        for e in lines
        if e.get("capability") == "locomotion.stop"
        and e.get("result") == "sage_unavailable_permit_stop"
    ]
    assert gate and gate[0]["risk"] == "stop" and gate[0]["token_present"] is False


def test_soft_stop_explicit_sage_deny_blocks(harness):
    harness["sage"].result = "deny"
    with pytest.raises(PolicyError) as ei:
        _invoke(harness["provider"], "dog-1", "locomotion.stop", {})
    assert ei.value.code == "sage_denied"
    assert _calls_for(harness["backend"], "stop_motion") == []


# -- emergency stop -------------------------------------------------------

def test_emergency_stop_rejected_by_both_meta_tools(harness):
    with pytest.raises(PolicyError) as ei1:
        _invoke(harness["provider"], "dog-1", "emergency_stop", {})
    assert ei1.value.code == "emergency_route_only"
    with pytest.raises(PolicyError) as ei2:
        harness["provider"].call(
            "query_device",
            {"device_id": "dog-1", "capability": "emergency_stop", "args": {}},
        )
    assert ei2.value.code == "emergency_route_only"
    assert harness["backend"].calls == []


def test_deterministic_emergency_route_uses_adapter_mapping(harness):
    result = harness["provider"].emergency_stop_all()
    assert result["state"] == "stopped"
    assert set(result["devices"]) == {"dog-1", "car-1", "legacy-1"}
    dog = [c for c in harness["backend"].calls if c["selector"] == "device(dog-1).function(emergency_stop)"]
    car = _calls_for(harness["backend"], "hard_stop")
    legacy = [c for c in harness["backend"].calls if c["selector"] == "device(legacy-1).function(emergency_stop)"]
    assert len(dog) == 1 and dog[0]["params"] == {"stop": True, "source": "agent-deterministic"}
    assert len(car) == 1 and car[0]["params"] == {"emergency": True}
    assert len(legacy) == 1 and legacy[0]["params"] == {}
    lines = [json.loads(x) for x in harness["manager"].audit_log()]
    safety = [e for e in lines if e.get("risk") == "safety" and e.get("result") == "ok"]
    assert len(safety) == 3
    assert all(e["tool"] == "emergency_stop" for e in safety)


# -- navigation -----------------------------------------------------------

def test_navigation_goal_status_cancel(harness):
    goal = _confirmed_write(
        harness,
        "dog-1",
        "navigation.goal",
        {"x_m": 1.0, "y_m": 2.0, "theta_rad": 0.5, "frame": "map"},
    )
    assert goal["result"]["goal_id"] == "g-123"
    goal_call = _calls_for(harness["backend"], "nav_goal")[-1]
    assert goal_call["params"] == {"x": 1.0, "y": 2.0, "theta": 0.5, "frame": "map"}

    status = harness["provider"].call(
        "query_device",
        {"device_id": "dog-1", "capability": "navigation.status", "args": {}},
    )
    assert status["result"]["state"] == "executing"

    _confirmed_write(harness, "dog-1", "navigation.cancel", {"goal_id": "g-9"})
    cancel_call = _calls_for(harness["backend"], "nav_cancel")[-1]
    assert cancel_call["params"] == {"goal_id": "g-9"}

    _confirmed_write(harness, "dog-1", "navigation.cancel", {})
    cancel_call2 = _calls_for(harness["backend"], "nav_cancel")[-1]
    assert cancel_call2["params"] == {}


# -- get_device_functions shape -------------------------------------------

def test_get_device_functions_lists_capabilities_and_raw(harness):
    out = harness["provider"].call(
        "get_device_functions", {"device_id": "dog-1"}
    )
    assert out["adapted"] is True
    assert out["profile"] == "FakeQuadruped-A"
    ids = {c["id"] for c in out["capabilities"]}
    assert {
        "status.battery",
        "locomotion.velocity",
        "emergency_stop",
    }.issubset(ids)
    vel = next(c for c in out["capabilities"] if c["id"] == "locomotion.velocity")
    assert vel["version"] == CATALOG_VERSION
    assert vel["risk"] == "write"
    assert vel["policy"] == {"token": "always", "sage": "always", "audit": True}
    assert "vx_mps" in vel["params_schema"]
    assert out["raw"]["results"] == []  # fake backend returns no raw commands


# -- audit v2 -------------------------------------------------------------

def test_audit_v2_fields_and_no_token_secret(harness):
    p = harness["provider"]
    pending = _invoke(
        p, "dog-1", "locomotion.velocity", {"vx_mps": 0.5, "wz_radps": 0}
    )
    token = pending["confirm_token"]
    _invoke(
        p,
        "dog-1",
        "locomotion.velocity",
        {"vx_mps": 0.5, "wz_radps": 0},
        token=token,
    )
    p.call(
        "query_device",
        {"device_id": "dog-1", "capability": "status.battery", "args": {}},
        context={"run_id": "run-abc"},
    )

    raw_lines = harness["audit_path"].read_text(encoding="utf-8").strip().splitlines()
    assert token not in "\n".join(raw_lines)
    events = [json.loads(line) for line in raw_lines]

    write_ok = next(
        e
        for e in events
        if e.get("capability") == "locomotion.velocity" and e.get("result") == "ok"
    )
    for key in (
        "audit_version",
        "timestamp",
        "tenant_id",
        "session_id",
        "run_id",
        "work_request_id",
        "work_set_id",
        "job_id",
        "mission_id",
        "plan_id",
        "step_id",
        "device_id",
        "tool",
        "capability",
        "canonical_hash",
        "risk",
        "catalog_version",
        "mission_version",
        "decision_id",
        "decision_version",
        "token_present",
        "grant_id",
        "result",
        "error_code",
        "wire_reference",
        "artifact_refs",
    ):
        assert key in write_ok, key
    assert write_ok["audit_version"] == 2
    assert write_ok["plan_id"] == "plan-x"
    assert write_ok["risk"] == "write"
    assert write_ok["catalog_version"] == CATALOG_COORDINATE
    assert write_ok["token_present"] is True
    assert write_ok["artifact_refs"] == []
    assert write_ok["wire_reference"] == {
        "adapter": "brand_a_dog.yaml",
        "function": "cmd_vel",
        "method": "PUT",
        "rendered_sha256": write_ok["wire_reference"]["rendered_sha256"],
        "redacted": True,
    }
    assert len(write_ok["wire_reference"]["rendered_sha256"]) == 64

    read_event = next(e for e in events if e.get("capability") == "status.battery")
    assert read_event["risk"] == "read"
    assert read_event["token_present"] is False
    assert read_event["run_id"] == "run-abc"
    assert read_event["wire_reference"]["method"] == "GET"


# -- exact profile/label matching and ambiguity ---------------------------

def test_missing_required_labels_means_no_match(harness):
    device = {
        "device_id": "dog-unlabeled",
        "profileName": "FakeQuadruped-A",
        "labels": [],
    }
    assert harness["registry"].adapter_for_device(device) is None


def test_overlapping_adapter_matches_are_a_configuration_error():
    from nereid_agent.capabilities.adapter import AdapterCap, CallSpec, DeviceAdapter
    from nereid_agent.capabilities.registry import CapabilityRegistry

    cap = AdapterCap(
        id="locomotion.stop",
        risk="stop",
        call=CallSpec(function="stop", method="PUT", payload={}),
    )
    first = DeviceAdapter("a.yaml", "a.yaml", "P", ("shared", "one"), {"locomotion.stop": cap})
    second = DeviceAdapter("b.yaml", "b.yaml", "P", ("shared", "two"), {"locomotion.stop": cap})
    registry = CapabilityRegistry([first, second])
    device = {"device_id": "d", "profileName": "P", "labels": ["shared", "one", "two"]}
    with pytest.raises(PolicyError) as ei:
        registry.adapter_for_device(device)
    assert ei.value.code == "adapter_match_conflict"


# -- Pilot canonical-hash/v1 known vectors kept locally for standalone CI --

def test_pilot_ch01_known_empty_params_hash():
    # Source: NereidPilot contracts/capabilities/vectors/canonical-hash.json
    # canonical-hash/v1 case CH-01-simple-empty-params.
    assert canonical_hash("status.battery", "dev-neutral-01", {}) == (
        "90ac35eb13244bb25f260cfbd030a7aff4e7c6d73100a2f9515382c38ab08e6b"
    )


def test_wz_rps_name_is_rejected():
    # The canonical angular-rate name is wz_radps; the rotations/second
    # draft name wz_rps is an unknown parameter (vector CH-08 family).
    with pytest.raises(CanonicalError) as ei:
        normalize_params(
            "locomotion.velocity",
            {"vx_mps": 0.5, "wz_radps": 0.1, "wz_rps": 1.0},
        )
    assert ei.value.code == "unknown_parameter"


def test_navigation_goal_accepts_optional_goal_id():
    normalized = normalize_params(
        "navigation.goal",
        {"x_m": 1.0, "y_m": 2.0, "goal_id": "goal-42"},
    )
    assert normalized["goal_id"] == "goal-42"
    assert normalized["theta_rad"] == 0.0 and normalized["frame"] == "map"


def test_ch04_vector_values_render_two_distinct_wires(harness):
    # Values and expected hash come from canonical-hash/v1 CH-04
    # (also capability-catalog-v1 adapter_render_vectors RENDER-TWO-BRAND-*).
    from nereid_agent.capabilities.canonical import canonical_json

    registry = harness["registry"]
    dog = next(a for a in registry.adapters if a.profile == "FakeQuadruped-A")
    car = next(a for a in registry.adapters if a.profile == "FakeWheeled-B")
    params = {"vx_mps": 0.5, "wz_radps": 0.25}

    dog_norm = registry.validate(dog.capabilities["locomotion.velocity"], params)
    car_norm = registry.validate(car.capabilities["locomotion.velocity"], params)
    assert dog_norm == car_norm == {"vx_mps": 0.5, "vy_mps": 0.0, "wz_radps": 0.25}
    expected_canonical = (
        '{"capability":"locomotion.velocity","device_id":"dev-neutral-01",'
        '"params":{"vx_mps":0.5,"vy_mps":0,"wz_radps":0.25}}'
    )
    intent = {
        "capability": "locomotion.velocity",
        "device_id": "dev-neutral-01",
        "params": dog_norm,
    }
    assert canonical_json(intent) == expected_canonical
    expected_hash = "fb6333587d0f85666acbe2e0f638e5ef2768c9444b825833d5d461dfb2a276b3"
    assert canonical_hash("locomotion.velocity", "dev-neutral-01", dog_norm) == expected_hash

    dog_wire = registry.render(dog.capabilities["locomotion.velocity"], dog_norm)
    car_wire = registry.render(car.capabilities["locomotion.velocity"], car_norm)
    assert dog_wire == {"linear_x": 0.5, "linear_y": 0.0, "angular_z": 0.25}
    assert car_wire == {"linear_mm_s": 500.0, "angular_mrad_s": 250.0}
