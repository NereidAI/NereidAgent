# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Confirmation tokens for physical writes and the structured audit log."""
from __future__ import annotations

import json
import secrets
import threading
from dataclasses import dataclass
from typing import Any, Callable


@dataclass
class Pending:
    device: str
    function: str
    value: Any = None


class Manager:
    """Issues and consumes one-time confirmation tokens.

    Two token kinds coexist:

    * legacy tokens bound to ``(device, function, value)`` for the raw
      command passthrough path;
    * capability tokens bound to the full canonical binding
      ``{device_id, capability, canonical_hash}``.
    """

    def __init__(
        self,
        audit_path: str = "",
        audit_sink: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, Pending] = {}
        self._bound: dict[str, dict[str, Any]] = {}
        self._audit: list[str] = []
        self._audit_path = audit_path
        #: Optional durable SQLite outbox sink. JSONL remains authoritative for
        #: lightweight/no-DB deployments; when set, each record is also written
        #: to audit_outbox + event_outbox in one SQLite transaction.
        self._audit_sink = audit_sink

    def set_audit_sink(self, sink: Callable[[dict[str, Any]], Any] | None) -> None:
        self._audit_sink = sink

    # -- legacy raw-command tokens ---------------------------------------
    def issue(self, device: str, function: str, value: Any = None) -> str:
        token = secrets.token_hex(16)
        with self._lock:
            self._pending[token] = Pending(device, function, value)
        return token

    def confirm(self, token: str) -> Pending | None:
        with self._lock:
            return self._pending.pop(token, None)

    # -- canonical capability tokens -------------------------------------
    def issue_bound(self, binding: dict[str, Any]) -> str:
        token = secrets.token_hex(16)
        with self._lock:
            self._bound[token] = dict(binding)
        return token

    def consume_bound(self, token: str, binding: dict[str, Any]) -> tuple[bool, str]:
        """Consume a token only when every bound field matches.

        Returns ``(ok, reason)`` where reason is ``""`` on success,
        ``"invalid"`` for an unknown/consumed token and ``"mismatch"`` when
        the token exists but the canonical binding differs. A mismatch does
        *not* consume the token.
        """
        with self._lock:
            stored = self._bound.get(token)
            if stored is None:
                return False, "invalid"
            if stored != binding:
                return False, "mismatch"
            self._bound.pop(token, None)
            return True, ""

    def _persist(self, line: str) -> None:
        if not self._audit_path:
            return
        import os

        os.makedirs(os.path.dirname(self._audit_path) or ".", exist_ok=True)
        with open(self._audit_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def audit(self, entry: str) -> None:
        import datetime

        record = {
            "audit_version": 2,
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "event": entry,
        }
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            self._audit.append(line)
            self._persist(line)

    def audit_event(
        self,
        *,
        audit_version: int = 2,
        tenant_id: str = "",
        session_id: str = "",
        run_id: str = "",
        work_request_id: str = "",
        work_set_id: str = "",
        job_id: str = "",
        mission_id: str = "",
        plan_id: str = "",
        step_id: str = "",
        device_id: str = "",
        token_present: bool = False,
        result: str = "",
        tool: str = "",
        capability: str = "",
        canonical_hash: str = "",
        risk: str = "",
        catalog_version: str = "",
        mission_version: str = "",
        decision_id: str = "",
        decision_version: int | None = 0,
        grant_id: str = "",
        error_code: str | None = None,
        wire_reference: dict[str, Any] | None = None,
        artifact_refs: list[dict[str, Any]] | None = None,
    ) -> None:
        """Structured audit record matching audit-event-v2.schema.json.

        The full required field set is always emitted (empty strings /
        ``[]`` / ``null`` when a correlation id or reference does not
        apply) so JSONL consumers can rely on stable shape. Token *values*
        are never recorded; only ``token_present``. ``wire_reference`` is
        a redacted adapter/function/hash reference, never the vendor body.
        """
        import datetime

        entry = {
            "audit_version": audit_version,
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "tenant_id": tenant_id,
            "session_id": session_id,
            "run_id": run_id,
            "work_request_id": work_request_id,
            "work_set_id": work_set_id,
            "job_id": job_id,
            "mission_id": mission_id,
            "plan_id": plan_id,
            "step_id": step_id,
            "device_id": device_id,
            "tool": tool,
            "capability": capability,
            "canonical_hash": canonical_hash,
            "risk": risk,
            "catalog_version": catalog_version,
            "mission_version": mission_version,
            "decision_id": decision_id,
            "decision_version": decision_version,
            "token_present": token_present,
            "grant_id": grant_id,
            "result": result,
            "error_code": error_code,
            "wire_reference": wire_reference,
            "artifact_refs": artifact_refs or [],
        }
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            self._audit.append(line)
            self._persist(line)
            if self._audit_sink is not None:
                # The sink owns its DB transaction and must persist the full
                # v2 record before audit_event returns to the caller.
                self._audit_sink(entry)

    def audit_log(self) -> list[str]:
        with self._lock:
            return list(self._audit)
