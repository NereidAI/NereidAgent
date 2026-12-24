# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Custom configuration for the nereid-agent App Service.

Only the model-endpoint contract is carried (base_url, model, protocol,
tool_calling, timeout, max_steps). No vLLM or llama.cpp-specific flags.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ModelConfig:
    BaseURL: str = ""
    Model: str = "model"
    Protocol: str = "openai-compatible"
    ToolCalling: bool = False
    TimeoutS: int = 30
    MaxSteps: int = 10


@dataclass
class NereidAgentConfig:
    Model: ModelConfig = field(default_factory=ModelConfig)


def _coerce_model(raw: dict) -> ModelConfig:
    """Env overrides arrive as strings; coerce to the declared types."""
    data = dict(raw)
    for key in ("TimeoutS", "MaxSteps"):
        if key in data:
            data[key] = int(data[key])
    if "ToolCalling" in data and isinstance(data["ToolCalling"], str):
        data["ToolCalling"] = data["ToolCalling"].lower() in ("true", "1", "yes")
    return ModelConfig(**data)


@dataclass
class ServiceConfig:
    NereidAgent: NereidAgentConfig = field(default_factory=NereidAgentConfig)

    def normalize(self) -> None:
        """Coerce dict-loaded sections back into dataclasses.

        The SDK's Configuration Provider path may leave nested sections
        as plain dicts; accept both shapes.
        """
        if isinstance(self.NereidAgent, dict):
            model = self.NereidAgent.get("Model") or {}
            self.NereidAgent = NereidAgentConfig(
                Model=_coerce_model(model) if isinstance(model, dict) else model
            )
        elif isinstance(self.NereidAgent.Model, dict):
            self.NereidAgent.Model = _coerce_model(self.NereidAgent.Model)
