"""The run-table SQL in app/store.py against the real database. Creates its own run and removes it."""
import pytest

import app.settings  # noqa: F401  (must be the first import of langgraph-related code)
from agents.supervisor_agent import new_run_id
from app.db import app_pool
from app.store import PgStore


def _record(claim, error_type, variance):
    return {"tpa_code": "TPA01", "claim_number": claim, "itd_net_incurred": 100.0 + variance,
            "txn_sum_net_incurred": 100.0, "variance_amount": variance, "rule_id": None,
            "error_type": error_type, "remark": "Root cause: x | Evidence: y | Impact: z | Action: w",
            "evidence_summary": "y", "supporting_tables_checked": ["claim_transactions"],
            "hitl_override_flag": False, "original_error_type": error_type, "source": "LLM",
            "needs_attention": False, "attention_reason": "", "engine_error_type": error_type,
            "review_round": 1}


@pytest.mark.usefixtures("postgres_up")
def test_run_table_writes_and_reads_round_trip(tmp_path):
    store = PgStore()
    run_id = new_run_id()
    try:
        store.upsert_run(run_id, "TPA01", "CL100", 5.0, "claude-haiku-5-5", "claude-haiku-5-5", str(tmp_path))
        store.update_counts(run_id, 10, 8, 2)
        store.upsert_exceptions(run_id, [_record("CLM-T1", "ERR_DUP_TXN", 40.0),
                                         _record("CLM-T2", "ERR_MANUAL_ADJ", -12.5)])
        store.set_review_status(run_id, ["CLM-T1"], "OVERRIDDEN", "BSA Test")
        store.set_review_status(run_id, ["CLM-T2"], "APPROVED", "BSA Test")
        store.log_review(run_id, 1, "APPROVE", "BSA Test", "", [])

        t1 = store.get_exception(run_id, "CLM-T1")
        assert t1["hitl_status"] == "OVERRIDDEN" and t1["hitl_reviewed_by"] == "BSA Test"
        assert t1["supporting_tables_checked"] == ["claim_transactions"]

        store.reset_for_reinvestigation(run_id, ["CLM-T2"])
        t2 = store.get_exception(run_id, "CLM-T2")
        assert t2["hitl_status"] == "PENDING" and t2["hitl_reviewed_by"] is None

        store.upsert_exceptions(run_id, [_record("CLM-T1", "ERR_MANUAL_ADJ", 40.0)])   # re-upsert is harmless
        assert store.get_exception(run_id, "CLM-T1")["error_type"] == "ERR_MANUAL_ADJ"
        assert store.get_exception(run_id, "CLM-T1")["hitl_status"] == "OVERRIDDEN"

        rounds = store.list_review_rounds(run_id)
        assert [(r["review_round"], r["action"]) for r in rounds] == [(1, "APPROVE")]

        run = store.get_run(run_id)
        assert run["total_claims"] == 10 and run["exception_count"] == 2 and run["status"] == "RUNNING"
        store.set_run_status(run_id, "COMPLETED", completed=True)
        assert store.get_run(run_id)["status"] == "COMPLETED"
    finally:
        with app_pool().connection() as conn:
            conn.execute("DELETE FROM reconciliation_runs WHERE run_id = %s", (run_id,))
