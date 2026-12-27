# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Durable Mission intake, SQLite store/state machine and delivery v1.

This package is the second coherent local slice for NereidAgent. It deliberately
does NOT include the durable outgoing event/audit outbox replay, artifact
spool/chunk upload, Link/Edge network transport or real-robot verification;
those remain later slices.
"""
from __future__ import annotations

from .auth import (
    EdgeTokenAuthenticator,
    TestAuthenticator,
    TransportContext,
)
from .delivery import (
    OPERATION_SCOPES,
    DeliveryHandler,
    DeliveryResponse,
    envelope_payload_hash,
    validate_envelope,
)
from .control import MissionControl
from .errors import (
    DeliveryAuthError,
    DeliveryValidationError,
    IdempotencyConflict,
    MigrationError,
    MissionError,
    MissionNotFound,
    MissionStateError,
    MissionValidationError,
    UnknownDatabaseVersion,
)
from .runner import MissionRunner, ProviderStepExecutor, build_mission_context
from .service import MissionService
from .store import MissionStore
from .validator import (
    DEFAULT_MAX_CAPABILITY_CALLS,
    canonical_mission_bytes,
    mission_hash,
    validate_mission,
)

__all__ = [
    "DEFAULT_MAX_CAPABILITY_CALLS",
    "OPERATION_SCOPES",
    "DeliveryAuthError",
    "DeliveryHandler",
    "DeliveryResponse",
    "DeliveryValidationError",
    "EdgeTokenAuthenticator",
    "IdempotencyConflict",
    "MigrationError",
    "MissionControl",
    "MissionError",
    "MissionNotFound",
    "MissionRunner",
    "MissionService",
    "MissionStateError",
    "MissionStore",
    "MissionValidationError",
    "ProviderStepExecutor",
    "TestAuthenticator",
    "TransportContext",
    "UnknownDatabaseVersion",
    "build_mission_context",
    "canonical_mission_bytes",
    "envelope_payload_hash",
    "mission_hash",
    "validate_envelope",
    "validate_mission",
]
