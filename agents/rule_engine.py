"""Deterministic classification of one exception (no LLM). Numbers, rule_id and remark come from
Python, never from a model (D9).
"""
from __future__ import annotations

from pathlib import Path

import yaml

import app.settings  # noqa: F401  (must load before any langgraph or langchain import)
from tools.sql_investigation_tools import CHECKS

ROOT = Path(__file__).resolve().parent.parent
MATCH_TOLERANCE = 0.01

_ERROR_CFG = yaml.safe_load((ROOT / "config" / "error_types.yaml").read_text(encoding="utf-8"))
ERROR_TYPES = {e["code"]: e for e in _ERROR_CFG["error_types"]}

_RULES_CFG = yaml.safe_load((ROOT / "config" / "investigation_rules.yaml").read_text(encoding="utf-8"))
RULES = sorted(_RULES_CFG["rules"], key=lambda r: r["priority"])
RULE_ID_BY_TYPE = {r["target_error_type"]: r["rule_id"] for r in RULES}
RULE_TYPE_BY_ID = {r["rule_id"]: r["target_error_type"] for r in RULES}
PRIMARY_RULES = [r for r in RULES if r["priority"] <= 6]     # RULE_001 to RULE_006
FX_RULE = next(r for r in RULES if r["priority"] == 7)       # RULE_007, checked last


def collapse(text: str) -> str:
    return " ".join(str(text).split())


def build_remark(root_cause: str, evidence: str, variance_amount: float, recommended_action: str) -> str:
    """The fixed remark layout (spec 8.2). Shared by rule-engine and LLM results."""
    amount = round(abs(float(variance_amount)), 2)
    direction = "higher" if float(variance_amount) > 0 else "lower"
    return (
        f"Root cause: {collapse(root_cause)} | Evidence: {collapse(evidence)} | "
        f"Impact: ITD is ${amount:,.2f} {direction} than transactions | "
        f"Action: {collapse(recommended_action)}"
    )


def _evidence_text(rule_id: str, rows: list[dict]) -> str:
    if rule_id == "RULE_001":
        total = sum(float(r.get("txn_total") or 0) for r in rows)
        return (f"{rows[0]['txn_count']} posted transaction(s) totaling ${total:,.2f} exist in "
                f"claim_transactions (batch {rows[0]['sample_batch']}) with no ITD summary record.")
    if rule_id == "RULE_002":
        return " ".join(
            f"Adjustment {r['adjustment_id']} ({r['adjustment_type']}, reason {r['reason_code']}) of "
            f"${float(r['adjustment_amount']):,.2f} applied in ITD by {r['adjusted_by']} on "
            f"{r['adjusted_at']} was not posted to claim_transactions."
            for r in rows)
    if rule_id == "RULE_003":
        return " ".join(
            f"Transaction {r['transaction_id']} (${float(r['net_incurred']):,.2f}) is in batch "
            f"{r['batch_id']}, status {r['load_status']} ({r['record_count']}/{r['expected_count']} "
            f"records loaded): {r['error_message'] or 'no error message'}."
            for r in rows)
    if rule_id == "RULE_004":
        return " ".join(
            f"{r['dup_count']} identical {r['transaction_type']} entries of "
            f"${float(r['net_incurred']):,.2f} on {r['transaction_date']} in batch {r['batch_id']} "
            f"(IDs: {', '.join(r['txn_ids'])})."
            for r in rows)
    if rule_id == "RULE_005":
        return " ".join(
            f"VOID_REVERSAL {r['transaction_id']} is posted as ${float(r['net_incurred']):,.2f}, "
            f"but the TPA convention is {r['reversal_sign_convention']}."
            for r in rows)
    if rule_id == "RULE_006":
        return " ".join(
            f"Transaction {r['transaction_id']} (${float(r['net_incurred']):,.2f}) was loaded at "
            f"{r['txn_load_ts']}, after the ITD snapshot at {r['itd_load_ts']}."
            for r in rows)
    if rule_id == "RULE_007":
        r = rows[0]
        return (f"ITD currency is {r['itd_currency']} but the TPA mapping says {r['map_currency']}, "
                f"across {r['txn_count']} transactions; the variance is within the drift limit.")
    raise ValueError(f"No evidence builder for {rule_id}")


def _run(rule: dict, claim: dict) -> dict:
    return CHECKS[rule["tool"]](claim)


def classify(claim: dict) -> dict:
    """Classify one exception. Required keys: tpa_code, claim_number, client_code, variance_amount.

    Raises on database errors; the caller decides the fallback.
    """
    variance = round(float(claim["variance_amount"]), 2)
    called: list[tuple[dict, dict]] = []

    matched: list[tuple[dict, dict]] = []
    for rule in PRIMARY_RULES:
        result = _run(rule, claim)
        called.append((rule, result))
        if result["matched"]:
            matched.append((rule, result))

    exact = [(r, res) for r, res in matched
             if res["expected_variance"] is not None
             and abs(res["expected_variance"] - variance) <= MATCH_TOLERANCE]
    chosen = (exact or matched or [None])[0]

    if chosen is None:
        fx_result = _run(FX_RULE, claim)
        called.append((FX_RULE, fx_result))
        if fx_result["matched"]:
            chosen = (FX_RULE, fx_result)

    tables: list[str] = []
    for _, res in called:
        for t in res["tables"]:
            if t not in tables:
                tables.append(t)

    if chosen is None:
        error_type = "ERR_UNCLASSIFIED"
        rule_id = None
        expected = None
        evidence_ids: list[str] = []
        evidence = ("No rule matched. Checked: "
                    + ", ".join(rule["rule_id"] for rule, _ in called) + ".")
        mismatch = False
    else:
        rule, res = chosen
        error_type = rule["target_error_type"]
        rule_id = rule["rule_id"]
        expected = res["expected_variance"]
        evidence_ids = res["evidence_ids"]
        evidence = _evidence_text(rule_id, res["rows"])
        mismatch = expected is not None and abs(expected - variance) > MATCH_TOLERANCE

    error = ERROR_TYPES[error_type]
    root_cause = error["default_description"]
    action = error["remediation"]
    remark = build_remark(root_cause, evidence, variance, action)

    return {
        "error_type": error_type,
        "rule_id": rule_id,
        "root_cause": root_cause,
        "evidence": collapse(evidence),
        "evidence_ids": evidence_ids,
        "recommended_action": action,
        "remark": remark,
        "expected_variance": expected,
        "actual_variance": variance,
        "expected_variance_mismatch": mismatch,
        "supporting_tables_checked": tables,
        "rules_checked": [rule["rule_id"] for rule, _ in called],
    }
