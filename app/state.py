"""Graph state. JSON primitives only: money as float rounded to 2 places, dates as ISO strings."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import TypedDict


class ExceptionRecord(TypedDict):
    tpa_code: str; claim_number: str; client_code: str
    claimant_number: str | None; claimant_name: str | None
    policy_number: str | None; accident_date: str | None
    itd_net_incurred: float; txn_sum_net_incurred: float; variance_amount: float
    status: str
    error_type: str; rule_id: str | None; remark: str
    evidence_summary: str; supporting_tables_checked: list[str]
    source: str                 # "LLM" or "RULE_ENGINE"
    engine_error_type: str      # what the rule engine says
    needs_attention: bool
    attention_reason: str
    original_error_type: str    # before any human edit
    hitl_override_flag: bool
    review_round: int


class ReconciliationState(TypedDict, total=False):
    run_id: str; tpa_code: str; client_code: str; tolerance_limit: float
    output_dir: str
    selected_models: dict       # {"investigation": {...}, "reporting": {...}}
    reconciliation_summary: dict
    recon_csv_path: str
    exceptions_list: list[ExceptionRecord]
    investigation_results: list[ExceptionRecord]
    claims_to_investigate: list[str]   # claim numbers; all on round 1, chosen ones later
    review_round: int
    hitl_status: str            # PENDING, APPROVED, REJECTED, SKIPPED
    hitl_feedback: str
    review_decision: dict       # raw resume payload
    reviewed_by: str
    report_paths: dict
    current_step: str
    errors: list[str]


def json_safe(value):
    """Convert DB values to JSON primitives: Decimal -> float (2 dp), dates -> ISO strings."""
    if isinstance(value, Decimal):
        return round(float(value), 2)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    if isinstance(value, float):
        return round(value, 2)
    return value
