# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""nereid.delivery/v1 handler: auth, scopes, idempotency, wrappers, markers."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mission_support import FakeExecutor, make_envelope, make_mission, migrated_store

from nereid_agent.confirm import Manager
from nereid_agent.missions.auth import EdgeTokenAuthenticator, TestAuthenticator
from nereid_agent.missions.delivery import DeliveryHandler
from nereid_agent.missions.errors import (
    DeliveryAuthError,
    DeliveryValidationError,
    IdempotencyConflict,
    MissionError,
)
from nereid_agent.missions.service import MissionService

_PILOT_VECTORS = (
    Path(__file__).resolve().parents[2]
    / "NereidPilot"
    / "contracts"
    / "capabilities"
    / "vectors"
    / "mission-examples.json"
)


@pytest.fixture()
def setup(tmp_path):
    store = migrated_store(tmp_path)
    confirm = Manager(str(tmp_path / "audit.jsonl"))
    service = MissionService(store, executor=FakeExecutor())
    handler = DeliveryHandler(
        service,
        authenticator=TestAuthenticator(),
        confirm=confirm,
        plan_executor=lambda plan: {"status": "done", "plan_id": plan["plan_id"]},
    )
    return {"store": store, "service": service, "handler": handler, "confirm": confirm, "tmp": tmp_path}


def test_valid_mission_delivery_accepted_and_persisted(setup):
    response = setup["handler"].handle(make_envelope(), client_host="127.0.0.1")
    assert response.status_code == 202
    body = response.body
    assert body["message_id"] == "msg-test-001"
    assert body["mission_id"] == "mission-test-001"
    assert body["state"] == "completed"  # inline deterministic runner
    assert body["replayed"] is False

    stored = setup["store"].find_delivery_by_message("msg-test-001")
    assert stored["operation"] == "agent.mission"
    assert stored["mission_id"] == "mission-test-001"
    assert len(stored["payload_hash"]) == 64


def test_identical_redelivery_replays_stored_response(setup):
    envelope = make_envelope()
    first = setup["handler"].handle(envelope)
    second = setup["handler"].handle(json.loads(json.dumps(envelope)))
    assert second.status_code == first.status_code == 202
    assert second.body["replayed"] is True
    assert second.body["mission_id"] == first.body["mission_id"]
    # Only one delivery row and one Mission row.
    assert setup["store"].find_delivery_by_idempotency_key("idem-test-001") is not None
    assert len(setup["store"].list_missions()) == 1


def test_same_idempotency_key_different_hash_is_conflict(setup):
    setup["handler"].handle(make_envelope())
    changed = make_envelope(
        payload=make_mission(mission_id="mission-test-001", device_id="car-1"),
        message_id="msg-test-002",
    )
    with pytest.raises(IdempotencyConflict):
        setup["handler"].handle(changed)


def test_same_message_id_different_payload_is_conflict(setup):
    setup["handler"].handle(make_envelope())
    changed = make_envelope(
        message_id="msg-test-001",
        idempotency_key="idem-distinct-9",
        payload=make_mission(mission_id="mission-other"),
    )
    with pytest.raises(IdempotencyConflict):
        setup["handler"].handle(changed)


def test_expired_envelope_rejected_and_not_executed(setup):
    issued = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    envelope = make_envelope(issued_at=issued, expires_at=past)
    with pytest.raises(DeliveryValidationError) as ei:
        setup["handler"].handle(envelope)
    assert ei.value.code == "delivery_expired"
    assert setup["store"].list_missions() == []


def test_wrong_scope_for_operation_forbidden(setup):
    envelope = make_envelope(scope="agent.plan.invoke")  # mission needs mission.invoke
    with pytest.raises(DeliveryValidationError) as ei:
        setup["handler"].handle(envelope)
    assert ei.value.http_status == 403
    assert "agent.mission.invoke" in str(ei.value)


def test_missing_required_field_rejected(setup):
    envelope = make_envelope()
    del envelope["idempotency_key"]
    with pytest.raises(DeliveryValidationError, match="idempotency_key"):
        setup["handler"].handle(envelope)


def test_mission_nested_wrappers_forbidden(setup):
    for wrapper in ({"plan": {"plan_id": "p"}}, {"mission": make_mission()}):
        envelope = make_envelope(payload=wrapper, idempotency_key=f"idem-{len(wrapper)}")
        with pytest.raises(DeliveryValidationError) as ei:
            setup["handler"].handle(envelope)
        assert ei.value.code == "mission_wrapper_forbidden"


def test_transport_bearer_required_for_non_loopback(tmp_path):
    store = migrated_store(tmp_path, name="auth.db")
    service = MissionService(store, executor=FakeExecutor())
    handler = DeliveryHandler(
        service, authenticator=EdgeTokenAuthenticator(token="edge-secret")
    )
    with pytest.raises(DeliveryAuthError):
        handler.handle(make_envelope(), headers={}, client_host="10.20.30.40")
    with pytest.raises(DeliveryAuthError):
        handler.handle(
            make_envelope(),
            headers={"Authorization": "Bearer wrong"},
            client_host="10.20.30.40",
        )
    ok = handler.handle(
        make_envelope(),
        headers={"Authorization": "Bearer edge-secret"},
        client_host="10.20.30.40",
    )
    assert ok.status_code == 202


def test_loopback_trusted_without_bearer(tmp_path):
    store = migrated_store(tmp_path, name="loop.db")
    service = MissionService(store, executor=FakeExecutor())
    handler = DeliveryHandler(service, authenticator=EdgeTokenAuthenticator(token="x"))
    first_mission = make_mission()
    assert handler.handle(
        make_envelope(payload=first_mission), client_host="127.0.0.1"
    ).status_code == 202
    assert handler.handle(
        make_envelope(
            payload=first_mission, message_id="m2", idempotency_key="k2"
        ),
        client_host="::1",
    ).status_code == 202


def _legacy_plan():
    return {
        "plan_id": "plan-vector-v1-historical-001",
        "schema_version": 1,
        "issued_by": "nereidpilot",
        "sage_evaluation": {
            "decision_id": "sage-decision-historical",
            "version": 1,
            "result": "allow",
            "trace_ref": "trace/plan-historical",
        },
        "steps": [
            {
                "step_id": "s1",
                "tool": "list_devices",
                "args": {},
                "read_only": True,
                "confirmation_required": False,
            }
        ],
        "constraints": {"max_steps": 3, "local_model_only": True},
    }


def test_agent_plan_legacy_wrapper_emits_marker(setup):
    envelope = make_envelope(
        operation="agent.plan",
        payload={"plan": _legacy_plan()},
        message_id="msg-plan-1",
        idempotency_key="idem-plan-1",
    )
    response = setup["handler"].handle(envelope)
    assert response.status_code == 200
    assert response.body["legacy_wrapper"] is True
    assert response.body["plan_id"] == "plan-vector-v1-historical-001"
    assert response.body["result"]["status"] == "done"

    lines = setup["confirm"].audit_log()
    assert any('"event": "legacy_plan_wrapper' in line for line in lines)
    structured = [json.loads(line) for line in lines if "legacy_plan_wrapper" in line]
    assert any(e.get("result") == "legacy_plan_wrapper" for e in structured)


def test_agent_plan_direct_object_accepted_without_marker(setup):
    envelope = make_envelope(
        operation="agent.plan",
        payload=_legacy_plan(),
        message_id="msg-plan-2",
        idempotency_key="idem-plan-2",
    )
    response = setup["handler"].handle(envelope)
    assert response.status_code == 200
    assert response.body["legacy_wrapper"] is False
    assert not any("legacy_plan_wrapper" in line for line in setup["confirm"].audit_log())


def test_event_operation_authenticated_but_deferred(setup):
    envelope = make_envelope(
        operation="agent.event",
        payload_type="nereid.event/v1",
        payload={"event_id": "evt-1", "event_type": "agent.accepted"},
        message_id="msg-evt-1",
        idempotency_key="idem-evt-1",
    )
    with pytest.raises(MissionError) as ei:
        setup["handler"].handle(envelope)
    assert ei.value.http_status == 501
    assert ei.value.code == "agent_event_deferred"
    # Deferred processing does not create a delivery idempotency row.
    assert setup["store"].find_delivery_by_message("msg-evt-1") is None


def test_artifact_upload_operation_authenticated_but_deferred(setup):
    envelope = make_envelope(
        operation="artifact.upload",
        payload_type="nereid.artifact/v1",
        payload={"artifact_id": "art-inbound-1"},
        message_id="msg-art-1",
        idempotency_key="idem-art-1",
    )
    with pytest.raises(MissionError) as ei:
        setup["handler"].handle(envelope)
    assert ei.value.http_status == 501
    assert ei.value.code == "artifact_upload_deferred"
    assert setup["store"].find_delivery_by_message("msg-art-1") is None


def test_status_and_cancel_routes_via_service(setup):
    setup["handler"].handle(make_envelope())
    status = setup["service"].handle_status_body({"mission_id": "mission-test-001"})
    assert status["state"] == "completed"
    # Canceling a terminal Mission returns the same terminal snapshot.
    canceled = setup["service"].handle_cancel_body({"mission_id": "mission-test-001"})
    assert canceled["state"] == "completed"
    with pytest.raises(Exception):
        setup["service"].handle_status_body({"mission_id": "missing"})


@pytest.mark.skipif(not _PILOT_VECTORS.exists(), reason="Pilot mission-examples vector absent")
def test_pilot_delivery_examples_behave_as_published(tmp_path):
    data = json.loads(_PILOT_VECTORS.read_text(encoding="utf-8"))
    store = migrated_store(tmp_path, name="pilot.db")
    confirm = Manager(str(tmp_path / "pilot-audit.jsonl"))
    service = MissionService(store, executor=FakeExecutor())
    # Fixed clock inside the vectors' validity window (10:00-10:05 +08:00).
    vector_now = lambda: datetime(2026, 12, 27, 2, 2, tzinfo=timezone.utc)
    handler = DeliveryHandler(
        service, authenticator=TestAuthenticator(), confirm=confirm, now=vector_now
    )

    valid_mission = next(
        e for e in data["delivery_examples"] if e["case_id"] == "DELIVERY-V1-MISSION-01"
    )
    response = handler.handle(valid_mission["instance"])
    assert response.status_code == 202
    assert response.body["mission_id"] == "mission-vector-001"

    bad_wrapper = next(
        e for e in data["delivery_examples"]
        if e["case_id"] == "DELIVERY-V1-MISSION-WRONG-WRAPPER-01"
    )
    with pytest.raises(DeliveryValidationError):
        handler.handle(bad_wrapper["instance"])

    legacy_plan = next(
        e for e in data["delivery_examples"]
        if e["case_id"] == "DELIVERY-V1-AGENT-PLAN-LEGACY-WRAPPER-01"
    )
    plan_handler = DeliveryHandler(
        service,
        authenticator=TestAuthenticator(),
        confirm=confirm,
        plan_executor=lambda plan: {"status": "done"},
        now=vector_now,
    )
    result = plan_handler.handle(legacy_plan["instance"])
    assert result.status_code == 200
    assert result.body["legacy_wrapper"] is True
