# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
import pytest

from nereid_agent.confirm import Manager
from nereid_agent.plan import execute_plan, validate_plan, PlanError
from nereid_agent.tools import DcProvider


class FakeBackend:
    def discover(self, selector, **kwargs):
        return {"results": [], "count": 0}

    def invoke(self, selector, params=None, **kwargs):
        return {"ok": True}


def make_plan(**overrides):
    plan = {
        "plan_id": "plan-1",
        "schema_version": 1,
        "issued_by": "nereidpilot",
        "sage_evaluation": {
            "decision_id": "d1",
            "version": 1,
            "result": "allow",
            "trace_ref": "trace-1",
        },
        "steps": [
            {"step_id": "s1", "tool": "list_devices", "args": {}, "read_only": True, "confirmation_required": False}
        ],
        "constraints": {"max_steps": 3, "deadline": "2026-12-25T00:00:00Z", "local_model_only": True},
        "model": {"predictor_id": "local-1", "endpoint_class": "local"},
    }
    plan.update(overrides)
    return plan


def test_validate_plan_ok():
    assert validate_plan(make_plan())["plan_id"] == "plan-1"


def test_validate_plan_rejects_unknown_issuer():
    with pytest.raises(PlanError, match="issued_by"):
        validate_plan(make_plan(issued_by="nereidagent"))


def test_validate_plan_rejects_max_steps_over_3():
    with pytest.raises(PlanError, match="max_steps"):
        validate_plan(make_plan(constraints={"max_steps": 10, "local_model_only": True}))


def test_validate_plan_rejects_write_marked_read_only():
    plan = make_plan()
    plan["steps"] = [
        {"step_id": "s1", "tool": "invoke_device", "args": {}, "read_only": True, "confirmation_required": True}
    ]
    with pytest.raises(PlanError, match="never read_only"):
        validate_plan(plan)


def test_execute_plan_runs_read_steps():
    result = execute_plan(make_plan(), DcProvider(FakeBackend(), Manager()), Manager())
    assert result["status"] == "done"
    assert len(result["results"]) == 1


class FailingBackend:
    def discover(self, selector, **kwargs):
        raise RuntimeError("edgex down")

    def invoke(self, selector, params=None, **kwargs):
        raise RuntimeError("edgex down")


def test_execute_plan_failed_step_aborts_with_partial_results():
    plan = make_plan()
    plan["steps"] = [
        {"step_id": "s1", "tool": "list_devices", "args": {}, "read_only": True, "confirmation_required": False},
        {"step_id": "s2", "tool": "list_devices", "args": {}, "read_only": True, "confirmation_required": False},
    ]
    result = execute_plan(plan, DcProvider(FailingBackend(), Manager()), Manager())
    assert result["status"] == "failed"
    assert result["step"] == "s1"
    assert "edgex down" in result["error"]


def test_audit_persisted_to_jsonl(tmp_path):
    path = tmp_path / "audit.jsonl"
    manager = Manager(str(path))
    manager.audit("hello")
    manager.audit_event(plan_id="p1", result="done")
    lines = path.read_text().strip().splitlines()
    assert len(lines) == 2
    assert '"event": "hello"' in lines[0]
    assert '"plan_id": "p1"' in lines[1]


def test_execute_plan_write_stops_for_confirmation():
    plan = make_plan()
    plan["steps"] = [
        {"step_id": "s1", "tool": "invoke_device", "args": {"device_id": "d1", "function": "move"}, "read_only": False, "confirmation_required": True}
    ]
    result = execute_plan(plan, DcProvider(FakeBackend(), Manager()), Manager())
    assert result["status"] == "confirmation_required"
    assert result["pending"]["confirm_token"]
