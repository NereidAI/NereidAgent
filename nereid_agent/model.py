# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""OpenAI-compatible chat client. No vendor specifics."""
from __future__ import annotations

import ipaddress
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any


def is_local_endpoint(base_url: str) -> bool:
    """True when the endpoint is localhost / LAN (local predictor only).

    Cloud model access is forbidden by deployment policy: the edge
    fills Plan parameters with a local predictor, it does not plan.
    """
    host = urllib.parse.urlparse(base_url).hostname or ""
    if host in ("localhost", "::1"):
        return True
    if host.endswith(".local"):
        return True
    try:
        return ipaddress.ip_address(host).is_private or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass
class ToolCall:
    id: str = ""
    type: str = "function"
    name: str = ""
    arguments: str = "{}"


@dataclass
class Message:
    role: str
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str = ""


class Client:
    """POST /v1/chat/completions against an OpenAI-compatible endpoint.

    Auth is generic: when ``api_key`` is set, it is sent as
    ``{auth_header}: {auth_scheme} {api_key}`` (default
    ``Authorization: Bearer``), covering OpenAI, DashScope/Qwen,
    Volcengine Ark and similar services. Leave ``api_key`` empty for
    unauthenticated local endpoints.
    """

    def __init__(
        self,
        base_url: str,
        model: str,
        timeout_s: int = 120,
        api_key: str = "",
        auth_header: str = "Authorization",
        auth_scheme: str = "Bearer",
        require_local: bool = True,
    ) -> None:
        if require_local and not is_local_endpoint(base_url):
            raise ValueError(
                f"cloud model endpoints are forbidden at the edge: {base_url!r}"
            )
        if not timeout_s or timeout_s <= 0:
            timeout_s = 120
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout_s
        self.api_key = api_key
        self.auth_header = auth_header
        self.auth_scheme = auth_scheme

    @property
    def _endpoint(self) -> str:
        # Accept either a bare host or a base already ending in /v1.
        if self.base_url.endswith("/v1"):
            return f"{self.base_url}/chat/completions"
        return f"{self.base_url}/v1/chat/completions"

    def chat(self, messages: list[Message], tools: list[dict[str, Any]]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {k: v for k, v in self._encode(m).items() if v not in ("", None, [])}
                for m in messages
            ],
        }
        if tools:
            payload["tools"] = tools
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            value = (
                f"{self.auth_scheme} {self.api_key}"
                if self.auth_scheme
                else self.api_key
            )
            headers[self.auth_header] = value
        req = urllib.request.Request(
            self._endpoint,
            data=json.dumps(payload).encode(),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"chat endpoint returned status {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"chat request failed: {exc}") from exc

    @staticmethod
    def _encode(message: Message) -> dict[str, Any]:
        out: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.tool_calls:
            out["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": tc.type,
                    "function": {"name": tc.name, "arguments": tc.arguments},
                }
                for tc in message.tool_calls
            ]
        if message.tool_call_id:
            out["tool_call_id"] = message.tool_call_id
        return out
