"""Live smoke test. NOT part of pytest. It calls the real model with your ANTHROPIC_API_KEY.

For each error code, investigates one TPA01/CL100 exception whose ground truth is known, then
prints the expected code against the actual one. Run from the project folder:
    venv\\Scripts\\python scripts\\live_smoke_test.py
"""
from __future__ import annotations

import asyncio
import csv
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app.settings  # noqa: E402,F401  (must load before any langgraph or langchain import)
from agents.investigation_agent import investigate_all  # noqa: E402
from agents.reconciliation_agent import reconcile_scope  # noqa: E402
from agents.rule_engine import ERROR_TYPES  # noqa: E402
from app.llm_factory import get_llm  # noqa: E402
from app.settings import investigation_max_concurrency  # noqa: E402

TPA, CLIENT = "TPA01", "CL100"
GROUND_TRUTH = ROOT / "data" / "generated" / "ground_truth.csv"


def main() -> None:
    provider = os.getenv("INVESTIGATION_LLM_PROVIDER", "anthropic")
    model = os.getenv("INVESTIGATION_LLM_MODEL", "claude-haiku-5-5")
    tolerance = float(os.getenv("TOLERANCE_LIMIT", "5.00"))

    with open(GROUND_TRUTH, encoding="utf-8", newline="") as f:
        truth = {r["claim_number"]: r["expected_error_type"] for r in csv.DictReader(f)
                 if r["tpa_code"] == TPA and r["client_code"] == CLIENT}

    scope = reconcile_scope(TPA, CLIENT, tolerance)
    picked: dict[str, dict] = {}
    for exc in scope["exceptions"]:
        expected = truth.get(exc["claim_number"], "")
        if expected and expected not in picked:
            picked[expected] = exc
    codes = [code for code in ERROR_TYPES if code in picked]
    if not codes:
        print("No exceptions with a known ground truth in this scope.")
        return
    claims = [picked[code] for code in codes]

    records = asyncio.run(investigate_all(
        claims, lambda: get_llm("investigation", provider, model),
        investigation_max_concurrency(), lambda _: None, run_id="smoke_test"))

    print(f"Model: {provider} / {model}. Claims: {len(records)}.")
    matches = 0
    for expected, rec in zip(codes, records):
        ok = rec["error_type"] == expected
        matches += ok
        print(f"{rec['claim_number']}  expected={expected}  actual={rec['error_type']}  "
              f"match={'yes' if ok else 'NO'}  source={rec['source']}  "
              f"needs_attention={rec['needs_attention']}  reason={rec['attention_reason'] or '-'}")
    fallbacks = sum(1 for r in records if r["source"] == "RULE_ENGINE")
    print(f"Accuracy: {matches} of {len(records)}. Fallbacks: {fallbacks}.")


if __name__ == "__main__":
    main()
