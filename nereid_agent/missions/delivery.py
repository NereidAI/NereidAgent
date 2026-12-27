# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Framework-agnostic ``nereid.delivery/v1`` intake handler.

Validates the tightened Pilot delivery contract (operation-specific scopes
``agent.plan.invoke`` / ``agent.mission.invoke`` / ``agent.event.write`` /
``artifact.write``), enforces transport authentication, persists idempotency
metadata and dispatches:

* ``agent.mission`` - direct Mission object only (a nested ``mission`` or
  ``plan`` wrapper is rejected);
* ``agent.plan``    - direct Plan object, plus the documented legacy nested
  ``{"plan": {...}}`` compatibility wrapper that emits the
  ``legacy_plan_wrapper`` audit marker;
* ``agent.event`` / ``artifact.upload`` - authenticated and scope-checked but
  kept at HTTP 501 until the Link/Edge ingestion contracts land; the Agent's
  outgoing outbox/artifact spool is a separate direction.

The EdgeX/FastAPI layer in ``main.py`` is a thin transport adapter around
:meth:`DeliveryHandler.handle`.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from ..capabilities.canonical import canonical_json
from ..capabilities.catalog import CATALOG_COORDINATE
from ..plan import PlanError, validate_plan
from .auth import Authenticator, EdgeTokenAuthenticator, TransportContext
from .errors import (
    DeliveryValidationError,
    IdempotencyConflict,
    MissionError,
)
from .service import MissionService
from .validator import parse_timestamp

DELIVERY_VERSION = "nereid.delivery/v1"

#: Normative operation -> exact auth.scope (tightened Pilot contract).
OPERATION_SCOPES: dict[str, str] = {
    "agent.plan": "agent.plan.invoke",
    "agent.mission": "agent.mission.invoke",
    "agent.event": "agent.event.write",
    "artifact.upload": "artifact.write",
}

_REQUIRED_FIELDS = (
    "delivery_version",
    "message_id",
    "idempotency_key",
    "issued_at",
    "expires_at",
    "tenant_id",
    "gateway_id",
    "device_id",
    "operation",
    "correlation",
    "payload_type",
    "payload_version",
    "payload",
    "auth",
)


@dataclass
class DeliveryResponse:
    status_code: int
    body: dict[str, Any] = field(default_factory=dict)


def envelope_payload_hash(envelope: dict[str, Any]) -> str:
    """sha256 of the canonical JSON of the complete accepted envelope."""
    return hashlib.sha256(canonical_json(envelope).encode("utf-8")).hexdigest()


def validate_envelope(
    raw: Any,
    *,
    now: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """Validate envelope shape, timestamps and operation-specific metadata.

    Transport auth and scope equality are handled by the handler because
    they need the request principal; this function covers the document.
    """
    current = now or (lambda: datetime.now(timezone.utc))
    if not isinstance(raw, dict):
        raise DeliveryValidationError("delivery body must be a JSON object")

    missing = [key for key in _REQUIRED_FIELDS if key not in raw]
    if missing:
        raise DeliveryValidationError(
            f"delivery envelope missing required fields: {', '.join(missing)}"
        )

    if raw["delivery_version"] != DELIVERY_VERSION:
        raise DeliveryValidationError(
            f"delivery_version must be const {DELIVERY_VERSION!r}"
        )
    for key in ("message_id", "idempotency_key", "tenant_id", "gateway_id", "device_id"):
        if not isinstance(raw[key], str) or not raw[key]:
            raise DeliveryValidationError(f"{key} must be a non-empty string")

    issued_at = parse_timestamp(raw["issued_at"], "issued_at")
    expires_at = parse_timestamp(raw["expires_at"], "expires_at")
    if expires_at <= issued_at:
        raise DeliveryValidationError("expires_at must be later than issued_at")
    if current() >= expires_at:
        raise DeliveryValidationError(
            "delivery envelope has expired", code="delivery_expired"
        )

    operation = raw["operation"]
    if operation not in OPERATION_SCOPES:
        raise DeliveryValidationError(
            f"operation {operation!r} unsupported; expected one of "
            f"{', '.join(OPERATION_SCOPES)}"
        )

    correlation = raw["correlation"]
    if not isinstance(correlation, dict):
        raise DeliveryValidationError("correlation must be an object")

    if not isinstance(raw["payload_type"], str) or not raw["payload_type"]:
        raise DeliveryValidationError("payload_type must be a non-empty string")
    version = raw["payload_version"]
    if not isinstance(version, str) or len(version.split(".")) != 3 or not all(
        part.isdigit() for part in version.split(".")
    ):
        raise DeliveryValidationError("payload_version must match MAJOR.MINOR.PATCH")

    payload = raw["payload"]
    if not isinstance(payload, dict):
        raise DeliveryValidationError("payload must be an object")

    auth = raw["auth"]
    if not isinstance(auth, dict):
        raise DeliveryValidationError("auth must be an object")
    if auth.get("mode") != "link_machine_bearer":
        raise DeliveryValidationError("auth.mode must be const 'link_machine_bearer'")
    if not isinstance(auth.get("scope"), str) or not auth["scope"]:
        raise DeliveryValidationError("auth.scope must be a non-empty string")
    if not isinstance(auth.get("cloud_decision_ref"), str):
        raise DeliveryValidationError("auth.cloud_decision_ref must be a string")

    # Operation-specific payload type and scope (normative exact match).
    expected_scope = OPERATION_SCOPES[operation]
    if auth["scope"] != expected_scope:
        raise DeliveryValidationError(
            f"auth.scope {auth['scope']!r} does not match operation {operation!r}; "
            f"expected {expected_scope!r}",
            code="forbidden_scope",
            http_status=403,
        )

    expected_payload_type = {
        "agent.mission": "agent.mission/v1",
        "agent.plan": "agent.plan/v1",
    }.get(operation)
    if expected_payload_type and raw["payload_type"] != expected_payload_type:
        raise DeliveryValidationError(
            f"payload_type for {operation} must be {expected_payload_type!r}, "
            f"got {raw['payload_type']!r}"
        )

    return raw


class DeliveryHandler:
    def __init__(
        self,
        service: MissionService,
        *,
        authenticator: Authenticator | None = None,
        confirm: Any = None,
        plan_executor: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.service = service
        self.store = service.store
        self.authenticator = authenticator or EdgeTokenAuthenticator.from_env()
        self.confirm = confirm
        self.plan_executor = plan_executor
        self._now = now

    # -- main entry -------------------------------------------------------
    def handle(
        self,
        raw_envelope: Any,
        headers: Mapping[str, str] | None = None,
        client_host: str = "",
    ) -> DeliveryResponse:
        # Serialize the check-then-act idempotency sequence and share the
        # service's connection lock across FastAPI worker threads.
        with self.service.store.lock:
            return self._handle_locked(raw_envelope, headers, client_host)

    def _handle_locked(
        self,
        raw_envelope: Any,
        headers: Mapping[str, str] | None = None,
        client_host: str = "",
    ) -> DeliveryResponse:
        principal: TransportContext = self.authenticator.authenticate(
            headers or {}, client_host
        )
        envelope = validate_envelope(raw_envelope, now=self._now)
        payload_hash = envelope_payload_hash(envelope)

        existing = self._find_existing(envelope["message_id"], envelope["idempotency_key"])
        if existing is not None:
            if existing["payload_hash"] != payload_hash:
                raise IdempotencyConflict(
                    "message_id/idempotency_key reused with a different canonical payload"
                )
            body = dict(existing["response"])
            body["replayed"] = True
            return DeliveryResponse(int(existing["status_code"]), body)

        operation = envelope["operation"]
        if operation == "agent.mission":
            response = self._handle_mission(envelope, payload_hash, principal)
        elif operation == "agent.plan":
            response = self._handle_plan(envelope, payload_hash, principal)
        else:
            # Inbound agent.event / artifact.upload processing stays 501 until
            # the Link/Edge ingestion and chunk-upload contracts exist;
            # auth/scope are already validated above.
            raise MissionError(
                f"operation {operation!r} is authenticated but durable inbound "
                "processing is deferred until the Link/Edge contract lands",
                code=f"{operation.replace('.', '_')}_deferred",
                http_status=501,
            )
        return response

    # -- idempotency ------------------------------------------------------
    def _find_existing(self, message_id: str, idempotency_key: str) -> dict[str, Any] | None:
        by_message = self.store.find_delivery_by_message(message_id)
        by_key = self.store.find_delivery_by_idempotency_key(idempotency_key)
        if by_message is not None and by_key is not None and by_message["message_id"] != by_key["message_id"]:
            # Two stored deliveries cross-link the same identifiers; treat as
            # a conflict rather than silently replaying the wrong response.
            raise IdempotencyConflict(
                "message_id and idempotency_key match different stored deliveries"
            )
        return by_message or by_key

    def _persist(
        self,
        envelope: dict[str, Any],
        payload_hash: str,
        status_code: int,
        body: dict[str, Any],
        *,
        mission_id: str = "",
        plan_id: str = "",
    ) -> None:
        self.store.save_delivery(
            message_id=envelope["message_id"],
            idempotency_key=envelope["idempotency_key"],
            tenant_id=envelope["tenant_id"],
            operation=envelope["operation"],
            payload_hash=payload_hash,
            status_code=status_code,
            response=body,
            mission_id=mission_id,
            plan_id=plan_id,
        )

    # -- operations -------------------------------------------------------
    def _base_body(
        self, envelope: dict[str, Any], principal: TransportContext
    ) -> dict[str, Any]:
        return {
            "delivery_version": DELIVERY_VERSION,
            "message_id": envelope["message_id"],
            "idempotency_key": envelope["idempotency_key"],
            "operation": envelope["operation"],
            "tenant_id": envelope["tenant_id"],
            "device_id": envelope["device_id"],
            "gateway_id": envelope["gateway_id"],
            "correlation": envelope["correlation"],
            "replayed": False,
            "auth_mode": "link_machine_bearer",
            "auth_principal": principal.mode,
        }

    def _handle_mission(
        self,
        envelope: dict[str, Any],
        payload_hash: str,
        principal: TransportContext,
    ) -> DeliveryResponse:
        payload = envelope["payload"]
        # The tightened contract forbids the legacy nested wrapper for
        # agent.mission explicitly.
        if "mission" in payload or "plan" in payload:
            raise DeliveryValidationError(
                "agent.mission payload must be the direct Mission object; "
                "nested {'mission': ...} or {'plan': ...} wrappers are forbidden",
                code="mission_wrapper_forbidden",
            )

        mission_id = str(payload.get("mission_id", ""))
        envelope_mission = str(envelope["correlation"].get("mission_id", ""))
        if envelope_mission and mission_id and envelope_mission != mission_id:
            raise DeliveryValidationError(
                "correlation.mission_id does not match payload.mission_id"
            )

        snapshot = self.service.intake(
            payload,
            message_id=envelope["message_id"],
            idempotency_key=envelope["idempotency_key"],
        )
        body = self._base_body(envelope, principal)
        body.update(
            {
                "status": "accepted",
                "state": snapshot.get("state", "accepted"),
                "mission_id": mission_id,
                "canonical_hash": snapshot.get("canonical_hash", ""),
                "calls_used": snapshot.get("calls_used", 0),
                "steps": snapshot.get("steps", []),
            }
        )
        # HTTP 202 marks delivery acceptance; body.state reports the actual
        # inline runner state (which may already be terminal).
        self._persist(
            envelope, payload_hash, 202, body, mission_id=mission_id
        )
        return DeliveryResponse(202, body)

    def _handle_plan(
        self,
        envelope: dict[str, Any],
        payload_hash: str,
        principal: TransportContext,
    ) -> DeliveryResponse:
        payload = envelope["payload"]
        legacy_wrapper = "plan" in payload and isinstance(payload["plan"], dict)
        if legacy_wrapper:
            plan = payload["plan"]
            plan_id = str(plan.get("plan_id", ""))
            # Structured audit marker through the existing Manager.
            if self.confirm is not None:
                self.confirm.audit(
                    f"legacy_plan_wrapper message_id={envelope['message_id']} "
                    f"plan_id={plan_id}"
                )
                self.confirm.audit_event(
                    tool="agent.delivery",
                    capability="agent.plan",
                    plan_id=plan_id,
                    risk="write",
                    catalog_version=CATALOG_COORDINATE,
                    result="legacy_plan_wrapper",
                )
        else:
            plan = payload
            plan_id = str(plan.get("plan_id", ""))

        try:
            validate_plan(plan)
        except PlanError as exc:
            raise DeliveryValidationError(f"invalid agent.plan payload: {exc}") from exc

        plan_result: dict[str, Any] | None = None
        if self.plan_executor is not None:
            plan_result = self.plan_executor(plan)

        body = self._base_body(envelope, principal)
        body.update(
            {
                "status": "ok",
                "state": (plan_result or {}).get("status", "validated"),
                "plan_id": plan_id,
                "legacy_wrapper": legacy_wrapper,
                "result": plan_result,
            }
        )
        self._persist(envelope, payload_hash, 200, body, plan_id=plan_id)
        return DeliveryResponse(200, body)
