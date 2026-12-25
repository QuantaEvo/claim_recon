import pandas as pd
import pytest

from agents.rule_engine import ERROR_TYPES, RULE_ID_BY_TYPE, build_remark, classify
from app import settings

GROUND_TRUTH = settings.ROOT / "data" / "generated" / "ground_truth.csv"


def _ground_truth() -> pd.DataFrame:
    df = pd.read_csv(GROUND_TRUTH, dtype=str, keep_default_na=False)
    df["variance_amount"] = df["variance_amount"].astype(float)
    return df


def _exceptions() -> pd.DataFrame:
    df = _ground_truth()
    return df[df["expected_status"] == "Not Reconciled"].reset_index(drop=True)


# ---- pure tests (no database) ----------------------------------------------

def test_remark_layout_for_higher_and_lower():
    higher = build_remark("Cause.", "Evidence.", 33.31, "Do it.")
    assert higher == ("Root cause: Cause. | Evidence: Evidence. | "
                      "Impact: ITD is $33.31 higher than transactions | Action: Do it.")
    lower = build_remark("Cause.", "Evidence.", -1234.5, "Do it.")
    assert "Impact: ITD is $1,234.50 lower than transactions" in lower


def test_remark_collapses_line_breaks():
    text = build_remark("A\nB", "C\r\nD\n\nE", 10, "F\nG")
    assert "\n" not in text and "\r" not in text
    assert "Root cause: A B | Evidence: C D E" in text


def test_every_error_type_has_a_fixed_rule_or_none():
    assert set(ERROR_TYPES) == set(RULE_ID_BY_TYPE) | {"ERR_UNCLASSIFIED"}


def test_ground_truth_has_the_planted_120_exceptions():
    assert len(_exceptions()) == 120


# ---- database tests: the rule engine against all planted exceptions ----------

@pytest.fixture(scope="module")
def results(postgres_up):
    out = []
    for _, row in _exceptions().iterrows():
        claim = {
            "tpa_code": row["tpa_code"],
            "claim_number": row["claim_number"],
            "client_code": row["client_code"],
            "variance_amount": row["variance_amount"],
        }
        out.append((row, classify(claim)))
    return out


def test_all_120_exceptions_match_ground_truth(results):
    wrong = [(row["claim_number"], row["expected_error_type"], res["error_type"])
             for row, res in results if res["error_type"] != row["expected_error_type"]]
    assert wrong == [], f"{len(wrong)} wrong: {wrong[:10]}"
    assert len(results) == 120


def test_expected_variance_equals_actual_for_rules_1_to_6(results):
    checked = 0
    for row, res in results:
        if res["rule_id"] in {"RULE_001", "RULE_002", "RULE_003", "RULE_004", "RULE_005", "RULE_006"}:
            checked += 1
            assert res["expected_variance"] is not None, row["claim_number"]
            assert abs(res["expected_variance"] - res["actual_variance"]) <= 0.01, row["claim_number"]
            assert res["expected_variance_mismatch"] is False, row["claim_number"]
    assert checked > 0


def test_rounding_rule_has_no_expected_variance_and_no_ids(results):
    for row, res in results:
        if res["error_type"] == "ERR_ROUNDING_FX":
            assert res["rule_id"] == "RULE_007"
            assert res["expected_variance"] is None
            assert res["evidence_ids"] == []


def test_remark_uses_the_fixed_layout(results):
    for row, res in results:
        assert res["remark"].startswith("Root cause: ")
        assert " | Evidence: " in res["remark"]
        assert " | Impact: ITD is $" in res["remark"]
        assert res["remark"].endswith(res["recommended_action"])


def test_unclassified_is_used_when_nothing_fires(postgres_up):
    # A claim with no ITD row and no transactions in the scope fires no rule.
    res = classify({"tpa_code": "TPA01", "claim_number": "NO-SUCH-CLAIM",
                    "client_code": "CL100", "variance_amount": 500.0})
    assert res["error_type"] == "ERR_UNCLASSIFIED"
    assert res["rule_id"] is None
    assert res["expected_variance"] is None
    assert set(res["rules_checked"]) == {f"RULE_00{i}" for i in range(1, 8)}
