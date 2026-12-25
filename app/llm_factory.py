"""Builds the chat model for one agent role from config/models.yaml.

Only Anthropic is enabled (D11). Other providers are placeholders: they are rejected
here before any provider package is imported.
"""
from __future__ import annotations

import os
from typing import Any

import app.settings  # noqa: F401  (must load before any langchain or langgraph import)
from app.model_catalog import load_catalog, provider_status

ROLES = ("investigation", "reporting")
MAX_RETRIES = 3  # the only retry layer for LLM calls (D7)


def get_llm(role: str, provider: str, model_name: str):
    if role not in ROLES:
        raise ValueError(f"Unknown agent role '{role}'. Expected one of: {', '.join(ROLES)}")

    cfg = load_catalog()
    provider_cfg = cfg["providers"].get(provider)
    if provider_cfg is None:
        raise ValueError(f"Unknown provider '{provider}' in config/models.yaml")

    reason = provider_status(cfg, provider)
    if reason is not None:
        raise ValueError(f"Cannot use provider '{provider}' for the {role} agent: {reason}.")

    model = next((m for m in provider_cfg["models"] if m["id"] == model_name), None)
    if model is None:
        raise ValueError(
            f"Model '{model_name}' is not listed under provider '{provider}' in config/models.yaml."
        )

    defaults = cfg["defaults"][role]
    kwargs: dict[str, Any] = {"max_tokens": defaults["max_tokens"]}
    if model.get("allow_temperature"):
        kwargs["temperature"] = defaults["temperature"]
    # Otherwise temperature is omitted entirely: Claude 5-family models reject it (D6).

    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(
            model=model_name,
            api_key=os.getenv(provider_cfg["env_key"]),
            max_retries=MAX_RETRIES,
            **kwargs,
        )

    raise NotImplementedError(
        f"Provider '{provider}' is enabled in config/models.yaml but not wired in app/llm_factory.py."
    )
