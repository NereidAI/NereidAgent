# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""OpenAI-compatible chat client. No vendor specifics."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any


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
    """POST /v1/chat/completions against an OpenAI-compatible endpoint."""

    def __init__(self, base_url: str, model: str, timeout_s: int = 30) -> None:
        if not timeout_s or timeout_s <= 0:
            timeout_s = 30
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout_s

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
        req = urllib.request.Request(
            f"{self.base_url}/v1/chat/completions",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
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
