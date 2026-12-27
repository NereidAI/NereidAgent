# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""EdgeX backend: list/get/invoke devices via core-metadata / core-command.

This is the EdgeX path (as opposed to the Device Connect mesh): devices
registered in core-metadata are enumerable via ``/api/v3/device/all`` and
their commands via core-command. No Device Connect broker is involved.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any

READ_ONLY_FUNCTIONS = {"read", "get", "get_reading", "status", "capture_image"}

_DEVICE_RE = re.compile(r"^device\((?P<args>[^)]*)\)$")
_FUNCTION_RE = re.compile(r"^device\((?P<device>[^)]*)\)\.function\((?P<fn>[^)]*)\)$")


class EdgexBackend:
    """Backend over the EdgeX core-metadata / core-command REST APIs."""

    def __init__(
        self,
        core_metadata_url: str = "http://edgex-core-metadata:59881",
        core_command_url: str = "http://edgex-core-command:59882",
        timeout: float = 10.0,
    ) -> None:
        self._metadata = core_metadata_url.rstrip("/")
        self._command = core_command_url.rstrip("/")
        self._timeout = timeout

    # -- helpers ---------------------------------------------------------
    def _get_json(self, url: str) -> Any:
        with urllib.request.urlopen(url, timeout=self._timeout) as resp:
            return json.loads(resp.read().decode())

    def _request_json(self, method: str, url: str, payload: Any | None = None) -> Any:
        data = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{method} {url}: HTTP {exc.code}") from exc

    # -- discover --------------------------------------------------------
    def discover(self, selector: str, **kwargs: Any) -> dict[str, Any]:
        m = _FUNCTION_RE.match(selector)
        if m:
            return self._functions(m.group("device"), m.group("fn"))
        m = _DEVICE_RE.match(selector)
        if not m:
            raise ValueError(f"unsupported selector {selector!r}")
        return self._devices(m.group("args"))

    def _devices(self, args: str) -> dict[str, Any]:
        devices = self._get_json(f"{self._metadata}/api/v3/device/all").get("devices", [])
        results = []
        for dev in devices:
            if not self._matches(dev, args):
                continue
            results.append(
                {
                    "device_id": dev.get("name", ""),
                    "name": dev.get("name", ""),
                    "description": dev.get("description", ""),
                    "serviceName": dev.get("serviceName", ""),
                    "profileName": dev.get("profileName", ""),
                    "labels": dev.get("labels", []),
                    "operatingState": dev.get("operatingState", ""),
                }
            )
        return {"results": results, "count": len(results)}

    @staticmethod
    def _matches(dev: dict[str, Any], args: str) -> bool:
        if not args or args == "*":
            return True
        labels = {str(x).lower() for x in dev.get("labels") or []}
        name = str(dev.get("name", "")).lower()
        profile = str(dev.get("profileName", "")).lower()
        for part in args.split(","):
            part = part.strip()
            if part.startswith("category:"):
                value = part.split(":", 1)[1].lower()
                if value not in labels and value != profile:
                    return False
            elif part.startswith("location:"):
                if part.split(":", 1)[1].lower() not in labels:
                    return False
        return True

    def _functions(self, device_id: str, function: str) -> dict[str, Any]:
        if device_id == "*":
            return {"results": [], "count": 0}
        payload = self._get_json(
            f"{self._command}/api/v3/device/name/{device_id}"
        )
        commands = (
            payload.get("deviceCoreCommand", {}).get("coreCommands", [])
        )
        results = [
            {"device_id": device_id, "function": c.get("name", "")}
            for c in commands
            if function in ("*", "") or c.get("name") == function
        ]
        return {"results": results, "count": len(results)}

    def profile(self, device_id: str) -> dict[str, Any]:
        """Fetch the dedicated EdgeX device profile for a device.

        Second batch: profile/command details beyond the generic
        gateway listing. Returns the raw profile payload.
        """
        if not device_id or device_id == "*":
            return {}
        payload = self._get_json(
            f"{self._metadata}/api/v3/deviceprofile/name/{device_id}"
        )
        return payload.get("profile", {})

    def command(self, device_id: str, command: str) -> dict[str, Any]:
        """Fetch a single core-command entry for a device."""
        payload = self._get_json(
            f"{self._command}/api/v3/device/name/{device_id}"
        )
        commands = payload.get("deviceCoreCommand", {}).get("coreCommands", [])
        for entry in commands:
            if entry.get("name") == command:
                return entry
        return {}

    # -- invoke ----------------------------------------------------------
    def invoke(
        self, selector: str, params: dict[str, Any] | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        m = _FUNCTION_RE.match(selector)
        if not m:
            raise ValueError(f"unsupported invoke selector {selector!r}")
        device_id, function = m.group("device"), m.group("fn")
        url = f"{self._command}/api/v3/device/name/{device_id}/{function}"
        # The capability layer knows the canonical risk and passes an explicit
        # method. Legacy raw calls keep the original name-based heuristic.
        method = str(kwargs.get("method", "")).upper()
        if method == "GET":
            return self._request_json("GET", url + "?ds-returnevent=true")
        if method == "PUT":
            payload = params if isinstance(params, dict) else {"value": params}
            return self._request_json("PUT", url, payload)
        if function in READ_ONLY_FUNCTIONS:
            return self._request_json("GET", url + "?ds-returnevent=true")
        payload = params if isinstance(params, dict) else {"value": params}
        return self._request_json("PUT", url, payload)
