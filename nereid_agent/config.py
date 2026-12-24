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
    # Generic auth: sent as "{AuthHeader}: {AuthScheme} {ApiKey}".
    # Empty ApiKey means unauthenticated (local endpoints).
    ApiKey: str = ""
    AuthHeader: str = "Authorization"
    AuthScheme: str = "Bearer"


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
        as plain dicts; accept both shapes. Environment variables win
        over stored config, since custom sections are not re-seeded
        from the file once present in the Configuration Provider.
        """
        import os

        env = {
            "BaseURL": os.environ.get("NEREIDAGENT_MODEL_BASEURL"),
            "Model": os.environ.get("NEREIDAGENT_MODEL_MODEL"),
            "Protocol": os.environ.get("NEREIDAGENT_MODEL_PROTOCOL"),
            "ToolCalling": os.environ.get("NEREIDAGENT_MODEL_TOOLCALLING"),
            "TimeoutS": os.environ.get("NEREIDAGENT_MODEL_TIMEOUTS"),
            "MaxSteps": os.environ.get("NEREIDAGENT_MODEL_MAXSTEPS"),
            "ApiKey": os.environ.get("NEREIDAGENT_MODEL_API_KEY"),
            "AuthHeader": os.environ.get("NEREIDAGENT_MODEL_AUTH_HEADER"),
            "AuthScheme": os.environ.get("NEREIDAGENT_MODEL_AUTH_SCHEME"),
        }
        if any(v not in (None, "") for v in env.values()):
            raw = {}
            if isinstance(self.NereidAgent, dict):
                raw = dict(self.NereidAgent.get("Model") or {})
            elif isinstance(self.NereidAgent.Model, dict):
                raw = dict(self.NereidAgent.Model)
            else:
                raw = {
                    "BaseURL": self.NereidAgent.Model.BaseURL,
                    "Model": self.NereidAgent.Model.Model,
                    "Protocol": self.NereidAgent.Model.Protocol,
                    "ToolCalling": self.NereidAgent.Model.ToolCalling,
                    "TimeoutS": self.NereidAgent.Model.TimeoutS,
                    "MaxSteps": self.NereidAgent.Model.MaxSteps,
                    "ApiKey": self.NereidAgent.Model.ApiKey,
                    "AuthHeader": self.NereidAgent.Model.AuthHeader,
                    "AuthScheme": self.NereidAgent.Model.AuthScheme,
                }
            for key, value in env.items():
                if value not in (None, ""):
                    raw[key] = value
            self.NereidAgent = NereidAgentConfig(Model=_coerce_model(raw))
            return
        if isinstance(self.NereidAgent, dict):
            model = self.NereidAgent.get("Model") or {}
            self.NereidAgent = NereidAgentConfig(
                Model=_coerce_model(model) if isinstance(model, dict) else model
            )
        elif isinstance(self.NereidAgent.Model, dict):
            self.NereidAgent.Model = _coerce_model(self.NereidAgent.Model)
