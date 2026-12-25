# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Confirmation tokens for physical writes and the audit log."""
from __future__ import annotations

import json
import secrets
import threading
from dataclasses import dataclass
from typing import Any


@dataclass
class Pending:
    device: str
    function: str
    value: Any = None


class Manager:
    """Issues and consumes one-time confirmation tokens."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, Pending] = {}
        self._audit: list[str] = []

    def issue(self, device: str, function: str, value: Any = None) -> str:
        token = secrets.token_hex(16)
        with self._lock:
            self._pending[token] = Pending(device, function, value)
        return token

    def confirm(self, token: str) -> Pending | None:
        with self._lock:
            return self._pending.pop(token, None)

    def audit(self, entry: str) -> None:
        with self._lock:
            self._audit.append(entry)

    def audit_event(
        self,
        *,
        plan_id: str = "",
        decision_id: str = "",
        decision_version: int = 0,
        device_id: str = "",
        token_present: bool = False,
        result: str = "",
    ) -> None:
        """Structured audit entry with the contract's parity fields."""
        import datetime

        entry = {
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "plan_id": plan_id,
            "decision_id": decision_id,
            "decision_version": decision_version,
            "device_id": device_id,
            "token_present": token_present,
            "result": result,
        }
        with self._lock:
            self._audit.append(json.dumps(entry))

    def audit_log(self) -> list[str]:
        with self._lock:
            return list(self._audit)
