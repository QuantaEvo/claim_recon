import os

import psycopg
import pytest

from app import db

pytestmark = pytest.mark.usefixtures("postgres_up")

HITL_COLUMNS = {
    "evidence_summary", "supporting_tables_checked", "hitl_override_flag",
    "original_error_type", "investigation_source", "needs_attention", "review_round",
}
HITL_LOG_COLUMNS = {
    "run_id", "review_round", "action", "reviewed_by", "feedback", "claim_numbers", "reviewed_at",
}


def test_both_pools_connect():
    for pool in (db.app_pool(), db.readonly_pool()):
        assert pool.wait(timeout=15) is None
        with pool.connection() as conn:
            assert conn.execute("SELECT 1 AS one").fetchone()["one"] == 1


def test_readonly_pool_uses_the_readonly_role():
    with db.readonly_pool().connection() as conn:
        assert conn.execute("SELECT current_user AS u").fetchone()["u"] == os.environ["RECON_READONLY_USER"]


def test_readonly_role_cannot_write():
    with db.readonly_pool().connection() as conn:
        with pytest.raises((psycopg.errors.InsufficientPrivilege, psycopg.errors.ReadOnlySqlTransaction)):
            conn.execute("UPDATE claim_itd_summary SET net_incurred = net_incurred WHERE FALSE")


def test_hitl_columns_and_review_log_exist():
    with db.app_pool().connection() as conn:
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'reconciliation_exceptions'"
        ).fetchall()
        exception_cols = {r["column_name"] for r in rows}
        log_rows = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'hitl_review_log'"
        ).fetchall()
        log_cols = {r["column_name"] for r in log_rows}
    assert HITL_COLUMNS <= exception_cols, f"missing columns: {HITL_COLUMNS - exception_cols}"
    assert HITL_LOG_COLUMNS <= log_cols, f"missing columns: {HITL_LOG_COLUMNS - log_cols}"
