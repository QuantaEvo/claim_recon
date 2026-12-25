"""The two CSV writers (spec 7). Column order is fixed. Text cells that start with = + - @ get a
leading apostrophe so spreadsheets do not run them as formulas. Numeric cells are never changed.
"""
from __future__ import annotations

import csv
from pathlib import Path

import pandas as pd

RECON_COLUMNS = [
    "tpa_code", "claim_number", "claimant_number", "client_code", "claimant_name", "policy_number",
    "accident_date", "itd_net_incurred", "txn_sum_net_incurred", "variance_amount", "within_tolerance",
    "status", "error_type", "remark", "data_load_timestamp",
]
RECON_NUMERIC = {"itd_net_incurred", "txn_sum_net_incurred", "variance_amount"}

FINDINGS_COLUMNS = [
    "tpa_code", "claim_number", "itd_net_incurred", "txn_sum_net_incurred", "variance_amount",
    "error_type", "rule_id", "evidence_summary", "supporting_tables_checked", "remark",
    "hitl_override_flag", "source", "needs_attention", "review_round",
]
FINDINGS_NUMERIC = {"itd_net_incurred", "txn_sum_net_incurred", "variance_amount", "review_round"}

_FORMULA_START = ("=", "+", "-", "@")


def _cell(value, numeric: bool) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (list, tuple)):
        value = ", ".join(str(v) for v in value)
    if numeric and isinstance(value, (int, float)):
        return f"{float(value):.2f}" if isinstance(value, float) else str(value)
    text = str(value)
    if not numeric and text.startswith(_FORMULA_START):
        text = "'" + text
    return text


def _write(path: Path, columns: list[str], numeric: set[str], rows: list[dict]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_cell(row.get(c), c in numeric) for c in columns])
    return path


def write_reconciliation_csv(path, rows: list[dict]) -> Path:
    """reconciliation_result.csv: every claim in scope. Reconciled rows keep error_type and remark empty."""
    cleaned = []
    for row in rows:
        row = dict(row)
        if row.get("status") == "Reconciled":
            row["error_type"] = ""
            row["remark"] = ""
        cleaned.append(row)
    return _write(Path(path), RECON_COLUMNS, RECON_NUMERIC, cleaned)


def write_findings_csv(path, rows: list[dict]) -> Path:
    """investigation_findings.csv: exceptions only. Header only when there are no exceptions."""
    return _write(Path(path), FINDINGS_COLUMNS, FINDINGS_NUMERIC, rows)


def read_csv_back(path) -> pd.DataFrame:
    """Read a CSV as text so nothing like 'NA' turns into a missing value."""
    return pd.read_csv(path, dtype=str, keep_default_na=False)
