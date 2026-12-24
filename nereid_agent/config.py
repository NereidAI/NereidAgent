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


@dataclass
class ServiceConfig:
    NereidAgent: NereidAgentConfig = field(default_factory=NereidAgentConfig)
