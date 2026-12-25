"""Loads .env and sets process-wide options. Import this module BEFORE any langgraph or
langchain module: LANGGRAPH_STRICT_MSGPACK is read once, when LangGraph is first imported.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"

load_dotenv(ENV_PATH)

# Strict serialization: reject unregistered types in checkpoints. Forced on, not defaulted.
os.environ["LANGGRAPH_STRICT_MSGPACK"] = "true"

from langgraph.checkpoint.serde import _msgpack  # noqa: E402

STRICT_MSGPACK_ENABLED: bool = bool(_msgpack.STRICT_MSGPACK_ENABLED)
if not STRICT_MSGPACK_ENABLED:
    raise RuntimeError(
        "LangGraph was imported before app.settings, so strict msgpack is off. "
        "Import app.settings first."
    )

DEFAULT_CONCURRENCY = 4
MIN_CONCURRENCY = 1
MAX_CONCURRENCY = 4


def investigation_max_concurrency() -> int:
    """INVESTIGATION_MAX_CONCURRENCY clamped to 1-4. Missing or non-integer means 4."""
    raw = os.getenv("INVESTIGATION_MAX_CONCURRENCY", "").strip()
    try:
        value = int(raw) if raw else DEFAULT_CONCURRENCY
    except ValueError:
        value = DEFAULT_CONCURRENCY
    return max(MIN_CONCURRENCY, min(MAX_CONCURRENCY, value))
