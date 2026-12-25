"""Reads config/models.yaml and builds the model choices shown in the Streamlit UI.

Only providers that are enabled AND have their key set are active. Everything else is a
placeholder: it is listed in the dropdown but a selection falls back to the Claude default.
"""
from __future__ import annotations

import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "models.yaml"


def load_catalog(path: Path = DEFAULT_CONFIG) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


PLACEHOLDER_PREFIX = "your-"  # values copied from .env.example are not real keys


def _is_set(value: str | None) -> bool:
    value = (value or "").strip()
    return bool(value) and not value.lower().startswith(PLACEHOLDER_PREFIX)


def provider_is_active(cfg: dict, provider: str) -> bool:
    return provider_status(cfg, provider) is None


def provider_status(cfg: dict, provider: str) -> str | None:
    """None when usable; otherwise a short reason it is not."""
    p = cfg["providers"].get(provider)
    if not p or not p.get("enabled"):
        return f"provider '{provider}' is not enabled in config/models.yaml"
    if provider == "ollama":  # local server, no secret key needed
        return None
    if not _is_set(os.getenv(p["env_key"])):
        return f"{p['env_key']} is not set in .env"
    return None


def model_options(cfg: dict) -> list[dict]:
    options = []
    for provider, p in cfg["providers"].items():
        active = provider_is_active(cfg, provider)
        for m in p["models"]:
            options.append({
                "provider": provider,
                "model_name": m["id"],
                "label": m["label"],
                "active": active,
                "allow_temperature": bool(m.get("allow_temperature", False)),
            })
    return options


def default_for(cfg: dict, role: str) -> dict:
    """Default for a role. A value in .env (e.g. INVESTIGATION_LLM_MODEL) overrides config."""
    base = dict(cfg["defaults"][role])
    env_provider = os.getenv(f"{role.upper()}_LLM_PROVIDER", "").strip()
    env_model = os.getenv(f"{role.upper()}_LLM_MODEL", "").strip()
    if env_provider:
        base["provider"] = env_provider.lower()
    if env_model:
        base["model_name"] = env_model
    return base


def option_label(option: dict) -> str:
    suffix = "" if option["active"] else "  [placeholder - not active]"
    return f"{option['label']}{suffix}"


def resolve_selection(cfg: dict, role: str, option: dict) -> tuple[dict, str | None]:
    """Return (option to actually use, warning message or None)."""
    if option["active"]:
        return option, None
    default = default_for(cfg, role)
    fallback = next(
        (o for o in model_options(cfg)
         if o["provider"] == default["provider"] and o["model_name"] == default["model_name"]),
        None,
    )
    if fallback is None:
        raise ValueError(f"Default model for '{role}' is not in config/models.yaml")
    reason = provider_status(cfg, option["provider"]) or "it is not active"
    message = f"{option['model_name']} cannot run: {reason}. Using {fallback['model_name']} instead."
    return fallback, message
