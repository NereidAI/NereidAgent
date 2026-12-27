# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Canonical SI parameter normalization and deterministic hashing.

The token / Sage / audit boundary binds the *standard* intent::

    canonical_hash = sha256_hex(canonical_json({
        "capability": "<id>",
        "device_id": "<id>",
        "params": <normalized SI params>,
    }))

The serializer implements the Pilot-published canonical encoding
``nereid-canonical-json/v1`` (see
``NereidPilot/contracts/capabilities/vectors/canonical-hash.json``):
object keys sorted by Unicode code point, compact separators, finite
JSON numbers only, integral doubles rendered without a ``.0`` suffix,
and strings emitted as UTF-8. That profile is a strict subset of RFC
8785 (JCS) for the JSON types and parameter value range used by the
capability catalogue; the shared Pilot vectors are the conformance
authority, not a claim of full RFC 8785/IEEE-754 edge coverage.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from .catalog import CAPABILITIES, MISSING, ParamSpec


class CanonicalError(ValueError):
    """Canonical parameters violate the capability schema."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def wrap_angle(theta: float) -> float:
    """Normalize an angle in radians to the half-open interval (-pi, pi]."""
    wrapped = (theta - math.pi) % (2.0 * math.pi) - math.pi
    # The modulo form yields [-pi, pi); canonical contract is (-pi, pi].
    if wrapped == -math.pi:
        return math.pi
    return wrapped


def _check_type(spec: ParamSpec, value: Any) -> Any:
    t = spec.type
    if t == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise CanonicalError(
                "invalid_type", f"param {spec.name!r} must be a number"
            )
        value = float(value)
        if not math.isfinite(value):
            raise CanonicalError(
                "non_finite", f"param {spec.name!r} must be finite"
            )
    elif t == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise CanonicalError(
                "invalid_type", f"param {spec.name!r} must be an integer"
            )
    elif t == "string":
        if not isinstance(value, str):
            raise CanonicalError(
                "invalid_type", f"param {spec.name!r} must be a string"
            )
    elif t == "boolean":
        if not isinstance(value, bool):
            raise CanonicalError(
                "invalid_type", f"param {spec.name!r} must be a boolean"
            )
    return value


def normalize_params(capability: str, params: dict[str, Any] | None) -> dict[str, Any]:
    """Validate input against the catalog and return normalized SI params.

    Unknown parameters are rejected (``additionalProperties: false``).
    Defaults are filled; ``theta_rad`` is wrapped to ``(-pi, pi]``.
    """
    spec = CAPABILITIES.get(capability)
    if spec is None:
        raise CanonicalError("unknown_capability", f"unknown capability {capability!r}")
    if spec.risk == "safety":
        # emergency_stop is discovery/audit-only and never enters the
        # canonical-call/token/hash path (vector CH-10). The deterministic
        # emergency route renders its adapter mapping without this function.
        raise CanonicalError(
            "not_callable",
            f"{capability!r} is safety-only and cannot be called as a capability",
        )
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise CanonicalError("invalid_params", "args must be an object")

    by_name = {p.name: p for p in spec.params}
    for key in params:
        if key not in by_name:
            raise CanonicalError(
                "unknown_parameter",
                f"unknown parameter {key!r} for {capability!r}",
            )

    normalized: dict[str, Any] = {}
    for pspec in spec.params:
        if pspec.name in params:
            value = _check_type(pspec, params[pspec.name])
        elif pspec.default is not MISSING:
            value = pspec.default
        elif pspec.required:
            raise CanonicalError(
                "missing_parameter",
                f"missing required parameter {pspec.name!r} for {capability!r}",
            )
        else:
            continue

        if pspec.enum is not None and value not in pspec.enum:
            raise CanonicalError(
                "invalid_enum",
                f"param {pspec.name!r}={value!r} not in {list(pspec.enum)}",
            )
        if pspec.min is not None and value < pspec.min:
            raise CanonicalError(
                "out_of_range",
                f"param {pspec.name!r}={value!r} < min {pspec.min}",
            )
        if pspec.max is not None and value > pspec.max:
            raise CanonicalError(
                "out_of_range",
                f"param {pspec.name!r}={value!r} > max {pspec.max}",
            )
        if pspec.name == "theta_rad" and isinstance(value, float):
            value = wrap_angle(value)
        normalized[pspec.name] = value
    return normalized


def _encode_number(value: int | float) -> str:
    """Serialize a finite JSON number per nereid-canonical-json/v1.

    Integral doubles render as integers (``0.0`` -> ``0``, matching the
    published vector canonical strings); ``-0.0`` collapses to ``0``.
    Other floats use Python's shortest round-trip ``repr``; capability
    parameters stay inside bounded SI ranges where that matches the
    ECMAScript/JCS shortest form exercised by the Pilot vectors.
    """
    if isinstance(value, bool):  # defensive: booleans are handled by caller
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    number = float(value)
    if not math.isfinite(number):
        raise CanonicalError("non_finite", "canonical numbers must be finite")
    if number == 0:
        return "0"
    if number.is_integer() and abs(number) < 1e21:
        return str(int(number))
    return repr(number)


def _encode(node: Any) -> str:
    if node is None:
        return "null"
    if node is True:
        return "true"
    if node is False:
        return "false"
    if isinstance(node, (int, float)):
        return _encode_number(node)
    if isinstance(node, str):
        return json.dumps(node, ensure_ascii=False)
    if isinstance(node, (list, tuple)):
        return "[" + ",".join(_encode(item) for item in node) + "]"
    if isinstance(node, dict):
        # JSON object keys are strings; sorting by Python code-point order
        # equals Unicode code-point sorting for the catalog key alphabet.
        keys = sorted(node)
        return "{" + ",".join(f"{json.dumps(str(k), ensure_ascii=False)}:{_encode(node[k])}" for k in keys) + "}"
    raise CanonicalError("unserializable", f"cannot canonicalize {type(node).__name__}")


def canonical_json(obj: Any) -> str:
    """Deterministic compact canonical JSON for supported JSON types."""
    return _encode(obj)


def canonical_hash(capability: str, device_id: str, params: dict[str, Any]) -> str:
    """SHA-256 hex of the canonical intent object."""
    intent = {
        "capability": capability,
        "device_id": device_id,
        "params": params,
    }
    return hashlib.sha256(canonical_json(intent).encode("utf-8")).hexdigest()
