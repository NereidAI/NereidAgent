# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""NereidLink northbound dispatch interface (contract §4).

Cloud dispatch goes through NereidLink ``command_task`` / forwarders —
never a direct EdgeX call, never a direct HTTP run endpoint. This
module defines the delivery shape only; the real Link transport is
wired when NereidPilot lands. ``MockLinkClient`` records dispatches
for tests and local smoke runs.
"""
from __future__ import annotations

import json
import urllib.request
from typing import Any


class LinkClient:
    """HTTP client for the Link northbound command_task endpoint."""

    def __init__(self, base_url: str, timeout: float = 10.0) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout

    def dispatch(self, plan: dict[str, Any]) -> dict[str, Any]:
        """Deliver a Plan envelope via Link; returns the Link receipt."""
        req = urllib.request.Request(
            f"{self._base}/command_task",
            data=json.dumps(plan).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            return json.loads(resp.read().decode())


class MockLinkClient:
    """In-memory Link stand-in: records dispatches, returns a receipt."""

    def __init__(self) -> None:
        self.dispatched: list[dict[str, Any]] = []

    def dispatch(self, plan: dict[str, Any]) -> dict[str, Any]:
        self.dispatched.append(plan)
        return {
            "command_id": f"mock-{len(self.dispatched)}",
            "plan_id": plan.get("plan_id", ""),
            "status": "QUEUED",
        }
