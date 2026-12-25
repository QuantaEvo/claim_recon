"""Reconciliation Agent (no LLM). Runs the sql/05 check for one TPA/client scope, adds
data_load_timestamp, classifies each exception with the rule engine and builds the summary.
"""
from __future__ import annotations

from decimal import Decimal

import app.settings  # noqa: F401  (must load before any langgraph or langchain import)
from agents.artifacts import RECON_COLUMNS
from agents.rule_engine import classify
from tools.sql_investigation_tools import run_readonly_query

# sql/05_reconciliation_query.sql with its hard-coded scope replaced by named parameters, and
# data_load_timestamp added. Only POSTED transactions are summed.
RECON_SQL = """
WITH params AS (
    SELECT %(tpa_code)s::varchar  AS tpa_code,
           %(client_code)s::varchar AS client_code,
           %(tolerance)s::numeric   AS tolerance_limit
),
itd AS (
    SELECT s.tpa_code, s.claim_number, s.claimant_number, s.client_code,
           s.claimant_name, s.policy_number, s.accident_date,
           s.net_incurred AS itd_net_incurred,
           s.data_load_timestamp AS itd_load_ts
      FROM claim_itd_summary s
      JOIN params p ON s.tpa_code = p.tpa_code AND s.client_code = p.client_code
),
txn AS (
    SELECT t.tpa_code, t.claim_number,
           SUM(t.net_incurred)    AS txn_sum_net_incurred,
           MIN(t.claimant_number) AS txn_claimant_number,
           MIN(t.client_code)     AS txn_client_code,
           MIN(t.claimant_name)   AS txn_claimant_name,
           MIN(t.policy_number)   AS txn_policy_number,
           MIN(t.accident_date)   AS txn_accident_date,
           MAX(t.data_load_timestamp) AS txn_load_ts
      FROM claim_transactions t
      JOIN params p ON t.tpa_code = p.tpa_code AND t.client_code = p.client_code
     WHERE t.transaction_status = 'POSTED'
     GROUP BY t.tpa_code, t.claim_number
),
joined AS (
    SELECT COALESCE(i.tpa_code, t.tpa_code)                    AS tpa_code,
           COALESCE(i.claim_number, t.claim_number)            AS claim_number,
           COALESCE(i.claimant_number, t.txn_claimant_number)  AS claimant_number,
           COALESCE(i.client_code, t.txn_client_code)          AS client_code,
           COALESCE(i.claimant_name, t.txn_claimant_name)      AS claimant_name,
           COALESCE(i.policy_number, t.txn_policy_number)      AS policy_number,
           COALESCE(i.accident_date, t.txn_accident_date)      AS accident_date,
           ROUND(COALESCE(i.itd_net_incurred, 0), 2)           AS itd_net_incurred,
           ROUND(COALESCE(t.txn_sum_net_incurred, 0), 2)       AS txn_sum_net_incurred,
           COALESCE(i.itd_load_ts, t.txn_load_ts)              AS data_load_timestamp
      FROM itd i
      FULL OUTER JOIN txn t
        ON i.tpa_code = t.tpa_code AND i.claim_number = t.claim_number
),
scored AS (
    SELECT j.*,
           ROUND(j.itd_net_incurred - j.txn_sum_net_incurred, 2) AS variance_amount
      FROM joined j
)
SELECT sc.tpa_code,
       sc.claim_number,
       sc.claimant_number,
       sc.client_code,
       sc.claimant_name,
       sc.policy_number,
       sc.accident_date,
       sc.itd_net_incurred,
       sc.txn_sum_net_incurred,
       sc.variance_amount,
       ABS(sc.variance_amount) <= p.tolerance_limit AS within_tolerance,
       CASE WHEN ABS(sc.variance_amount) <= p.tolerance_limit
            THEN 'Reconciled' ELSE 'Not Reconciled' END AS status,
       sc.data_load_timestamp
  FROM scored sc
  CROSS JOIN params p
 ORDER BY status ASC,
          ABS(sc.variance_amount) DESC
"""

MAX_SCOPE_ROWS = 10000  # the only query allowed more than the default 100 rows


def fetch_scope_rows(tpa_code: str, client_code: str, tolerance: float) -> list[dict]:
    return run_readonly_query(
        RECON_SQL,
        {"tpa_code": tpa_code, "client_code": client_code, "tolerance": str(Decimal(str(tolerance)))},
        max_rows=MAX_SCOPE_ROWS,
    )


def summarize(rows: list[dict]) -> dict:
    total = len(rows)
    reconciled = sum(1 for r in rows if r["status"] == "Reconciled")
    exception_rows = [r for r in rows if r["status"] != "Reconciled"]
    return {
        "total_claims": total,
        "reconciled_count": reconciled,
        "exception_count": len(exception_rows),
        "reconciliation_rate_pct": round(reconciled / total * 100, 1) if total else 0.0,
        "total_abs_variance": round(sum(abs(float(r["variance_amount"])) for r in exception_rows), 2),
        "net_variance": round(sum(float(r["variance_amount"]) for r in exception_rows), 2),
    }


def reconcile_scope(tpa_code: str, client_code: str, tolerance: float) -> dict:
    """Returns {"rows": CSV rows in spec order, "exceptions": ExceptionRecord list, "summary": dict}."""
    if float(tolerance) < 0:
        raise ValueError("tolerance must be 0 or more")

    rows: list[dict] = []
    exceptions: list[dict] = []
    for raw in fetch_scope_rows(tpa_code, client_code, tolerance):
        row = {col: raw.get(col) for col in RECON_COLUMNS}
        row["within_tolerance"] = bool(raw["within_tolerance"])
        row["error_type"] = ""
        row["remark"] = ""

        if raw["status"] != "Reconciled":
            engine = classify({
                "tpa_code": raw["tpa_code"],
                "claim_number": raw["claim_number"],
                "client_code": raw["client_code"],
                "variance_amount": raw["variance_amount"],
            })
            row["error_type"] = engine["error_type"]
            row["remark"] = engine["remark"]
            exceptions.append({
                "tpa_code": raw["tpa_code"],
                "claim_number": raw["claim_number"],
                "client_code": raw["client_code"],
                "claimant_number": raw["claimant_number"],
                "claimant_name": raw["claimant_name"],
                "policy_number": raw["policy_number"],
                "accident_date": raw["accident_date"],
                "itd_net_incurred": raw["itd_net_incurred"],
                "txn_sum_net_incurred": raw["txn_sum_net_incurred"],
                "variance_amount": raw["variance_amount"],
                "status": raw["status"],
                "error_type": engine["error_type"],
                "rule_id": engine["rule_id"],
                "remark": engine["remark"],
                "evidence_summary": engine["evidence"],
                "supporting_tables_checked": engine["supporting_tables_checked"],
                "source": "RULE_ENGINE",
                "engine_error_type": engine["error_type"],
                "needs_attention": False,
                "attention_reason": "",
                "original_error_type": engine["error_type"],
                "hitl_override_flag": False,
                "review_round": 1,
            })
        rows.append(row)

    return {"rows": rows, "exceptions": exceptions, "summary": summarize(rows)}
