"""JSON log lines. Only an allow-list of fields is written, so keys, passwords, claimant
names and prompts cannot reach the log by accident.
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone

ALLOWED_FIELDS = ("run_id", "agent_name", "tpa_code", "claim_number", "latency_ms")
_ROOT_NAME = "recon"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        out.update(getattr(record, "ctx", {}))
        return json.dumps(out, default=str)


def get_logger(name: str = _ROOT_NAME) -> logging.Logger:
    root = logging.getLogger(_ROOT_NAME)
    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JsonFormatter())
        root.addHandler(handler)
        root.setLevel(logging.INFO)
        root.propagate = False
    return logging.getLogger(name)


def log_event(logger: logging.Logger, level: int, message: str, **fields) -> None:
    """Log one JSON line. Fields outside ALLOWED_FIELDS are dropped."""
    ctx = {k: v for k, v in fields.items() if k in ALLOWED_FIELDS}
    logger.log(level, message, extra={"ctx": ctx})
