# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Adapter registry: device matching, parameter narrowing and rendering."""
from __future__ import annotations

import hashlib
import re
from typing import Any

from .adapter import AdapterCap, DeviceAdapter
from .canonical import normalize_params

_PLACEHOLDER_FULL = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_PLACEHOLDER_ANY = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

#: Sentinel dropped from rendered payloads when an optional parameter is absent.
OMIT = object()


class PolicyError(Exception):
    """Structured capability/security policy rejection.

    ``code`` is stable for tests and audit events; ``status`` hints at the
    HTTP mapping (the route layer currently surfaces errors as 422/502).
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class CapabilityRegistry:
    def __init__(self, adapters: list[DeviceAdapter]) -> None:
        self._adapters = list(adapters)

    @property
    def adapters(self) -> list[DeviceAdapter]:
        return list(self._adapters)

    def adapter_for_device(self, device: dict[str, Any]) -> DeviceAdapter | None:
        """Return the unique adapter matching this EdgeX device record.

        Match rule: exact ``profileName`` plus every adapter label present
        in the device labels. More than one match is a configuration error.
        """
        profile = str(device.get("profileName") or device.get("profile") or "")
        labels = {str(x) for x in (device.get("labels") or [])}
        matches: list[DeviceAdapter] = []
        for adapter in self._adapters:
            if adapter.profile != profile:
                continue
            if adapter.labels and not set(adapter.labels).issubset(labels):
                continue
            matches.append(adapter)
        if len(matches) > 1:
            names = ", ".join(a.name for a in matches)
            raise PolicyError(
                "adapter_match_conflict",
                f"device {device.get('device_id') or device.get('name')!r} "
                f"matches multiple adapters: {names}",
            )
        return matches[0] if matches else None

    # -- validation ------------------------------------------------------
    @staticmethod
    def validate(acap: AdapterCap, params: dict[str, Any]) -> dict[str, Any]:
        """Canonical normalization plus adapter-specific narrowing."""
        normalized = normalize_params(acap.id, params)
        for pname, rule in acap.param_rules.items():
            if pname not in normalized:
                continue
            value = normalized[pname]
            if rule.get("supported") is False:
                # Unsupported canonical parameter is acceptable only at its
                # canonical default (e.g. differential drive and vy_mps=0).
                from .catalog import CAPABILITIES, MISSING

                default = next(
                    (p.default for p in CAPABILITIES[acap.id].params if p.name == pname),
                    MISSING,
                )
                if value != default:
                    raise PolicyError(
                        "parameter_not_supported",
                        f"{acap.id}: parameter {pname} is not supported by this adapter",
                    )
            if "enum" in rule and value not in rule["enum"]:
                raise PolicyError(
                    "invalid_enum",
                    f"{acap.id}: {pname}={value!r} not narrowed to {rule['enum']}",
                )
            if "min" in rule and value < rule["min"]:
                raise PolicyError(
                    "out_of_range", f"{acap.id}: {pname}={value!r} < adapter min {rule['min']}"
                )
            if "max" in rule and value > rule["max"]:
                raise PolicyError(
                    "out_of_range", f"{acap.id}: {pname}={value!r} > adapter max {rule['max']}"
                )
        return normalized

    # -- rendering -------------------------------------------------------
    @staticmethod
    def render(acap: AdapterCap, params: dict[str, Any]) -> Any:
        if acap.call.payload is None:
            return None
        return render_template(acap.call.payload, params)

    @staticmethod
    def render_wire_hash(rendered: Any) -> str:
        """Hash of the rendered vendor body; empty-string hash for no body."""
        if rendered is None:
            return hashlib.sha256(b"").hexdigest()
        from .canonical import canonical_json

        return hashlib.sha256(canonical_json(rendered).encode("utf-8")).hexdigest()

    @staticmethod
    def map_response(acap: AdapterCap, raw: Any) -> dict[str, Any]:
        if not acap.response_map:
            return raw if isinstance(raw, dict) else {"value": raw}
        return {
            canonical_field: _dotted_get(raw, path)
            for canonical_field, path in acap.response_map.items()
        }


def _dotted_get(obj: Any, path: str) -> Any:
    current = obj
    for part in path.split("."):
        if isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
        elif isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return current


def _apply_transform(value: Any, node: dict[str, Any]) -> Any:
    if "enum_map" in node:
        mapping = node["enum_map"]
        if value in mapping:
            return mapping[value]
        if str(value) in mapping:
            return mapping[str(value)]
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "scale" in node:
            value = value * float(node["scale"])
        if "offset" in node:
            value = value + float(node["offset"])
    return value


def render_template(node: Any, params: dict[str, Any]) -> Any:
    """Render a declarative payload template against normalized params."""
    if isinstance(node, dict):
        if "value" in node and any(k in node for k in ("scale", "offset", "enum_map")):
            rendered = render_template(node["value"], params)
            if rendered is OMIT:
                return OMIT
            return _apply_transform(rendered, node)
        result: dict[str, Any] = {}
        for key, value in node.items():
            rendered = render_template(value, params)
            if rendered is OMIT:
                continue
            result[key] = rendered
        return result
    if isinstance(node, list):
        out = []
        for value in node:
            rendered = render_template(value, params)
            if rendered is not OMIT:
                out.append(rendered)
        return out
    if isinstance(node, str):
        full = _PLACEHOLDER_FULL.match(node)
        if full:
            name = full.group(1)
            return params[name] if name in params else OMIT

        def _sub(match: re.Match[str]) -> str:
            name = match.group(1)
            return str(params[name]) if name in params else ""

        return _PLACEHOLDER_ANY.sub(_sub, node)
    return node
