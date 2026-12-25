# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Plan envelope execution per the NereidPilot contract.

A Plan is the only object the edge accepts from the cloud. Steps execute
deterministically through the meta-tools; the local model fills
parameters and selects among pre-approved tools only. The Sage gate is
checked on the envelope (``sage_evaluation.result``); local re-evaluation
before writes is enforced by the confirmation gate in the provider.
"""
from __future__ import annotations

from typing import Any

from .confirm import Manager
from .tools import DcProvider

TOOLS = {"describe_fleet", "list_devices", "get_device_functions", "invoke_device"}
READ_ONLY_TOOLS = {"describe_fleet", "list_devices", "get_device_functions"}


class PlanError(ValueError):
    """Raised when a Plan envelope violates the contract."""


def validate_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Validate a Plan envelope against the contract (schema v1)."""
    if not isinstance(plan, dict):
        raise PlanError("plan must be an object")
    if plan.get("issued_by") != "nereidpilot":
        raise PlanError("issued_by must be 'nereidpilot'")
    if plan.get("schema_version") != 1:
        raise PlanError("unknown schema_version")
    if not plan.get("plan_id"):
        raise PlanError("plan_id is required")
    evaluation = plan.get("sage_evaluation")
    if not isinstance(evaluation, dict) or evaluation.get("result") not in (
        "allow",
        "deny",
        "confirm_required",
    ):
        raise PlanError("sage_evaluation.result must be allow/deny/confirm_required")
    if evaluation.get("result") == "deny":
        raise PlanError("sage evaluation denied the plan")
    constraints = plan.get("constraints") or {}
    if constraints.get("local_model_only") is not True:
        raise PlanError("constraints.local_model_only must be true")
    if not isinstance(constraints.get("max_steps"), int) or constraints.get(
        "max_steps", 99
    ) > 3:
        raise PlanError("constraints.max_steps must be <= 3")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not steps:
        raise PlanError("steps must be a non-empty list")
    for step in steps:
        if step.get("tool") not in TOOLS:
            raise PlanError(f"unknown tool {step.get('tool')!r}")
        if step.get("tool") in READ_ONLY_TOOLS and step.get("read_only") is not True:
            raise PlanError(f"{step['tool']} must be read_only")
        if step.get("tool") == "invoke_device" and step.get("read_only") is not False:
            raise PlanError("invoke_device is never read_only")
        if not isinstance(step.get("args"), dict):
            raise PlanError("step args must be an object")
    model = plan.get("model") or {}
    if model.get("endpoint_class", "local") != "local":
        raise PlanError("edge model must be a local predictor")
    return plan


def execute_plan(plan: dict[str, Any], provider: DcProvider, confirm: Manager) -> dict[str, Any]:
    """Execute a validated Plan deterministically, step by step.

    Write steps without a confirmation token stop execution and return
    the pending confirmation (the provider issues the token); the
    caller confirms via ``/api/v3/agent/confirm``.
    """
    validate_plan(plan)
    results = []
    plan_id = plan["plan_id"]
    for step in plan["steps"]:
        step_id = step.get("step_id", "")
        confirm.audit(f"plan {plan_id} step {step_id} {step['tool']}")
        try:
            result = provider.call(step["tool"], dict(step["args"]))
        except Exception as exc:  # noqa: BLE001 - report and abort the Plan
            confirm.audit_event(
                plan_id=plan_id,
                device_id=str(step.get("args", {}).get("device_id", "")),
                result=f"failed:{exc}",
            )
            return {
                "plan_id": plan_id,
                "status": "failed",
                "step": step_id,
                "error": str(exc),
                "results": results,
            }
        if isinstance(result, dict) and result.get("confirmation_required"):
            confirm.audit_event(
                plan_id=plan_id,
                device_id=str(step.get("args", {}).get("device_id", "")),
                token_present=False,
                result="confirmation_required",
            )
            return {
                "plan_id": plan_id,
                "status": "confirmation_required",
                "step": step_id,
                "pending": result,
                "results": results,
            }
        results.append(result)
    confirm.audit_event(plan_id=plan_id, result="done")
    return {"plan_id": plan_id, "status": "done", "results": results}
