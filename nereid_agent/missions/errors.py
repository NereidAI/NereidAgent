# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Typed errors for durable Mission intake, delivery and execution.

Every error carries a stable machine-readable ``code`` and the HTTP status
the framework-agnostic delivery handler should map it to. The EdgeX/FastAPI
route layer only translates these; all decisions live in the package.
"""
from __future__ import annotations


class MissionError(Exception):
    """Base class for Mission/delivery slice errors."""

    code: str = "mission_error"
    http_status: int = 400

    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message or self.__class__.__doc__ or self.code)
        if code:
            self.code = code
        if http_status is not None:
            self.http_status = http_status


class MigrationError(MissionError):
    """Database migration state is missing, unknown or newer than this build."""

    code = "migration_error"
    http_status = 503


class UnknownDatabaseVersion(MigrationError):
    """The database records a schema version this build does not know."""

    code = "unknown_database_version"


class MissionValidationError(MissionError):
    """A Mission package violates mission-v1 or the Agent boundary rules."""

    code = "invalid_mission"
    http_status = 422


class DeliveryValidationError(MissionError):
    """A nereid.delivery/v1 envelope is malformed, expired or unsupported."""

    code = "invalid_delivery_envelope"
    http_status = 400


class DeliveryAuthError(MissionError):
    """Transport authentication failed (missing/invalid edge bearer)."""

    code = "unauthorized"
    http_status = 401


class DeliveryScopeError(MissionError):
    """The authenticated scope does not match the operation."""

    code = "forbidden_scope"
    http_status = 403


class IdempotencyConflict(MissionError):
    """Same message/idempotency key reused with a different payload hash."""

    code = "idempotency_conflict"
    http_status = 409


class MissionNotFound(MissionError):
    """No stored Mission matches the requested id."""

    code = "mission_not_found"
    http_status = 404


class MissionStateError(MissionError):
    """The requested transition is invalid for the Mission's state."""

    code = "invalid_mission_state"
    http_status = 409
