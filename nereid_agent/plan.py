# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Plan envelope execution per the NereidPilot contract.

A Plan is the only object the edge accepts from the cloud. Steps execute
deterministically through the meta-tools; the local model fills
parameters and selects among pre-approved tools only. The Sage gate is
checked on the envelope (``sage_evaluation.result``); local re-evaluation
before writes is enforced by the confirmation gate in the provider.

Schema compatibility:

* ``schema_version: 1`` — the original four meta-tools only.
* ``schema_version: 2`` — adds the permanent read-only ``query_device``
  meta-tool and the optional top-level ``capability_catalog`` pin.

The Agent independently enforces tool/flag/capability policy; it never
trusts model-supplied ``read_only`` or risk flags.
"""
from __future__ import annotations

from typing import Any

from .capabilities.catalog import CATALOG_ID, CAPABILITIES
from .confirm import Manager
from .tools import DcProvider

TOOLS_V1 = {
    "describe_fleet",
    "list_devices",
    "get_device_functions",
    "invoke_device",
}
TOOLS_V2 = TOOLS_V1 | {"query_device"}
READ_ONLY_TOOLS = {"describe_fleet", "list_devices", "get_device_functions", "query_device"}


class PlanError(ValueError):
    """Raised when a Plan envelope violates the contract."""


def validate_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Validate a Plan envelope against contract schema v1 or v2."""
    if not isinstance(plan, dict):
        raise PlanError("plan must be an object")
    if plan.get("issued_by") != "nereidpilot":
        raise PlanError("issued_by must be 'nereidpilot'")
    schema_version = plan.get("schema_version")
    if schema_version not in (1, 2):
        raise PlanError("unknown schema_version")
    if not plan.get("plan_id"):
        raise PlanError("plan_id is required")

    catalog = plan.get("capability_catalog")
    if catalog is not None and catalog != CATALOG_ID:
        raise PlanError(
            f"unsupported capability_catalog {catalog!r}; expected {CATALOG_ID!r}"
        )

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

    allowed_tools = TOOLS_V1 if schema_version == 1 else TOOLS_V2
    uses_capabilities = catalog == CATALOG_ID
    for step in steps:
        tool = step.get("tool")
        if tool not in allowed_tools:
            raise PlanError(f"unknown tool {tool!r} for schema_version {schema_version}")
        if not isinstance(step.get("args"), dict):
            raise PlanError("step args must be an object")
        args = step["args"]

        # emergency_stop is discovery/audit/safety-route only and must
        # never appear in a Plan step, regardless of the tool wrapper.
        targeted = str(args.get("function") or args.get("capability") or "")
        if targeted == "emergency_stop" or targeted.startswith("emergency_stop."):
            raise PlanError(
                "emergency_stop is not allowed in Plan steps; "
                "use POST /api/v3/agent/emergency-stop"
            )

        if tool in ("describe_fleet", "list_devices", "get_device_functions"):
            if step.get("read_only") is not True:
                raise PlanError(f"{tool} must be read_only")
        if tool == "query_device":
            if step.get("read_only") is not True:
                raise PlanError("query_device must be read_only")
            if step.get("confirmation_required") is not False:
                raise PlanError("query_device must have confirmation_required=false")
            if not str(args.get("device_id", "")) or not str(args.get("capability", "")):
                raise PlanError("query_device args require non-empty device_id and capability")
            qcap = str(args["capability"])
            qspec = CAPABILITIES.get(qcap)
            if qspec is not None and qspec.risk != "read":
                raise PlanError(
                    f"query_device capability {qcap!r} is not a read capability; "
                    "writes use invoke_device"
                )
            uses_capabilities = True
        if tool == "invoke_device":
            if step.get("read_only") is not False:
                raise PlanError("invoke_device is never read_only")
            function = str(args.get("function", ""))
            if not function:
                raise PlanError("invoke_device args require a non-empty function")
            if "." in function:
                # Standard capability ids are dotted (locomotion.velocity, ...);
                # legacy raw EdgeX command names are not.
                uses_capabilities = True
            # For schema v2 standard capabilities the edge recomputes the
            # confirmation policy from the catalog; a model-supplied flag
            # that disagrees is rejected (contract section 3.3).
            if schema_version == 2 and function in CAPABILITIES:
                expected_confirmation = CAPABILITIES[function].token != "never"
                if not isinstance(step.get("confirmation_required"), bool):
                    raise PlanError(
                        "invoke_device steps require boolean confirmation_required"
                    )
                if step["confirmation_required"] != expected_confirmation:
                    raise PlanError(
                        f"confirmation_required for {function!r} must be "
                        f"{expected_confirmation} per the pinned capability catalog"
                    )

    if uses_capabilities and catalog != CATALOG_ID:
        raise PlanError(
            f"capability steps require capability_catalog={CATALOG_ID!r} at schema_version 2"
        )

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
        # Step-scoped correlation reaches the audit events emitted by the
        # provider for this invocation.
        context = {"plan_id": plan_id, "step_id": str(step_id)}
        # Never forward provider-internal underscore keys from a Plan.
        safe_args = {
            k: v for k, v in dict(step["args"]).items() if not str(k).startswith("_")
        }
        try:
            result = provider.call(step["tool"], safe_args, context=context)
        except Exception as exc:  # noqa: BLE001 - report and abort the Plan
            confirm.audit_event(
                plan_id=plan_id,
                device_id=str(step.get("args", {}).get("device_id", "")),
                tool=step["tool"],
                result=f"failed:{getattr(exc, 'code', '') or exc}",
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
                tool=step["tool"],
                capability=str(step.get("args", {}).get("function", "")),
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
