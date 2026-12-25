"""All run-table reads and writes. Graph nodes and the run manager use this through an injected
object, so tests can use an in-memory fake. Every write is an upsert or an idempotent UPDATE (spec 6).

Run tables (reconciliation_runs, reconciliation_exceptions, hitl_review_log) use app_pool(). The
read-only role is revoked from them (sql/02), so only the claim evidence and scope reads use readonly_pool().
"""
from __future__ import annotations

from datetime import datetime, timezone

from psycopg.types.json import Jsonb

import app.settings  # noqa: F401  (must load before any langgraph or langchain import)
from app.db import app_pool, readonly_pool
from app.state import json_safe


def _now() -> datetime:
    return datetime.now(timezone.utc)


class PgStore:
    # ---- runs -----------------------------------------------------------------

    def upsert_run(self, run_id: str, tpa_code: str, client_code: str, tolerance: float,
                   investigation_model: str, reporting_model: str, output_folder: str) -> None:
        # started_at is kept on conflict, so a repeated supervisor step does not move it.
        with app_pool().connection() as conn:
            conn.execute(
                "INSERT INTO reconciliation_runs (run_id, tpa_code, client_code, tolerance_limit, "
                "investigation_model, reporting_model, status, output_folder, started_at) "
                "VALUES (%(run_id)s, %(tpa)s, %(client)s, %(tol)s, %(inv)s, %(rep)s, 'RUNNING', %(folder)s, %(now)s) "
                "ON CONFLICT (run_id) DO UPDATE SET status = EXCLUDED.status, "
                "tolerance_limit = EXCLUDED.tolerance_limit, investigation_model = EXCLUDED.investigation_model, "
                "reporting_model = EXCLUDED.reporting_model, output_folder = EXCLUDED.output_folder",
                {"run_id": run_id, "tpa": tpa_code, "client": client_code, "tol": tolerance,
                 "inv": investigation_model, "rep": reporting_model, "folder": output_folder, "now": _now()})

    def set_run_status(self, run_id: str, status: str, completed: bool = False) -> None:
        with app_pool().connection() as conn:
            conn.execute(
                "UPDATE reconciliation_runs SET status = %(status)s, "
                "completed_at = CASE WHEN %(completed)s THEN %(now)s ELSE completed_at END "
                "WHERE run_id = %(run_id)s",
                {"status": status, "completed": completed, "now": _now(), "run_id": run_id})

    def update_counts(self, run_id: str, total: int, reconciled: int, exceptions: int) -> None:
        with app_pool().connection() as conn:
            conn.execute(
                "UPDATE reconciliation_runs SET total_claims = %s, reconciled_count = %s, exception_count = %s "
                "WHERE run_id = %s", (total, reconciled, exceptions, run_id))

    def get_run(self, run_id: str) -> dict | None:
        with app_pool().connection() as conn:
            row = conn.execute("SELECT * FROM reconciliation_runs WHERE run_id = %s", (run_id,)).fetchone()
        return json_safe(row) if row else None

    def list_runs(self) -> list[dict]:
        with app_pool().connection() as conn:
            rows = conn.execute("SELECT * FROM reconciliation_runs ORDER BY started_at DESC").fetchall()
        return [json_safe(r) for r in rows]

    def scope_exists(self, tpa_code: str, client_code: str) -> bool:
        with readonly_pool().connection() as conn:
            row = conn.execute(
                "SELECT 1 AS found FROM claim_itd_summary WHERE tpa_code = %s AND client_code = %s LIMIT 1",
                (tpa_code, client_code)).fetchone()
        return row is not None

    def list_scopes(self) -> list[dict]:
        with readonly_pool().connection() as conn:
            rows = conn.execute(
                "SELECT DISTINCT tpa_code, client_code FROM claim_itd_summary ORDER BY tpa_code, client_code"
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- exceptions -----------------------------------------------------------

    def upsert_exceptions(self, run_id: str, records: list[dict]) -> None:
        """Writes the investigation fields. HITL status columns are not touched here."""
        sql = (
            "INSERT INTO reconciliation_exceptions (run_id, tpa_code, claim_number, itd_net_incurred, "
            "txn_sum_net_incurred, variance_amount, rule_id, evidence_json, error_type, remark, evidence_summary, "
            "supporting_tables_checked, hitl_override_flag, original_error_type, investigation_source, "
            "needs_attention, review_round) "
            "VALUES (%(run_id)s, %(tpa)s, %(claim)s, %(itd)s, %(txn)s, %(var)s, %(rule)s, %(evidence)s, %(etype)s, "
            "%(remark)s, %(summary)s, %(tables)s, %(override)s, %(orig)s, %(source)s, %(attn)s, %(round)s) "
            "ON CONFLICT (run_id, tpa_code, claim_number) DO UPDATE SET "
            "itd_net_incurred = EXCLUDED.itd_net_incurred, txn_sum_net_incurred = EXCLUDED.txn_sum_net_incurred, "
            "variance_amount = EXCLUDED.variance_amount, rule_id = EXCLUDED.rule_id, "
            "evidence_json = EXCLUDED.evidence_json, error_type = EXCLUDED.error_type, remark = EXCLUDED.remark, "
            "evidence_summary = EXCLUDED.evidence_summary, supporting_tables_checked = EXCLUDED.supporting_tables_checked, "
            "hitl_override_flag = EXCLUDED.hitl_override_flag, original_error_type = EXCLUDED.original_error_type, "
            "investigation_source = EXCLUDED.investigation_source, needs_attention = EXCLUDED.needs_attention, "
            "review_round = EXCLUDED.review_round"
        )
        with app_pool().connection() as conn:
            for r in records:
                conn.execute(sql, {
                    "run_id": run_id, "tpa": r["tpa_code"], "claim": r["claim_number"],
                    "itd": r["itd_net_incurred"], "txn": r["txn_sum_net_incurred"],
                    "var": r["variance_amount"], "rule": r.get("rule_id"),
                    "evidence": Jsonb({"attention_reason": r.get("attention_reason", ""),
                                       "engine_error_type": r.get("engine_error_type", "")}),
                    "etype": r["error_type"], "remark": r["remark"],
                    "summary": r.get("evidence_summary", ""),
                    "tables": list(r.get("supporting_tables_checked") or []),
                    "override": bool(r.get("hitl_override_flag", False)),
                    "orig": r.get("original_error_type"), "source": r.get("source", "LLM"),
                    "attn": bool(r.get("needs_attention", False)), "round": int(r.get("review_round", 1)),
                })

    def set_review_status(self, run_id: str, claim_numbers: list[str], status: str,
                          reviewed_by: str | None) -> None:
        if not claim_numbers:
            return
        with app_pool().connection() as conn:
            conn.execute(
                "UPDATE reconciliation_exceptions SET hitl_status = %s, hitl_reviewed_by = %s, hitl_updated_at = %s "
                "WHERE run_id = %s AND claim_number = ANY(%s)",
                (status, reviewed_by, _now(), run_id, list(claim_numbers)))

    def reset_for_reinvestigation(self, run_id: str, claim_numbers: list[str]) -> None:
        """A re-investigated claim returns to PENDING with reviewer fields cleared (spec 9)."""
        if not claim_numbers:
            return
        with app_pool().connection() as conn:
            conn.execute(
                "UPDATE reconciliation_exceptions SET hitl_status = 'PENDING', hitl_reviewed_by = NULL, "
                "hitl_updated_at = NULL WHERE run_id = %s AND claim_number = ANY(%s)",
                (run_id, list(claim_numbers)))

    def get_exception(self, run_id: str, claim_number: str) -> dict | None:
        with app_pool().connection() as conn:
            row = conn.execute(
                "SELECT * FROM reconciliation_exceptions WHERE run_id = %s AND claim_number = %s",
                (run_id, claim_number)).fetchone()
        return json_safe(row) if row else None

    # ---- review log -----------------------------------------------------------

    def log_review(self, run_id: str, review_round: int, action: str, reviewed_by: str, feedback: str,
                   claim_numbers: list[str]) -> None:
        with app_pool().connection() as conn:
            conn.execute(
                "INSERT INTO hitl_review_log (run_id, review_round, action, reviewed_by, feedback, claim_numbers, "
                "reviewed_at) VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (run_id, review_round) DO UPDATE SET action = EXCLUDED.action, "
                "reviewed_by = EXCLUDED.reviewed_by, feedback = EXCLUDED.feedback, "
                "claim_numbers = EXCLUDED.claim_numbers, reviewed_at = EXCLUDED.reviewed_at",
                (run_id, review_round, action, reviewed_by, feedback, list(claim_numbers), _now()))

    def list_review_rounds(self, run_id: str) -> list[dict]:
        with app_pool().connection() as conn:
            rows = conn.execute(
                "SELECT review_round, action, reviewed_by, feedback, claim_numbers FROM hitl_review_log "
                "WHERE run_id = %s ORDER BY review_round", (run_id,)).fetchall()
        return [json_safe(r) for r in rows]

    # ---- claim evidence (for the Streamlit detail panel) ----------------------

    def claim_evidence(self, tpa_code: str, claim_number: str) -> dict:
        p = {"tpa": tpa_code, "claim": claim_number}
        with readonly_pool().connection() as conn:
            itd = conn.execute("SELECT * FROM claim_itd_summary WHERE tpa_code = %(tpa)s AND claim_number = %(claim)s",
                               p).fetchone()
            txns = conn.execute(
                "SELECT * FROM claim_transactions WHERE tpa_code = %(tpa)s AND claim_number = %(claim)s "
                "ORDER BY transaction_date, transaction_id", p).fetchall()
            batch_ids = sorted({t["batch_id"] for t in txns})
            batches = conn.execute("SELECT * FROM etl_batch_log WHERE batch_id = ANY(%s) ORDER BY batch_id",
                                   (batch_ids,)).fetchall() if batch_ids else []
            adjustments = conn.execute(
                "SELECT * FROM claim_adjustments_audit WHERE tpa_code = %(tpa)s AND claim_number = %(claim)s "
                "ORDER BY adjusted_at, adjustment_id", p).fetchall()
        return {"itd_row": json_safe(itd) if itd else None,
                "transactions": [json_safe(r) for r in txns],
                "batches": [json_safe(r) for r in batches],
                "adjustments": [json_safe(r) for r in adjustments]}
