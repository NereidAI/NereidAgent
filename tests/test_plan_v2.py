# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Schema v2 Plan validation: the fifth meta-tool query_device."""
import pytest

from nereid_agent.capabilities.catalog import CATALOG_ID
from nereid_agent.confirm import Manager
from nereid_agent.plan import PlanError, execute_plan, validate_plan
from nereid_agent.tools import DcProvider


class FakeBackend:
    def discover(self, selector, **kwargs):
        return {"results": [], "count": 0}

    def invoke(self, selector, params=None, **kwargs):
        return {"ok": True}


def _plan(version=2, steps=None, catalog=CATALOG_ID):
    return {
        "plan_id": "plan-v2",
        "schema_version": version,
        "issued_by": "nereidpilot",
        "capability_catalog": catalog,
        "sage_evaluation": {
            "decision_id": "d1",
            "version": 1,
            "result": "allow",
            "trace_ref": "t1",
        },
        "steps": steps
        or [
            {
                "step_id": "s1",
                "tool": "query_device",
                "args": {"device_id": "dog-1", "capability": "status.battery"},
                "read_only": True,
                "confirmation_required": False,
            }
        ],
        "constraints": {"max_steps": 3, "local_model_only": True},
        "model": {"endpoint_class": "local"},
    }


def test_v2_accepts_query_device():
    plan = validate_plan(_plan())
    assert plan["schema_version"] == 2


def test_v1_rejects_query_device():
    with pytest.raises(PlanError, match="unknown tool"):
        validate_plan(_plan(version=1))


def test_query_requires_read_only_and_no_confirmation():
    bad = _plan(
        steps=[
            {
                "step_id": "s1",
                "tool": "query_device",
                "args": {"device_id": "d", "capability": "status.battery"},
                "read_only": False,
                "confirmation_required": False,
            }
        ]
    )
    with pytest.raises(PlanError, match="query_device must be read_only"):
        validate_plan(bad)

    bad2 = _plan(
        steps=[
            {
                "step_id": "s1",
                "tool": "query_device",
                "args": {"device_id": "d", "capability": "status.battery"},
                "read_only": True,
                "confirmation_required": True,
            }
        ]
    )
    with pytest.raises(PlanError, match="confirmation_required=false"):
        validate_plan(bad2)


def test_capability_steps_require_catalog_pin():
    plan = _plan(catalog=None)
    with pytest.raises(PlanError, match="capability_catalog"):
        validate_plan(plan)

    write_plan = _plan(
        catalog=None,
        steps=[
            {
                "step_id": "s1",
                "tool": "invoke_device",
                "args": {"device_id": "d", "function": "locomotion.velocity"},
                "read_only": False,
                "confirmation_required": True,
            }
        ],
    )
    with pytest.raises(PlanError, match="capability_catalog"):
        validate_plan(write_plan)


def test_unsupported_catalog_rejected():
    with pytest.raises(PlanError, match="unsupported capability_catalog"):
        validate_plan(_plan(catalog="robot-capabilities/v9"))


def test_legacy_v1_plan_with_raw_command_still_validates():
    plan = _plan(
        version=1,
        catalog=None,
        steps=[
            {
                "step_id": "s1",
                "tool": "invoke_device",
                "args": {"device_id": "d", "function": "move"},
                "read_only": False,
                "confirmation_required": True,
            }
        ],
    )
    assert validate_plan(plan)["schema_version"] == 1


def test_execute_v2_query_step():
    result = execute_plan(_plan(), DcProvider(FakeBackend(), Manager()), Manager())
    # No adapter for dog-1 in an empty registry -> provider returns a policy
    # failure, but the envelope itself is valid and execution reports it.
    assert result["status"] == "failed"
    assert "adapter" in result["error"]


def test_plan_rejects_emergency_stop_in_invoke_step():
    plan = _plan(
        steps=[
            {
                "step_id": "s1",
                "tool": "invoke_device",
                "args": {"device_id": "d", "function": "emergency_stop", "args": {}},
                "read_only": False,
                "confirmation_required": False,
            }
        ]
    )
    with pytest.raises(PlanError, match="emergency_stop"):
        validate_plan(plan)


def test_plan_rejects_emergency_stop_in_query_step():
    plan = _plan(
        steps=[
            {
                "step_id": "s1",
                "tool": "query_device",
                "args": {"device_id": "d", "capability": "emergency_stop", "args": {}},
                "read_only": True,
                "confirmation_required": False,
            }
        ]
    )
    with pytest.raises(PlanError, match="emergency_stop"):
        validate_plan(plan)


def test_v2_stop_confirmation_flag_must_match_catalog_policy():
    # locomotion.stop needs no token: a model-supplied true flag disagrees
    # with the recomputed catalog policy and is rejected.
    bad = _plan(
        steps=[
            {
                "step_id": "s1",
                "tool": "invoke_device",
                "args": {"device_id": "d", "function": "locomotion.stop", "args": {}},
                "read_only": False,
                "confirmation_required": True,
            }
        ]
    )
    with pytest.raises(PlanError, match="confirmation_required for 'locomotion.stop' must be False"):
        validate_plan(bad)

    good = _plan(
        steps=[
            {
                "step_id": "s1",
                "tool": "invoke_device",
                "args": {"device_id": "d", "function": "locomotion.stop", "args": {}},
                "read_only": False,
                "confirmation_required": False,
            }
        ]
    )
    assert validate_plan(good)["schema_version"] == 2


def test_v2_query_requires_device_and_capability():
    bad = _plan(
        steps=[
            {
                "step_id": "s1",
                "tool": "query_device",
                "args": {"device_id": "d"},
                "read_only": True,
                "confirmation_required": False,
            }
        ]
    )
    with pytest.raises(PlanError, match="device_id and capability"):
        validate_plan(bad)
