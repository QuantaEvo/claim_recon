import pandas as pd
import pytest

from agents.artifacts import (
    RECON_COLUMNS,
    read_csv_back,
    write_findings_csv,
    write_reconciliation_csv,
)
from agents.reconciliation_agent import reconcile_scope
from app import settings

GROUND_TRUTH = settings.ROOT / "data" / "generated" / "ground_truth.csv"
SCOPES = [(tpa, client) for tpa in ("TPA01", "TPA02", "TPA03") for client in ("CL100", "CL200")]


@pytest.fixture(scope="module")
def reference(postgres_up):
    return reconcile_scope("TPA01", "CL100", 5.00)


@pytest.fixture(scope="module")
def ground_truth():
    df = pd.read_csv(GROUND_TRUTH, dtype=str, keep_default_na=False)
    df["variance_amount"] = df["variance_amount"].astype(float)
    return df


def test_reference_scope_counts(reference):
    assert reference["summary"]["total_claims"] == 353
    assert reference["summary"]["exception_count"] == 43
    assert reference["summary"]["reconciled_count"] == 310
    assert len(reference["rows"]) == 353
    assert len(reference["exceptions"]) == 43


def test_summary_metrics(reference):
    s = reference["summary"]
    assert s["reconciliation_rate_pct"] == round(310 / 353 * 100, 1)
    exc = [r for r in reference["rows"] if r["status"] != "Reconciled"]
    assert s["total_abs_variance"] == round(sum(abs(r["variance_amount"]) for r in exc), 2)
    assert s["net_variance"] == round(sum(r["variance_amount"] for r in exc), 2)


def test_reconciled_rows_have_empty_error_type_and_remark(reference):
    reconciled = [r for r in reference["rows"] if r["status"] == "Reconciled"]
    assert reconciled
    for r in reconciled:
        assert r["error_type"] == "" and r["remark"] == ""
        assert r["within_tolerance"] is True


def test_exceptions_come_first_then_by_absolute_variance(reference):
    statuses = [r["status"] for r in reference["rows"]]
    first_ok = statuses.index("Reconciled")
    assert all(s == "Not Reconciled" for s in statuses[:first_ok])
    exc_abs = [abs(r["variance_amount"]) for r in reference["rows"][:first_ok]]
    assert exc_abs == sorted(exc_abs, reverse=True)


def test_csv_column_order(reference, tmp_path):
    path = write_reconciliation_csv(tmp_path / "reconciliation_result.csv", reference["rows"])
    header = path.read_text(encoding="utf-8").splitlines()[0].split(",")
    assert header == RECON_COLUMNS == [
        "tpa_code", "claim_number", "claimant_number", "client_code", "claimant_name", "policy_number",
        "accident_date", "itd_net_incurred", "txn_sum_net_incurred", "variance_amount", "within_tolerance",
        "status", "error_type", "remark", "data_load_timestamp",
    ]


def test_csv_text_cells_are_formula_safe_and_numbers_are_not(tmp_path):
    row = {c: "" for c in RECON_COLUMNS}
    row.update({
        "tpa_code": "TPA01", "claim_number": "CLM-1", "claimant_name": "=HYPERLINK(\"x\")",
        "policy_number": "+POL", "client_code": "@CL", "status": "Not Reconciled",
        "variance_amount": -12.5, "itd_net_incurred": 0.0, "txn_sum_net_incurred": 12.5,
        "within_tolerance": False,
    })
    path = write_reconciliation_csv(tmp_path / "r.csv", [row])
    back = read_csv_back(path).iloc[0]
    assert back["claimant_name"] == "'=HYPERLINK(\"x\")"
    assert back["policy_number"] == "'+POL"
    assert back["client_code"] == "'@CL"
    assert back["variance_amount"] == "-12.50"
    assert back["within_tolerance"] == "False"


def test_read_back_keeps_text_like_NA_as_text(tmp_path):
    row = {c: "" for c in RECON_COLUMNS}
    row.update({"claimant_name": "NA"})
    path = write_reconciliation_csv(tmp_path / "r.csv", [row])
    assert read_csv_back(path).iloc[0]["claimant_name"] == "NA"


def test_empty_findings_csv_has_header_only(tmp_path):
    path = write_findings_csv(tmp_path / "f.csv", [])
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("tpa_code,claim_number,")


def test_every_claim_matches_ground_truth_in_all_six_scopes(ground_truth, postgres_up):
    problems = []
    for tpa, client in SCOPES:
        expected = ground_truth[(ground_truth["tpa_code"] == tpa) & (ground_truth["client_code"] == client)]
        out = reconcile_scope(tpa, client, 5.00)
        actual = {r["claim_number"]: r for r in out["rows"]}

        if len(actual) != len(expected):
            problems.append(f"{tpa}/{client}: {len(actual)} claims, expected {len(expected)}")
        for _, exp in expected.iterrows():
            got = actual.get(exp["claim_number"])
            if got is None:
                problems.append(f"{tpa}/{client}: missing {exp['claim_number']}")
                continue
            if got["status"] != exp["expected_status"]:
                problems.append(f"{exp['claim_number']}: status {got['status']} != {exp['expected_status']}")
            if abs(float(got["variance_amount"]) - exp["variance_amount"]) > 0.01:
                problems.append(f"{exp['claim_number']}: variance {got['variance_amount']} != {exp['variance_amount']}")
    assert problems == [], problems[:20]
