# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Local NereidSage re-evaluation before physical writes.

The cloud Sage evaluation does not imply edge permission: the edge
re-evaluates locally before every write. When no Sage endpoint (or no
pre-provisioned edge decision id) is configured, ordinary writes are
blocked (fail closed) rather than silently allowed. Soft stop is the one
protective exception: it is permitted when Sage is unavailable, while an
explicit ``deny`` still blocks it.

Observed NereidSage HTTP contract::

    POST /api/v1/sage/decisions/{decision_id}/evaluate
    {"input": {...}, "dry_run": false, "trace": false}

The verdict is read defensively from ``output.result`` first and then the
top-level ``result``.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

_ALLOWED_RESULTS = ("allow", "deny", "confirm_required")


@dataclass
class Verdict:
    result: str  # allow | deny | confirm_required
    decision_id: str = ""
    version: int = 0
    raw: dict[str, Any] | None = None


class SageUnavailable(RuntimeError):
    """Raised when the local Sage gate cannot be evaluated."""


class SageClient:
    """Local re-evaluation client for the Sage double gate."""

    def __init__(
        self,
        endpoint: str = "",
        decision_id: str = "",
        timeout: float = 10.0,
        token: str = "",
    ) -> None:
        self._endpoint = endpoint.rstrip("/")
        self._decision_id = decision_id
        self._timeout = timeout
        # Optional deployment-supplied Bearer credential. It is sent only
        # in the Authorization header and must never be logged or audited.
        self._token = token

    @property
    def configured(self) -> bool:
        return bool(self._endpoint)

    def evaluate(
        self,
        input: dict[str, Any],
        decision_id: str | None = None,
    ) -> Verdict:
        did = decision_id or self._decision_id
        if not self._endpoint:
            raise SageUnavailable("no local Sage endpoint configured")
        if not did:
            raise SageUnavailable(
                "missing Sage decision id (set NEREIDAGENT_SAGE_DECISION_ID)"
            )
        url = f"{self._endpoint}/api/v1/sage/decisions/{did}/evaluate"
        body = {"input": input, "dry_run": False, "trace": False}
        headers = {"Content-Type": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode(),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                data = json.loads(resp.read().decode())
        except (urllib.error.URLError, ValueError, TimeoutError) as exc:
            raise SageUnavailable(f"sage evaluation failed: {exc}") from exc
        if not isinstance(data, dict):
            raise SageUnavailable("sage response is not a JSON object")

        output = data.get("output")
        result: Any = None
        out_version: Any = 0
        if isinstance(output, dict):
            result = output.get("result")
            out_version = output.get("version", 0)
        if result is None:
            result = data.get("result")
        if result not in _ALLOWED_RESULTS:
            raise SageUnavailable(f"unexpected sage result {result!r}")

        try:
            version = int(data.get("version", out_version or 0))
        except (TypeError, ValueError):
            version = 0
        return Verdict(
            result=str(result),
            decision_id=str(data.get("decision_id") or did),
            version=version,
            raw=data,
        )
