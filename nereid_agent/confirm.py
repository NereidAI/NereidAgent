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

    def __init__(self, audit_path: str = "") -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, Pending] = {}
        self._audit: list[str] = []
        self._audit_path = audit_path

    def issue(self, device: str, function: str, value: Any = None) -> str:
        token = secrets.token_hex(16)
        with self._lock:
            self._pending[token] = Pending(device, function, value)
        return token

    def confirm(self, token: str) -> Pending | None:
        with self._lock:
            return self._pending.pop(token, None)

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
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            self._audit.append(line)
            self._persist(line)

    def audit_log(self) -> list[str]:
        with self._lock:
            return list(self._audit)
