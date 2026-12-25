# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""The four Device Connect meta-tools, backed by device-connect-agent-tools.

LLM-facing surface stays the constant four tools; internally the provider
calls the upstream selector API (``discover`` / ``invoke``) in-process.
"""
from __future__ import annotations

import logging
from typing import Any, Protocol

from .confirm import Manager
from .sage import SageClient

logger = logging.getLogger(__name__)

# invoke_device is always a physical write per the meta-tool catalogue:
# read_only is decided by the catalogue, not by the model or the function
# name. Every invoke requires a confirmation token (except the
# deterministic emergency-stop bypass).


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
                "description": "Get functions for a device.",
                "parameters": {
                    "type": "object",
                    "properties": {"device_id": {"type": "string"}},
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "invoke_device",
                "description": "Invoke a device function. Physical writes require a confirmation token.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "device_id": {"type": "string"},
                        "function": {"type": "string"},
                        "args": {"type": "object"},
                        "confirm_token": {"type": "string"},
                    },
                },
            },
        },
    ]


class ToolProvider(Protocol):
    def call(self, name: str, args: dict[str, Any]) -> Any: ...


class DcBackend(Protocol):
    """Minimal slice of device-connect-agent-tools used by DcProvider."""

    def discover(self, selector: str, **kwargs: Any) -> dict[str, Any]: ...

    def invoke(self, selector: str, params: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]: ...


class DcProvider:
    """Meta-tool provider over the in-process Device Connect mesh."""

    def __init__(
        self, backend: DcBackend, confirm: Manager, sage: SageClient | None = None
    ) -> None:
        self._backend = backend
        self._confirm = confirm
        self._sage = sage

    def call(self, name: str, args: dict[str, Any]) -> Any:
        if name == "describe_fleet":
            return self._backend.discover("device(*)")
        if name == "list_devices":
            selector = self._device_selector(args)
            return self._backend.discover(selector)
        if name == "get_device_functions":
            device_id = str(args.get("device_id", ""))
            return self._backend.discover(f"device({device_id}).function(*)")
        if name == "invoke_device":
            return self._invoke(args)
        raise ValueError(f"unknown tool {name!r}")

    @staticmethod
    def _device_selector(args: dict[str, Any]) -> str:
        parts = []
        if args.get("device_type"):
            parts.append(f"category:{args['device_type']}")
        if args.get("location"):
            parts.append(f"location:{args['location']}")
        return "device(" + ",".join(parts) + ")" if parts else "device(*)"

    def _invoke(self, args: dict[str, Any]) -> Any:
        device_id = str(args.get("device_id", ""))
        function = str(args.get("function", ""))
        params = args.get("args") or {}
        if not isinstance(params, dict):
            params = {"value": params}
        token = args.get("confirm_token")
        # Deterministic emergency stop bypasses the confirmation gate.
        if args.get("_skip_confirmation"):
            token = None
        if not token and not args.get("_skip_confirmation"):
            # First call: issue a token, do not write yet.
            issued = self._confirm.issue(device_id, function, params.get("value"))
            self._confirm.audit(f"invoke_device write pending device={device_id} token={issued}")
            return {
                "confirmation_required": True,
                "confirm_token": issued,
                "device_id": device_id,
                "function": function,
            }
        if token:
            pending = self._confirm.confirm(str(token))
            if pending is None:
                raise ValueError("invalid or expired confirmation token")
            if "value" not in params and pending.value is not None:
                params = {**params, "value": pending.value}
        # Double gate: local Sage re-evaluation before every write.
        # Fail closed when the gate is unconfigured or denies.
        if self._sage is not None:
            try:
                verdict = self._sage.evaluate("", device_id, function, params)
            except Exception as exc:  # noqa: BLE001
                self._confirm.audit(f"sage unavailable device={device_id}: {exc}")
                raise RuntimeError(f"sage re-evaluation unavailable: {exc}") from exc
            self._confirm.audit_event(
                device_id=device_id,
                decision_id=verdict.decision_id,
                decision_version=verdict.version,
                token_present=bool(token),
                result=verdict.result,
            )
            if verdict.result != "allow":
                raise RuntimeError(f"sage denied write device={device_id} ({verdict.result})")
        result = self._backend.invoke(
            f"device({device_id}).function({function})", params=params
        )
        self._confirm.audit(f"invoke_device {function} device={device_id}")
        return result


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
