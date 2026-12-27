# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Model loop: chat + tool_calls, bounded by max_steps."""
from __future__ import annotations

import json
import uuid
from typing import Any

from .confirm import Manager
from .model import Client, Message, ToolCall
from .tools import DcProvider, meta_tools


class Loop:
    def __init__(
        self,
        client: Client,
        provider: DcProvider,
        confirm: Manager,
        max_steps: int = 3,
    ) -> None:
        self._client = client
        self._provider = provider
        self._confirm = confirm
        # Edge bound per the contract: max_steps <= 3.
        self.max_steps = min(max_steps, 3) if max_steps and max_steps > 0 else 3

    def run(self, prompt: str) -> str:
        run_id = f"run-{uuid.uuid4().hex[:12]}"
        context = {"run_id": run_id}
        messages: list[Message] = [Message(role="user", content=prompt)]
        tools = meta_tools()
        for step in range(self.max_steps):
            resp = self._client.chat(messages, tools)
            choices = resp.get("choices") or []
            if not choices:
                raise RuntimeError(f"step {step}: empty choices")
            choice = choices[0].get("message", {})
            content = choice.get("content", "")
            tool_calls = [
                ToolCall(
                    id=tc.get("id", ""),
                    name=tc.get("function", {}).get("name", ""),
                    arguments=tc.get("function", {}).get("arguments", "{}"),
                )
                for tc in choice.get("tool_calls", [])
            ]
            messages.append(Message(role="assistant", content=content, tool_calls=tool_calls))
            if not tool_calls:
                return content
            for tc in tool_calls:
                try:
                    args = json.loads(tc.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                try:
                    result = self._provider.call(tc.name, args, context=context)
                except Exception as exc:  # noqa: BLE001 - surface as tool error
                    self._confirm.audit(f"tool {tc.name} failed: {exc}")
                    raise RuntimeError(f"tool {tc.name}: {exc}") from exc
                if isinstance(result, dict) and result.get("confirmation_required"):
                    return f"confirmation required: {result}"
                self._confirm.audit(f"tool {tc.name} ok")
                messages.append(
                    Message(
                        role="tool",
                        content=json.dumps(result, default=str),
                        tool_call_id=tc.id,
                    )
                )
        raise RuntimeError(f"max_steps {self.max_steps} exceeded")
