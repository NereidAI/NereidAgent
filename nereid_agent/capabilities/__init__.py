# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Declarative robot capability layer (experimental).

Two-layer model:

1. EdgeX/Device Connect profiles provide *syntax* (command names, types).
2. This package provides the semantic layer: the Pilot-owned standard
   capability catalogue (``robot-capabilities/v1``), canonical SI
   parameter validation/hashing, and local brand adapters
   (``nereidagent.capabilities/v1``) that map canonical capabilities to
   concrete backend commands and payloads.

The wire contract (tool catalogue, Plan schema, capability id/version) is
owned by NereidPilot; the adapter file format is Agent-local deployment
configuration.
"""
from .adapter import (
    AdapterConfigError,
    AdapterCap,
    DeviceAdapter,
    load_adapter_file,
    load_registry,
)
from .catalog import (
    CATALOG_ID,
    CATALOG_VERSION,
    CATALOG_COORDINATE,
    CAPABILITIES,
    READ_CAPABILITIES,
    SAFETY_CAPABILITIES,
    STOP_CAPABILITIES,
    WRITE_CAPABILITIES,
    CapabilitySpec,
    ParamSpec,
)
from .canonical import CanonicalError, canonical_hash, normalize_params
from .registry import CapabilityRegistry, PolicyError, render_template

__all__ = [
    "AdapterConfigError",
    "AdapterCap",
    "CATALOG_ID",
    "CATALOG_VERSION",
    "CATALOG_COORDINATE",
    "CAPABILITIES",
    "CanonicalError",
    "CapabilityRegistry",
    "CapabilitySpec",
    "DeviceAdapter",
    "load_adapter_file",
    "load_registry",
    "ParamSpec",
    "PolicyError",
    "READ_CAPABILITIES",
    "render_template",
    "SAFETY_CAPABILITIES",
    "STOP_CAPABILITIES",
    "WRITE_CAPABILITIES",
    "canonical_hash",
    "normalize_params",
]
