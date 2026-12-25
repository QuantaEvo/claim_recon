"""Read-only evidence checks, one per rule (spec 8.1). The rule engine calls the check functions
directly; build_tools(claim) wraps them as no-argument LangChain tools bound to one claim.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

import app.settings  # noqa: F401  (must load before any langgraph or langchain import)
from langchain_core.tools import StructuredTool

from app.db import readonly_pool
from app.state import json_safe

ROOT = Path(__file__).resolve().parent.parent
FX_DRIFT_MAX = float(yaml.safe_load((ROOT / "config" / "investigation_rules.yaml")
                                    .read_text(encoding="utf-8"))["fx_drift_max"])

MAX_ROWS = 100
FORBIDDEN_WORDS = ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "GRANT", "REVOKE",
                   "COPY", "EXECUTE", "CALL", "DO", "MERGE", "CREATE")
_FORBIDDEN_RE = re.compile(r"\b(" + "|".join(FORBIDDEN_WORDS) + r")\b", re.IGNORECASE)
_START_RE = re.compile(r"^(SELECT|WITH)\b", re.IGNORECASE)


# ---- guardrails -------------------------------------------------------------

def validate_readonly_sql(sql: str) -> str:
    text = (sql or "").strip()
    if not _START_RE.match(text):
        raise ValueError("Only SELECT or WITH queries are allowed")
    for token in (";", "--", "/*"):
        if token in text:
            raise ValueError(f"Query contains a forbidden token: {token!r}")
    match = _FORBIDDEN_RE.search(text)
    if match:
        raise ValueError(f"Query contains a forbidden keyword: {match.group(1).upper()}")
    return text


def build_wrapped_sql(sql: str, max_rows: int = MAX_ROWS) -> str:
    return f"SELECT * FROM ({validate_readonly_sql(sql)}) q LIMIT {int(max_rows)}"


def run_readonly_query(sql: str, params: dict | None = None, max_rows: int = MAX_ROWS) -> list[dict]:
    """Every query passes the same guardrails. max_rows is 100 for the LLM tools; only the
    reconciliation query raises it (a scope can have 353+ claims)."""
    wrapped = build_wrapped_sql(sql, max_rows)
    with readonly_pool().connection() as conn:
        rows = conn.execute(wrapped, params or {}).fetchall()
    return [json_safe(dict(r)) for r in rows]


# ---- helpers ------------------------------------------------------------------

def _params(claim: dict) -> dict:
    return {
        "tpa_code": claim["tpa_code"],
        "claim_number": claim["claim_number"],
        "client_code": claim["client_code"],
    }


def _result(tables, rows, matched, evidence_ids, expected) -> dict:
    matched = bool(matched)
    return {
        "tables": list(tables),
        "rows": rows,
        "matched": matched,
        "evidence_ids": _unique(evidence_ids) if matched else [],
        "expected_variance": round(float(expected), 2) if matched and expected is not None else None,
    }


def _unique(items) -> list[str]:
    seen, out = set(), []
    for item in items or []:
        if item is not None and item not in seen:
            seen.add(item)
            out.append(str(item))
    return out


# ---- RULE_001 to RULE_007 -----------------------------------------------------

def check_orphan(claim: dict) -> dict:
    p = _params(claim)
    itd = run_readonly_query(
        "SELECT 1 AS found FROM claim_itd_summary "
        "WHERE tpa_code = %(tpa_code)s AND claim_number = %(claim_number)s", p)
    txn = run_readonly_query(
        "SELECT COUNT(*) AS txn_count, SUM(net_incurred) AS txn_total, "
        "MIN(batch_id) AS sample_batch, ARRAY_AGG(transaction_id ORDER BY transaction_id) AS txn_ids "
        "FROM claim_transactions "
        "WHERE tpa_code = %(tpa_code)s AND claim_number = %(claim_number)s "
        "AND transaction_status = 'POSTED'", p)
    row = txn[0]
    matched = not itd and row["txn_count"] > 0
    total = float(row["txn_total"] or 0)
    return _result(["claim_itd_summary", "claim_transactions"], txn, matched,
                   row["txn_ids"] or [], -total)


def check_manual_adjustment(claim: dict) -> dict:
    rows = run_readonly_query(
        "SELECT adjustment_id, adjustment_type, adjustment_amount, reason_code, adjusted_by, adjusted_at "
        "FROM claim_adjustments_audit "
        "WHERE tpa_code = %(tpa_code)s AND claim_number = %(claim_number)s "
        "AND applied_in_itd = TRUE AND applied_in_txn = FALSE "
        "ORDER BY adjusted_at, adjustment_id", _params(claim))
    total = sum(float(r["adjustment_amount"]) for r in rows)
    return _result(["claim_adjustments_audit"], rows, bool(rows),
                   [r["adjustment_id"] for r in rows], total)


def check_failed_batch(claim: dict) -> dict:
    rows = run_readonly_query(
        "SELECT t.transaction_id, t.net_incurred, t.batch_id, b.load_status, "
        "b.record_count, b.expected_count, b.error_message "
        "FROM claim_transactions t "
        "JOIN etl_batch_log b ON b.batch_id = t.batch_id "
        "WHERE t.tpa_code = %(tpa_code)s AND t.claim_number = %(claim_number)s "
        "AND t.transaction_status = 'FAILED_BATCH' AND b.load_status IN ('FAILED', 'PARTIAL') "
        "ORDER BY t.transaction_id", _params(claim))
    total = sum(float(r["net_incurred"]) for r in rows)
    ids = [r["transaction_id"] for r in rows] + [r["batch_id"] for r in rows]
    return _result(["etl_batch_log", "claim_transactions"], rows, bool(rows), ids, total)


def check_duplicates(claim: dict) -> dict:
    rows = run_readonly_query(
        "SELECT transaction_date, transaction_type, net_incurred, batch_id, "
        "COUNT(*) AS dup_count, ARRAY_AGG(transaction_id ORDER BY transaction_id) AS txn_ids "
        "FROM claim_transactions "
        "WHERE tpa_code = %(tpa_code)s AND claim_number = %(claim_number)s "
        "AND transaction_status = 'POSTED' "
        "GROUP BY transaction_date, transaction_type, net_incurred, batch_id "
        "HAVING COUNT(*) > 1 "
        "ORDER BY transaction_date, transaction_type, batch_id", _params(claim))
    total = sum(-(r["dup_count"] - 1) * float(r["net_incurred"]) for r in rows)
    ids = [t for r in rows for t in r["txn_ids"]]
    return _result(["claim_transactions"], rows, bool(rows), ids, total)


def check_void_reversals(claim: dict) -> dict:
    rows = run_readonly_query(
        "SELECT t.transaction_id, t.transaction_type, t.net_incurred, t.transaction_date, "
        "m.reversal_sign_convention "
        "FROM claim_transactions t "
        "JOIN tpa_data_mapping m ON t.tpa_code = m.tpa_code AND t.client_code = m.client_code "
        "WHERE t.tpa_code = %(tpa_code)s AND t.claim_number = %(claim_number)s "
        "AND t.client_code = %(client_code)s "
        "AND t.transaction_type = 'VOID_REVERSAL' AND t.transaction_status = 'POSTED' "
        "AND t.net_incurred > 0 AND m.reversal_sign_convention = 'NEGATIVE_OFFSET' "
        "ORDER BY t.transaction_id", _params(claim))
    total = sum(float(r["net_incurred"]) for r in rows)
    return _result(["claim_transactions", "tpa_data_mapping"], rows, bool(rows),
                   [r["transaction_id"] for r in rows], -total)


def check_late_transactions(claim: dict) -> dict:
    rows = run_readonly_query(
        "SELECT t.transaction_id, t.net_incurred, t.data_load_timestamp AS txn_load_ts, "
        "s.data_load_timestamp AS itd_load_ts, m.cutoff_hour_utc "
        "FROM claim_transactions t "
        "JOIN claim_itd_summary s ON t.tpa_code = s.tpa_code AND t.claim_number = s.claim_number "
        "LEFT JOIN tpa_data_mapping m ON t.tpa_code = m.tpa_code AND t.client_code = m.client_code "
        "WHERE t.tpa_code = %(tpa_code)s AND t.claim_number = %(claim_number)s "
        "AND t.transaction_status = 'POSTED' "
        "AND t.data_load_timestamp > s.data_load_timestamp "
        "ORDER BY t.transaction_id", _params(claim))
    total = sum(float(r["net_incurred"]) for r in rows)
    return _result(["claim_itd_summary", "claim_transactions", "tpa_data_mapping"], rows, bool(rows),
                   [r["transaction_id"] for r in rows], -total)


def check_rounding_fx(claim: dict) -> dict:
    rows = run_readonly_query(
        "SELECT s.currency AS itd_currency, m.currency_code AS map_currency, m.rounding_precision, "
        "COUNT(t.transaction_id) AS txn_count "
        "FROM claim_itd_summary s "
        "JOIN claim_transactions t ON s.tpa_code = t.tpa_code AND s.claim_number = t.claim_number "
        "LEFT JOIN tpa_data_mapping m ON s.tpa_code = m.tpa_code AND s.client_code = m.client_code "
        "WHERE s.tpa_code = %(tpa_code)s AND s.claim_number = %(claim_number)s "
        "GROUP BY s.currency, m.currency_code, m.rounding_precision", _params(claim))
    currency_differs = bool(rows) and rows[0]["itd_currency"] != rows[0]["map_currency"]
    within_drift = abs(float(claim["variance_amount"])) <= FX_DRIFT_MAX
    matched = currency_differs and within_drift
    return _result(["claim_itd_summary", "claim_transactions", "tpa_data_mapping"], rows, matched,
                   [], None)


CHECKS = {
    "check_orphan": check_orphan,
    "check_manual_adjustment": check_manual_adjustment,
    "check_failed_batch": check_failed_batch,
    "check_duplicates": check_duplicates,
    "check_void_reversals": check_void_reversals,
    "check_late_transactions": check_late_transactions,
    "check_rounding_fx": check_rounding_fx,
}

TOOL_DESCRIPTIONS = {
    "check_orphan": "Checks whether the claim has posted transactions but no ITD summary row.",
    "check_manual_adjustment": "Lists manual adjustments applied in ITD but not posted to transactions.",
    "check_failed_batch": "Lists this claim's transactions in failed or partial ETL batches.",
    "check_duplicates": "Finds identical posted transactions for this claim.",
    "check_void_reversals": "Finds positive void/reversal entries that break the TPA sign convention.",
    "check_late_transactions": "Lists posted transactions loaded after the ITD snapshot.",
    "check_rounding_fx": "Checks for a currency mismatch with small variance (rounding or FX drift).",
}


def build_tools(claim: dict) -> list[StructuredTool]:
    """No-argument tools already bound to one claim. The model cannot choose the claim."""
    def bind(fn):
        def bound() -> str:
            return json.dumps(fn(claim), default=str)
        return bound

    return [
        StructuredTool.from_function(func=bind(fn), name=name, description=TOOL_DESCRIPTIONS[name])
        for name, fn in CHECKS.items()
    ]
