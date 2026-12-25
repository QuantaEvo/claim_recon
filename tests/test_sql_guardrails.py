import pytest

from tools.sql_investigation_tools import (
    MAX_ROWS,
    build_wrapped_sql,
    run_readonly_query,
    validate_readonly_sql,
)

GOOD = "SELECT claim_number FROM claim_itd_summary WHERE tpa_code = %(tpa_code)s"


def test_plain_select_is_accepted():
    assert validate_readonly_sql(GOOD) == GOOD


def test_with_query_and_lowercase_are_accepted():
    assert validate_readonly_sql("with x as (select 1) select * from x")


def test_leading_whitespace_is_allowed():
    assert validate_readonly_sql("   " + GOOD).startswith("SELECT")


def test_column_names_that_contain_keywords_are_allowed():
    assert validate_readonly_sql("SELECT updated_at, is_done, dotted FROM t")


@pytest.mark.parametrize("sql", [
    "", "   ", "DELETE FROM claim_itd_summary", "INSERT INTO x VALUES (1)", "UPDATE x SET a = 1",
    "SHOW ALL",
])
def test_non_select_start_is_rejected(sql):
    with pytest.raises(ValueError):
        validate_readonly_sql(sql)


@pytest.mark.parametrize("token", [";", "--", "/*"])
def test_forbidden_tokens_are_rejected(token):
    with pytest.raises(ValueError):
        validate_readonly_sql(f"SELECT 1 {token} x")


@pytest.mark.parametrize("word", [
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "GRANT", "REVOKE",
    "COPY", "EXECUTE", "CALL", "DO", "MERGE", "CREATE",
])
def test_forbidden_keywords_are_rejected_on_word_boundaries(word):
    with pytest.raises(ValueError):
        validate_readonly_sql(f"SELECT 1 FROM t WHERE x = 1 AND {word.lower()} = 2")


def test_hidden_keyword_after_select_is_rejected():
    with pytest.raises(ValueError):
        validate_readonly_sql("SELECT 1 FROM t WHERE 1=1 UNION ALL DELETE FROM t")


def test_wrapper_caps_rows_at_100_by_default():
    assert build_wrapped_sql(GOOD) == f"SELECT * FROM ({GOOD}) q LIMIT {MAX_ROWS}"
    assert MAX_ROWS == 100


def test_wrapper_accepts_a_higher_limit_for_reconciliation():
    assert build_wrapped_sql(GOOD, 10000).endswith("LIMIT 10000")


def test_guardrail_runs_before_any_database_call():
    # No database is needed: a forbidden query must fail validation first.
    with pytest.raises(ValueError):
        run_readonly_query("DELETE FROM claim_itd_summary")


def test_real_query_runs_and_is_capped_at_100(postgres_up):
    rows = run_readonly_query("SELECT claim_number FROM claim_itd_summary")
    assert len(rows) == 100


def test_real_query_with_parameters(postgres_up):
    rows = run_readonly_query(
        "SELECT claim_number FROM claim_itd_summary WHERE tpa_code = %(tpa)s AND claim_number = %(c)s",
        {"tpa": "TPA01", "c": "CLM-000001"},
    )
    assert len(rows) <= 1
