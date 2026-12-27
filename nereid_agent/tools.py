# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""The Device Connect meta-tools and the capability-aware provider.

LLM-facing surface (Pilot Option B, schema v2):

1. ``describe_fleet``     - read-only
2. ``list_devices``       - read-only
3. ``get_device_functions`` - read-only, extended with capabilities
4. ``query_device``       - permanently read-only standard capabilities
5. ``invoke_device``      - permanently a physical-write/stop tool

The legacy four-tool/schema-v1 behaviour is preserved for devices without
a capability adapter: raw command names pass through the existing
token + Sage gates. ``emergency_stop`` is never callable through a
meta-tool; it is reachable only via :meth:`DcProvider.emergency_stop_all`,
invoked by the deterministic HTTP route.
"""
from __future__ import annotations

import logging
from typing import Any, Protocol

from .capabilities.canonical import CanonicalError, canonical_hash
from .capabilities.catalog import (
    CAPABILITIES,
    CATALOG_COORDINATE,
    CATALOG_VERSION,
    MISSING,
    STOP_CAPABILITIES,
)
from .capabilities.registry import CapabilityRegistry, PolicyError
from .confirm import Manager
from .sage import SageClient, SageUnavailable

logger = logging.getLogger(__name__)


def meta_tools() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "describe_fleet",
                "description": "Describe the fleet: device counts by type and location.",
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "list_devices",
                "description": "List devices, optionally filtered by device_type and location.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "device_type": {"type": "string"},
                        "location": {"type": "string"},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_device_functions",
                "description": (
                    "Get declared standard capabilities and raw commands for a device."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {"device_id": {"type": "string"}},
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "query_device",
                "description": (
                    "Read a standard read-only capability (e.g. status.battery, "
                    "status.pose, navigation.status). Never writes; no token."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "device_id": {"type": "string"},
                        "capability": {"type": "string"},
                        "args": {"type": "object"},
                    },
                    "required": ["device_id", "capability"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "invoke_device",
                "description": (
                    "Invoke a physical write/stop capability or a legacy raw command. "
                    "Ordinary writes require a one-time confirmation token and local "
                    "Sage re-evaluation; locomotion.stop is a token-free protective stop. "
                    "emergency_stop is rejected here: use the deterministic emergency route."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "device_id": {"type": "string"},
                        "function": {"type": "string"},
                        "args": {"type": "object"},
                        "confirm_token": {"type": "string"},
                    },
                    "required": ["device_id", "function"],
                },
            },
        },
    ]


class ToolProvider(Protocol):
    def call(
        self, name: str, args: dict[str, Any], context: dict[str, Any] | None = None
    ) -> Any: ...


class DcBackend(Protocol):
    """Minimal backend slice used by DcProvider (EdgeX REST or DC mesh)."""

    def discover(self, selector: str, **kwargs: Any) -> dict[str, Any]: ...

    def invoke(
        self, selector: str, params: dict[str, Any] | None = None, **kwargs: Any
    ) -> dict[str, Any]: ...


def _clean_args(args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        return {}
    # Underscore-prefixed keys are provider-internal; never accept them from
    # the model, a Plan step or an HTTP caller.
    return {k: v for k, v in args.items() if not str(k).startswith("_")}


class DcProvider:
    """Meta-tool provider over an EdgeX/DC backend and capability registry."""

    def __init__(
        self,
        backend: DcBackend,
        confirm: Manager,
        sage: SageClient | None = None,
        registry: CapabilityRegistry | None = None,
    ) -> None:
        self._backend = backend
        self._confirm = confirm
        self._sage = sage
        self._registry = registry or CapabilityRegistry([])

    # -- dispatch --------------------------------------------------------
    def call(
        self,
        name: str,
        args: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> Any:
        args = _clean_args(args)
        ctx = context or {}
        if name == "describe_fleet":
            return self._backend.discover("device(*)")
        if name == "list_devices":
            selector = self._device_selector(args)
            return self._backend.discover(selector)
        if name == "get_device_functions":
            return self._functions(args, ctx)
        if name == "query_device":
            return self._query(args, ctx)
        if name == "invoke_device":
            return self._invoke(args, ctx)
        raise ValueError(f"unknown tool {name!r}")

    @staticmethod
    def _device_selector(args: dict[str, Any]) -> str:
        parts = []
        if args.get("device_type"):
            parts.append(f"category:{args['device_type']}")
        if args.get("location"):
            parts.append(f"location:{args['location']}")
        return "device(" + ",".join(parts) + ")" if parts else "device(*)"

    # Context keys that join Agent audit records to Pilot/Fleet records
    # (audit-event-v2 correlation fields). Missing keys serialize as "".
    _CONTEXT_CORRELATION_KEYS = (
        "tenant_id",
        "session_id",
        "work_request_id",
        "work_set_id",
        "job_id",
        "mission_id",
        "mission_version",
        "step_id",
        "grant_id",
    )

    def _audit(self, ctx: dict[str, Any], **fields: Any) -> None:
        correlation = {
            key: str(ctx[key])
            for key in self._CONTEXT_CORRELATION_KEYS
            if ctx.get(key)
        }
        self._confirm.audit_event(
            plan_id=str(ctx.get("plan_id", "")),
            run_id=str(ctx.get("run_id", "")),
            **correlation,
            **fields,
        )

    # -- device/adapter resolution --------------------------------------
    def _device_info(self, device_id: str) -> dict[str, Any]:
        try:
            listing = self._backend.discover("device(*)")
        except Exception:  # noqa: BLE001 - discovery failure must not fake a match
            listing = {"results": []}
        for dev in listing.get("results") or []:
            if dev.get("device_id") == device_id or dev.get("name") == device_id:
                return dev
        return {"device_id": device_id, "profileName": "", "labels": []}

    def _adapter_for(self, device_id: str):  # type: ignore[no-untyped-def]
        return self._registry.adapter_for_device(self._device_info(device_id))

    # -- get_device_functions -------------------------------------------
    def _functions(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        device_id = str(args.get("device_id", ""))
        raw = self._backend.discover(f"device({device_id}).function(*)")
        result: dict[str, Any] = {
            "device_id": device_id,
            "results": raw.get("results", []) if isinstance(raw, dict) else [],
            "raw": raw,
        }
        if not device_id or device_id == "*":
            return result
        adapter = self._adapter_for(device_id)
        info = self._device_info(device_id)
        if adapter is None:
            result.update(
                profile=str(info.get("profileName", "")),
                adapted=False,
                capabilities=[],
                raw_commands=[
                    r.get("function", "")
                    for r in result["results"]
                    if isinstance(r, dict) and r.get("function")
                ],
            )
            return result

        capabilities = []
        for cid, acap in adapter.capabilities.items():
            spec = CAPABILITIES[cid]
            capabilities.append(
                {
                    "id": cid,
                    "version": CATALOG_VERSION,
                    "risk": spec.risk,
                    "policy": {
                        "token": spec.token,
                        "sage": spec.sage,
                        "audit": True,
                    },
                    "params_schema": {
                        p.name: {
                            "type": p.type,
                            "required": p.required,
                            **({"enum": list(p.enum)} if p.enum else {}),
                            **({"min": p.min} if p.min is not None else {}),
                            **({"max": p.max} if p.max is not None else {}),
                            **({"default": p.default} if p.default is not MISSING else {}),
                            **({"unit": p.unit} if p.unit else {}),
                        }
                        for p in spec.params
                    },
                    "response_schema": dict(spec.response),
                }
            )
        result.update(
            profile=adapter.profile,
            adapted=True,
            capabilities=capabilities,
            raw_commands=[
                r.get("function", "")
                for r in result["results"]
                if isinstance(r, dict) and r.get("function")
            ],
        )
        return result

    # -- query_device (reads) -------------------------------------------
    def _query(self, args: dict[str, Any], ctx: dict[str, Any]) -> Any:
        device_id = str(args.get("device_id", ""))
        capability = str(args.get("capability", ""))
        params = args.get("args") or {}
        if not device_id or not capability:
            raise PolicyError("invalid_args", "device_id and capability are required")
        if capability == "emergency_stop":
            self._audit(
                ctx,
                device_id=device_id,
                tool="query_device",
                capability="emergency_stop",
                risk="safety",
                result="denied:emergency_route_only",
                error_code="emergency_route_only",
            )
            raise PolicyError(
                "emergency_route_only",
                "emergency_stop is only reachable via POST /api/v3/agent/emergency-stop",
            )
        if CAPABILITIES.get(capability) is None:
            self._audit(
                ctx,
                device_id=device_id,
                tool="query_device",
                capability=capability,
                result="denied:unknown_capability",
                error_code="unknown_capability",
            )
            raise PolicyError("unknown_capability", f"unknown capability {capability!r}")

        adapter = self._adapter_for(device_id)
        if adapter is None:
            self._audit(
                ctx,
                device_id=device_id,
                tool="query_device",
                capability=capability,
                risk="read",
                result="denied:no_adapter",
                error_code="no_adapter",
            )
            raise PolicyError(
                "no_adapter", f"device {device_id!r} has no capability adapter"
            )
        acap = adapter.capabilities.get(capability)
        spec = CAPABILITIES[capability]
        if acap is None or spec.risk != "read":
            self._audit(
                ctx,
                device_id=device_id,
                tool="query_device",
                capability=capability,
                risk=spec.risk,
                result="denied:not_read_capability",
                error_code="not_read_capability",
            )
            raise PolicyError(
                "not_read_capability",
                f"{capability!r} is not a read capability; writes use invoke_device",
            )

        try:
            normalized = self._registry.validate(acap, params)
        except (CanonicalError, PolicyError) as exc:
            self._audit(
                ctx,
                device_id=device_id,
                tool="query_device",
                capability=capability,
                risk="read",
                catalog_version=CATALOG_COORDINATE,
                result=f"denied:{getattr(exc, 'code', 'invalid_params')}",
            )
            raise

        raw = self._backend.invoke(
            f"device({device_id}).function({acap.call.function})",
            params=None,
            method=acap.call.method,
        )
        mapped = self._registry.map_response(acap, raw)
        wire = {
            "adapter": adapter.name,
            "function": acap.call.function,
            "method": acap.call.method,
            "rendered_sha256": self._registry.render_wire_hash(None),
            "redacted": True,
        }
        self._audit(
            ctx,
            device_id=device_id,
            tool="query_device",
            capability=capability,
            risk="read",
            catalog_version=CATALOG_COORDINATE,
            token_present=False,
            result="ok",
            wire_reference=wire,
        )
        return {"device_id": device_id, "capability": capability, "result": mapped}

    # -- invoke_device (writes/stop) ------------------------------------
    def _invoke(self, args: dict[str, Any], ctx: dict[str, Any]) -> Any:
        device_id = str(args.get("device_id", ""))
        function = str(args.get("function", ""))
        params = args.get("args") or {}
        token = args.get("confirm_token")
        if not device_id or not function:
            raise PolicyError("invalid_args", "device_id and function are required")

        # Hard safety boundary: the meta-tool path (LLM or Plan) can never
        # trigger emergency_stop. Only emergency_stop_all() may.
        if function == "emergency_stop" or function.startswith("emergency_stop."):
            self._audit(
                ctx,
                device_id=device_id,
                tool="invoke_device",
                capability="emergency_stop",
                risk="safety",
                token_present=bool(token),
                result="denied:emergency_route_only",
                error_code="emergency_route_only",
            )
            raise PolicyError(
                "emergency_route_only",
                "emergency_stop is only reachable via POST /api/v3/agent/emergency-stop",
            )

        adapter = self._adapter_for(device_id)
        if adapter is not None:
            acap = adapter.capabilities.get(function)
            if acap is None:
                code = (
                    "capability_not_declared"
                    if function in CAPABILITIES
                    else "raw_command_allowlist_denied"
                )
                self._audit(
                    ctx,
                    device_id=device_id,
                    tool="invoke_device",
                    capability=function if function in CAPABILITIES else "",
                    risk=CAPABILITIES[function].risk if function in CAPABILITIES else "write",
                    token_present=bool(token),
                    result=f"denied:{code}",
                    error_code=code,
                )
                raise PolicyError(
                    code,
                    f"device {device_id!r} adapter {adapter.name!r} does not declare "
                    f"{function!r}; raw commands are allowlisted",
                )
            spec = CAPABILITIES[function]
            if spec.risk == "read":
                raise PolicyError(
                    "not_write_capability",
                    f"{function!r} is a read capability; use query_device",
                )
            if spec.risk == "safety":
                raise PolicyError("emergency_route_only", "safety capability route only")
            return self._invoke_capability(device_id, function, params, token, ctx, adapter, acap)

        return self._invoke_legacy(device_id, function, params, token, ctx)

    def _sage_input(
        self,
        *,
        device_id: str,
        capability: str,
        risk: str,
        canonical_hash_value: str,
        normalized: dict[str, Any],
        ctx: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "plan_id": str(ctx.get("plan_id", "")),
            "run_id": str(ctx.get("run_id", "")),
            "device_id": device_id,
            "capability": capability,
            "risk": risk,
            "canonical_hash": canonical_hash_value,
            "catalog_version": CATALOG_COORDINATE,
            "params": normalized,
        }

    def _invoke_capability(
        self,
        device_id: str,
        capability: str,
        params: dict[str, Any],
        token: Any,
        ctx: dict[str, Any],
        adapter: Any,
        acap: Any,
    ) -> Any:
        spec = CAPABILITIES[capability]
        try:
            normalized = self._registry.validate(acap, params)
        except (CanonicalError, PolicyError) as exc:
            self._audit(
                ctx,
                device_id=device_id,
                tool="invoke_device",
                capability=capability,
                risk=spec.risk,
                catalog_version=CATALOG_COORDINATE,
                token_present=bool(token),
                result=f"denied:{getattr(exc, 'code', 'invalid_params')}",
            )
            raise

        chash = canonical_hash(capability, device_id, normalized)
        binding = {
            "device_id": device_id,
            "capability": capability,
            "canonical_hash": chash,
        }

        # Soft stop: no interactive token; Sage best-effort with
        # permit-on-unavailable; an explicit deny still blocks.
        if capability in STOP_CAPABILITIES:
            return self._execute_stop(
                device_id, capability, normalized, chash, ctx, adapter, acap
            )

        # Ordinary write: either a one-time interactive token bound to the
        # canonical intent OR a server-verified Mission grant. The grant
        # context is constructed only by nereid_agent.missions.runner from a
        # persisted, authorized Mission; JSON clients cannot supply it because
        # provider context is never built from request bodies.
        grant_id = self._verified_mission_grant(ctx)
        if not token and not grant_id:
            issued = self._confirm.issue_bound(binding)
            self._audit(
                ctx,
                device_id=device_id,
                tool="invoke_device",
                capability=capability,
                canonical_hash=chash,
                risk="write",
                catalog_version=CATALOG_COORDINATE,
                token_present=False,
                result="confirmation_required",
            )
            return {
                "confirmation_required": True,
                "confirm_token": issued,
                "device_id": device_id,
                "capability": capability,
                "canonical_hash": chash,
            }

        if token:
            ok, reason = self._confirm.consume_bound(str(token), binding)
            if not ok:
                code = "token_binding_mismatch" if reason == "mismatch" else "invalid_token"
                self._audit(
                    ctx,
                    device_id=device_id,
                    tool="invoke_device",
                    capability=capability,
                    canonical_hash=chash,
                    risk="write",
                    catalog_version=CATALOG_COORDINATE,
                    token_present=True,
                    result=f"denied:{code}",
                )
                if reason == "mismatch":
                    raise PolicyError(
                        "token_binding_mismatch",
                        "confirmation token is bound to different device/capability/params",
                    )
                raise PolicyError("invalid_token", "invalid or expired confirmation token")
        # Grant path: canonical hash/binding above is still computed and
        # audited; the Sage gate below remains mandatory for ordinary writes.
        authorization_present = bool(token) or bool(grant_id)

        sage_input = self._sage_input(
            device_id=device_id,
            capability=capability,
            risk="write",
            canonical_hash_value=chash,
            normalized=normalized,
            ctx=ctx,
        )
        if self._sage is None:
            self._audit(
                ctx,
                device_id=device_id,
                tool="invoke_device",
                capability=capability,
                canonical_hash=chash,
                risk="write",
                catalog_version=CATALOG_COORDINATE,
                token_present=True,
                result="denied:sage_unconfigured",
            )
            raise PolicyError("sage_unavailable", "Sage gate is not configured; write blocked")
        try:
            verdict = self._sage.evaluate(sage_input)
        except SageUnavailable as exc:
            self._audit(
                ctx,
                device_id=device_id,
                tool="invoke_device",
                capability=capability,
                canonical_hash=chash,
                risk="write",
                catalog_version=CATALOG_COORDINATE,
                token_present=authorization_present,
                result="sage_unavailable",
            )
            raise PolicyError("sage_unavailable", f"sage re-evaluation unavailable: {exc}") from exc
        self._audit(
            ctx,
            device_id=device_id,
            tool="invoke_device",
            capability=capability,
            canonical_hash=chash,
            risk="write",
            catalog_version=CATALOG_COORDINATE,
            decision_id=verdict.decision_id,
            decision_version=verdict.version,
            token_present=authorization_present,
            result=verdict.result,
            error_code=None if verdict.result == "allow" else "sage_denied",
        )
        if verdict.result != "allow":
            raise PolicyError("sage_denied", f"sage denied write ({verdict.result})")

        return self._execute_cap_call(
            device_id, capability, normalized, chash, ctx, adapter, acap,
            token_present=authorization_present,
        )

    @staticmethod
    def _verified_mission_grant(ctx: dict[str, Any]) -> str:
        """Return the grant id only for a server-verified Mission context.

        The marker and ``mission/v1`` version are set exclusively by
        ``nereid_agent.missions.runner.build_mission_context`` after Mission
        validation and persisted authorization checks.
        """
        if ctx.get("mission_grant_verified") is not True:
            return ""
        if str(ctx.get("mission_version", "")) != "mission/v1":
            return ""
        return str(ctx.get("grant_id") or "")

    def _execute_stop(
        self,
        device_id: str,
        capability: str,
        normalized: dict[str, Any],
        chash: str,
        ctx: dict[str, Any],
        adapter: Any,
        acap: Any,
    ) -> Any:
        risk = CAPABILITIES[capability].risk  # "stop" for locomotion.stop
        sage_input = self._sage_input(
            device_id=device_id,
            capability=capability,
            risk=risk,
            canonical_hash_value=chash,
            normalized=normalized,
            ctx=ctx,
        )
        verdict = None
        if self._sage is not None:
            try:
                verdict = self._sage.evaluate(sage_input)
            except SageUnavailable:
                # Permit-on-unavailable for the protective stop; the
                # distinct audit result below records the fail-open gate.
                verdict = None
        if verdict is not None and verdict.result == "deny":
            self._audit(
                ctx,
                device_id=device_id,
                tool="invoke_device",
                capability=capability,
                canonical_hash=chash,
                risk=risk,
                catalog_version=CATALOG_COORDINATE,
                decision_id=verdict.decision_id,
                decision_version=verdict.version,
                token_present=False,
                result="denied:sage_deny_stop",
                error_code="sage_denied",
            )
            raise PolicyError("sage_denied", "Sage explicitly denied the soft stop")

        result = self._execute_cap_call(
            device_id, capability, normalized, chash, ctx, adapter, acap, token_present=False
        )
        if verdict is not None:
            audit_result = verdict.result
            decision = verdict.decision_id
            version = verdict.version
        else:
            audit_result = "sage_unavailable_permit_stop"
            decision, version = "", 0
        # _execute_cap_call already wrote an "ok" audit; append the gate audit
        # so the permit-on-unavailable decision is explicit and queryable.
        self._audit(
            ctx,
            device_id=device_id,
            tool="invoke_device",
            capability=capability,
            canonical_hash=chash,
            risk=risk,
            catalog_version=CATALOG_COORDINATE,
            decision_id=decision,
            decision_version=version,
            token_present=False,
            result=audit_result,
        )
        return result

    def _execute_cap_call(
        self,
        device_id: str,
        capability: str,
        normalized: dict[str, Any],
        chash: str,
        ctx: dict[str, Any],
        adapter: Any,
        acap: Any,
        *,
        token_present: bool,
    ) -> Any:
        rendered = self._registry.render(acap, normalized)
        wire_hash = self._registry.render_wire_hash(rendered)
        raw = self._backend.invoke(
            f"device({device_id}).function({acap.call.function})",
            params=rendered,
            method=acap.call.method,
        )
        mapped = self._registry.map_response(acap, raw)
        wire = {
            "adapter": adapter.name,
            "function": acap.call.function,
            "method": acap.call.method,
            "rendered_sha256": wire_hash,
            "redacted": True,
        }
        self._audit(
            ctx,
            device_id=device_id,
            tool="invoke_device",
            capability=capability,
            canonical_hash=chash,
            risk=CAPABILITIES[capability].risk,
            catalog_version=CATALOG_COORDINATE,
            token_present=token_present,
            result="ok",
            wire_reference=wire,
        )
        if acap.response_map:
            return {"device_id": device_id, "capability": capability, "result": mapped}
        return raw

    # -- legacy raw-command path (unadapted devices) ---------------------
    def _invoke_legacy(
        self,
        device_id: str,
        function: str,
        params: dict[str, Any],
        token: Any,
        ctx: dict[str, Any],
    ) -> Any:
        if not isinstance(params, dict):
            params = {"value": params}
        if not token:
            issued = self._confirm.issue(device_id, function, params.get("value"))
            self._audit(
                ctx,
                device_id=device_id,
                tool="invoke_device",
                risk="write",
                token_present=False,
                result="confirmation_required",
            )
            return {
                "confirmation_required": True,
                "confirm_token": issued,
                "device_id": device_id,
                "function": function,
            }
        pending = self._confirm.confirm(str(token))
        if pending is None:
            raise ValueError("invalid or expired confirmation token")
        if "value" not in params and pending.value is not None:
            params = {**params, "value": pending.value}

        if self._sage is not None:
            sage_input = {
                "plan_id": str(ctx.get("plan_id", "")),
                "run_id": str(ctx.get("run_id", "")),
                "device_id": device_id,
                "function": function,
                "args": params,
                "path": "legacy_raw_command",
            }
            try:
                verdict = self._sage.evaluate(sage_input)
            except Exception as exc:  # noqa: BLE001
                self._audit(
                    ctx,
                    device_id=device_id,
                    tool="invoke_device",
                    risk="write",
                    token_present=True,
                    result="sage_unavailable",
                )
                raise RuntimeError(f"sage re-evaluation unavailable: {exc}") from exc
            self._audit(
                ctx,
                device_id=device_id,
                tool="invoke_device",
                decision_id=verdict.decision_id,
                decision_version=verdict.version,
                risk="write",
                token_present=True,
                result=verdict.result,
            )
            if verdict.result != "allow":
                raise RuntimeError(f"sage denied write device={device_id} ({verdict.result})")

        result = self._backend.invoke(
            f"device({device_id}).function({function})", params=params
        )
        self._audit(
            ctx,
            device_id=device_id,
            tool="invoke_device",
            risk="write",
            token_present=True,
            result="ok",
        )
        return result

    # -- deterministic emergency route -----------------------------------
    def emergency_stop_all(self) -> dict[str, Any]:
        """Trigger the vendor emergency-stop source on every known device.

        Deterministic route only: no token, no Sage, no LLM/Plan path.
        Adapted devices must declare ``emergency_stop`` in their allowlist;
        unadapted devices use the legacy raw ``emergency_stop`` command.
        """
        self._confirm.audit("emergency-stop requested")
        try:
            listing = self._backend.discover("device(*)")
        except Exception as exc:  # noqa: BLE001
            self._confirm.audit(f"emergency-stop discovery failed: {exc}")
            listing = {"results": []}
        device_ids = [
            str(d.get("device_id") or d.get("name") or "")
            for d in (listing.get("results") or [])
            if isinstance(d, dict) and (d.get("device_id") or d.get("name"))
        ]
        if not device_ids:
            device_ids = ["*"]

        stopped: list[str] = []
        for device_id in device_ids:
            try:
                adapter = self._adapter_for(device_id) if device_id != "*" else None
                if adapter is not None:
                    acap = adapter.capabilities.get("emergency_stop")
                    if acap is None:
                        self._confirm.audit_event(
                            device_id=device_id,
                            tool="emergency_stop",
                            capability="emergency_stop",
                            risk="safety",
                            catalog_version=CATALOG_COORDINATE,
                            result="denied:not_declared_by_adapter",
                            error_code="not_declared_by_adapter",
                        )
                        continue
                    rendered = self._registry.render(acap, {})
                    self._backend.invoke(
                        f"device({device_id}).function({acap.call.function})",
                        params=rendered,
                        method=acap.call.method,
                    )
                    wire = {
                        "adapter": adapter.name,
                        "function": acap.call.function,
                        "method": acap.call.method,
                        "rendered_sha256": self._registry.render_wire_hash(rendered),
                        "redacted": True,
                    }
                else:
                    self._backend.invoke(
                        f"device({device_id}).function(emergency_stop)",
                        params={},
                        method="PUT",
                    )
                    wire = {
                        "adapter": "",
                        "function": "emergency_stop",
                        "method": "PUT",
                        "rendered_sha256": self._registry.render_wire_hash({}),
                        "redacted": True,
                    }
                self._confirm.audit_event(
                    device_id=device_id,
                    tool="emergency_stop",
                    capability="emergency_stop",
                    risk="safety",
                    catalog_version=CATALOG_COORDINATE,
                    token_present=False,
                    result="ok",
                    wire_reference=wire,
                )
                stopped.append(device_id)
            except Exception as exc:  # noqa: BLE001 - best effort per device
                self._confirm.audit_event(
                    device_id=device_id,
                    tool="emergency_stop",
                    capability="emergency_stop",
                    risk="safety",
                    catalog_version=CATALOG_COORDINATE,
                    result=f"failed:{exc}",
                    error_code="emergency_stop_failed",
                )
        return {"state": "stopped", "devices": stopped}


def default_backend() -> DcBackend:
    """Import device-connect-agent-tools lazily, at service startup."""
    from device_connect_agent_tools import connect, disconnect, discover, invoke

    connect()
    return _ModuleBackend(discover, invoke)


class _ModuleBackend:
    def __init__(self, discover_fn, invoke_fn) -> None:  # type: ignore[no-untyped-def]
        self._discover = discover_fn
        self._invoke = invoke_fn

    def discover(self, selector: str, **kwargs: Any) -> dict[str, Any]:
        return self._discover(selector, **kwargs)

    def invoke(self, selector: str, params: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        return self._invoke(selector, params=params, **kwargs)
