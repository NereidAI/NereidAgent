# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Tool-calling capability probe for a model endpoint.

A deployment is only usable when the predictor returns a structured
``tool_calls`` payload for a forced tool call. This probe performs
that check explicitly instead of failing obscurely on the first run.
"""
from __future__ import annotations

from typing import Any

from .model import Client, Message


def verify_tool_calling(client: Client) -> dict[str, Any]:
    """Probe the endpoint: ask for a list_devices tool call.

    Returns ``{"ok": True, ...}`` when a tool call comes back, or
    ``{"ok": False, "error": ...}`` otherwise.
    """
    from .tools import meta_tools

    try:
        resp = client.chat(
            [Message(role="user", content="List all devices.")],
            meta_tools(),
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"chat failed: {exc}"}
    choices = resp.get("choices") or []
    if not choices:
        return {"ok": False, "error": "empty choices"}
    message = choices[0].get("message", {})
    if message.get("tool_calls"):
        return {"ok": True, "tool": message["tool_calls"][0].get("function", {}).get("name")}
    return {"ok": False, "error": "no tool_calls in response (enable auto tool choice / tool-call parser)"}
