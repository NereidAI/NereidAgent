# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Local NereidSage re-evaluation before every physical write.

The cloud Sage evaluation does not imply edge permission: the edge
re-evaluates locally before every write. When no Sage endpoint is
configured, writes are blocked (fail closed) rather than silently
allowed.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any


@dataclass
class Verdict:
    result: str  # allow | deny | confirm_required
    decision_id: str = ""
    version: int = 0


class SageUnavailable(RuntimeError):
    """Raised when the local Sage gate cannot be evaluated."""


class SageClient:
    """Local re-evaluation client for the Sage double gate."""

    def __init__(self, endpoint: str = "", timeout: float = 10.0) -> None:
        self._endpoint = endpoint.rstrip("/")
        self._timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self._endpoint)

    def evaluate(
        self, plan_id: str, device_id: str, function: str, args: dict[str, Any]
    ) -> Verdict:
        if not self._endpoint:
            raise SageUnavailable("no local Sage endpoint configured")
        payload = {
            "plan_id": plan_id,
            "device_id": device_id,
            "function": function,
            "args": args,
        }
        req = urllib.request.Request(
            f"{self._endpoint}/evaluate",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                body = json.loads(resp.read().decode())
        except (urllib.error.URLError, ValueError) as exc:
            raise SageUnavailable(f"sage evaluation failed: {exc}") from exc
        result = body.get("result")
        if result not in ("allow", "deny", "confirm_required"):
            raise SageUnavailable(f"unexpected sage result {result!r}")
        return Verdict(
            result=result,
            decision_id=str(body.get("decision_id", "")),
            version=int(body.get("version", 0)),
        )
