# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Declarative brand adapter files (``nereidagent.capabilities/v1``).

An adapter maps one EdgeX profile (exact ``profileName`` match, optional
labels that must all be present) to the standard capability catalogue.

Allowed mapping primitives in v1 (no expressions / no code):

- parameter narrowing: ``type`` / ``required`` / ``default`` / ``min`` /
  ``max`` / ``enum`` / ``unit`` / ``supported: false``;
- ``${param}`` placeholders in the payload template;
- ``scale`` / ``offset`` numeric transforms and ``enum_map``;
- simple dotted response field paths;
- one capability = one synchronous backend call.

Any schema error raises :class:`AdapterConfigError` so startup fails fast.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .catalog import CAPABILITIES, MISSING

ADAPTER_VERSION = "nereidagent.capabilities/v1"
_ALLOWED_PARAM_KEYS = {
    "type",
    "required",
    "default",
    "min",
    "max",
    "enum",
    "unit",
    "supported",
}
_ALLOWED_TRANSFORM_KEYS = {"value", "scale", "offset", "enum_map"}


class AdapterConfigError(ValueError):
    """An adapter file is invalid or two adapters overlap."""


@dataclass(frozen=True)
class CallSpec:
    function: str
    method: str  # GET | PUT
    payload: Any = None


@dataclass(frozen=True)
class AdapterCap:
    id: str
    risk: str
    call: CallSpec
    response_map: dict[str, str] = field(default_factory=dict)
    #: Narrowing rules keyed by canonical parameter name.
    param_rules: dict[str, dict[str, Any]] = field(default_factory=dict)
    source: str = ""


@dataclass(frozen=True)
class DeviceAdapter:
    name: str
    path: str
    profile: str
    labels: tuple[str, ...]
    capabilities: dict[str, AdapterCap]


def _require(cond: bool, message: str) -> None:
    if not cond:
        raise AdapterConfigError(message)


def _validate_placeholders(node: Any, param_names: set[str], where: str) -> None:
    if isinstance(node, dict):
        # A transform node wraps the placeholder under "value".
        if "value" in node and any(k in node for k in ("scale", "offset", "enum_map")):
            extra = set(node) - _ALLOWED_TRANSFORM_KEYS
            _require(not extra, f"{where}: unknown transform keys {sorted(extra)}")
            _validate_placeholders(node["value"], param_names, where)
            for key in ("scale", "offset"):
                if key in node:
                    _require(
                        isinstance(node[key], (int, float)) and not isinstance(node[key], bool),
                        f"{where}: {key} must be numeric",
                    )
            if "enum_map" in node:
                _require(isinstance(node["enum_map"], dict), f"{where}: enum_map must be a map")
            return
        for key, value in node.items():
            _validate_placeholders(value, param_names, f"{where}.{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            _validate_placeholders(value, param_names, f"{where}[{i}]")
    elif isinstance(node, str):
        import re

        for name in re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", node):
            _require(
                name in param_names,
                f"{where}: placeholder ${{{name}}} is not a declared canonical parameter",
            )


def _load_capability(cid: str, raw: Any, source: str) -> AdapterCap:
    where = f"{source}: capability {cid!r}"
    _require(cid in CAPABILITIES, f"{where}: unknown capability id (not in robot-capabilities/v1)")
    spec = CAPABILITIES[cid]
    _require(isinstance(raw, dict), f"{where}: must be a mapping")

    risk = raw.get("risk")
    _require(risk == spec.risk, f"{where}: risk must be {spec.risk!r}, got {risk!r}")

    call_raw = raw.get("call")
    _require(isinstance(call_raw, dict), f"{where}: missing 'call' mapping")
    function = call_raw.get("function")
    _require(isinstance(function, str) and function, f"{where}: call.function is required")
    method = str(call_raw.get("method") or ("GET" if spec.risk == "read" else "PUT")).upper()
    _require(method in ("GET", "PUT"), f"{where}: call.method must be GET or PUT")
    payload = call_raw.get("payload")
    if method == "GET":
        _require(payload is None, f"{where}: GET calls must not define a payload")

    response_raw = raw.get("response") or {}
    _require(isinstance(response_raw, dict), f"{where}: response must be a mapping")
    response_map = {str(k): str(v) for k, v in response_raw.items()}

    param_rules: dict[str, dict[str, Any]] = {}
    params_raw = raw.get("params") or {}
    _require(isinstance(params_raw, dict), f"{where}: params must be a mapping")
    catalog_params = {p.name: p for p in spec.params}
    for pname, rule in params_raw.items():
        pwhere = f"{where}.params.{pname}"
        _require(pname in catalog_params, f"{pwhere}: not a canonical parameter of {cid}")
        _require(isinstance(rule, dict), f"{pwhere}: rule must be a mapping")
        unknown = set(rule) - _ALLOWED_PARAM_KEYS
        _require(not unknown, f"{pwhere}: unsupported keys {sorted(unknown)}")
        cspec = catalog_params[pname]
        if "type" in rule:
            _require(rule["type"] == cspec.type, f"{pwhere}: type must be {cspec.type!r}")
        if "required" in rule:
            _require(
                bool(rule["required"]) == cspec.required,
                f"{pwhere}: required must match the canonical catalog ({cspec.required})",
            )
        if "default" in rule and cspec.default is not MISSING:
            _require(
                rule["default"] == cspec.default,
                f"{pwhere}: default must match the canonical catalog ({cspec.default!r})",
            )
        if "min" in rule and cspec.min is not None:
            _require(
                float(rule["min"]) >= cspec.min,
                f"{pwhere}: adapter min may only narrow (>= {cspec.min})",
            )
        if "max" in rule and cspec.max is not None:
            _require(
                float(rule["max"]) <= cspec.max,
                f"{pwhere}: adapter max may only narrow (<= {cspec.max})",
            )
        if "enum" in rule and cspec.enum is not None:
            _require(
                set(rule["enum"]).issubset(set(cspec.enum)),
                f"{pwhere}: adapter enum must be a subset of the canonical enum",
            )
        param_rules[pname] = rule

    param_names = set(catalog_params)
    if payload is not None:
        _validate_placeholders(payload, param_names, f"{where}.call.payload")

    return AdapterCap(
        id=cid,
        risk=risk,
        call=CallSpec(function=function, method=method, payload=payload),
        response_map=response_map,
        param_rules=param_rules,
        source=source,
    )


def load_adapter_file(path: str | Path) -> DeviceAdapter:
    """Load and strictly validate one adapter YAML file."""
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise AdapterConfigError(f"{path}: invalid YAML: {exc}") from exc
    except OSError as exc:
        raise AdapterConfigError(f"{path}: cannot read adapter: {exc}") from exc

    source = path.name
    _require(isinstance(raw, dict), f"{source}: top-level document must be a mapping")
    _require(
        raw.get("version") == ADAPTER_VERSION,
        f"{source}: version must be {ADAPTER_VERSION!r}",
    )
    match = raw.get("match")
    _require(isinstance(match, dict), f"{source}: missing 'match' mapping")
    profile = match.get("profile")
    _require(isinstance(profile, str) and profile, f"{source}: match.profile is required (exact)")
    labels_raw = match.get("labels") or []
    _require(isinstance(labels_raw, list), f"{source}: match.labels must be a list")
    labels = tuple(str(x) for x in labels_raw)

    caps_raw = raw.get("capabilities")
    _require(isinstance(caps_raw, dict) and caps_raw, f"{source}: capabilities must be a non-empty mapping")
    capabilities = {
        cid: _load_capability(cid, craw, source) for cid, craw in caps_raw.items()
    }
    return DeviceAdapter(
        name=source,
        path=str(path),
        profile=profile,
        labels=labels,
        capabilities=capabilities,
    )


def load_registry(directory: str | Path) -> "CapabilityRegistry":  # noqa: F821
    """Load every top-level ``*.yaml``/``*.yml`` adapter in ``directory``.

    A missing directory yields an empty registry (legacy raw-command
    mode). Malformed files or two adapters with the same exact profile
    raise :class:`AdapterConfigError` (fail fast).
    """
    from .registry import CapabilityRegistry

    directory = Path(directory)
    if not directory.exists():
        return CapabilityRegistry([])
    files = sorted(list(directory.glob("*.yaml")) + list(directory.glob("*.yml")))
    adapters = [load_adapter_file(f) for f in files]

    seen_profiles: dict[str, str] = {}
    for adapter in adapters:
        if adapter.profile in seen_profiles:
            raise AdapterConfigError(
                f"duplicate adapter for profile {adapter.profile!r}: "
                f"{seen_profiles[adapter.profile]} and {adapter.name}"
            )
        seen_profiles[adapter.profile] = adapter.name
    return CapabilityRegistry(adapters)
