"""Supervisor (spec 6): validates a run request, makes the run ID and creates the output folder.
No LLM and no graph code here; app/graph.py calls these functions.
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Callable

import app.settings  # noqa: F401  (must load before any langgraph or langchain import)

RUN_ID_RE = re.compile(r"^run_(\d{8}_\d{6})_[0-9a-f]{8}$")
ROLES = ("investigation", "reporting")


def new_run_id(now: datetime | None = None) -> str:
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    return f"run_{stamp}_{secrets.token_hex(4)}"


def timestamp_of(run_id: str) -> str:
    match = RUN_ID_RE.match(run_id)
    if not match:
        raise ValueError(f"Invalid run ID '{run_id}'")
    return match.group(1)


def validate_request(tpa_code: str, client_code: str, tolerance: float, models: dict,
                     *, scope_exists: Callable[[str, str], bool]) -> None:
    """Raises ValueError with a readable message. Called before any run is created (spec 6)."""
    if not (tpa_code or "").strip() or not (client_code or "").strip():
        raise ValueError("Choose a TPA and a client.")
    if not scope_exists(tpa_code, client_code):
        raise ValueError(f"No claims found for TPA {tpa_code} and client {client_code}.")
    try:
        tol = float(tolerance)
    except (TypeError, ValueError):
        raise ValueError("Tolerance must be a number.") from None
    if tol < 0:
        raise ValueError("Tolerance must be 0 or more.")
    for role in ROLES:
        choice = (models or {}).get(role) or {}
        if not choice.get("provider") or not choice.get("model_name"):
            raise ValueError(f"Choose a provider and model for the {role} agent.")


def output_folder(output_root: Path, run_id: str, tpa_code: str, client_code: str) -> Path:
    return Path(output_root) / f"{tpa_code}_{client_code}_{timestamp_of(run_id)}"
