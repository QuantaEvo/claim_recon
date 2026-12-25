"""Streamlit UI tests (spec 11). AppTest drives the real script against a fake run_manager, so no database
or model is used. Decision building and filter behaviour are tested as plain functions."""
from __future__ import annotations

import ast

import pytest
from streamlit.testing.v1 import AppTest

from app import run_manager
from ui import report_tab, review_tab, run_tab
from ui.display import escape_dollars, money
from tests.fakes import TPA, CLIENT

ROOT = run_manager.ROOT
APP = ROOT / "ui" / "streamlit_app.py"
RUN = "run_20261225_120000_abcdef12"
REPORT_FILES = ("result_csv", "findings_csv", "markdown", "html", "metadata")

SUMMARY = {"total_claims": 353, "reconciled_count": 350, "exception_count": 3,
           "reconciliation_rate_pct": 99.2, "total_abs_variance": 168.75, "net_variance": 78.0}


def finding(claim, error_type, variance, remark, attention=False):
    return {"claim_number": claim, "tpa_code": TPA, "client_code": CLIENT, "error_type": error_type,
            "remark": remark, "variance_amount": variance, "itd_net_incurred": 200.0 + variance,
            "txn_sum_net_incurred": 200.0, "needs_attention": attention,
            "attention_reason": "Rule engine and LLM disagree" if attention else "",
            "engine_error_type": error_type, "source": "LLM", "evidence_summary": "Evidence.",
            "rule_id": None, "supporting_tables_checked": [], "hitl_override_flag": False,
            "original_error_type": error_type, "review_round": 1}


FINDINGS = [
    finding("C1", "ERR_DUP_TXN", 120.5, "Duplicate posting on 2026-01-05."),
    finding("C2", "ERR_MANUAL_ADJ", -45.0, "Manual reserve change.", attention=True),
    finding("C3", "ERR_ROUNDING_FX", 3.25, "Rounding drift."),
]


def make_view(phase, run_id=RUN, **fields):
    view = {"run_id": run_id, "phase": phase, "values": {}, "payload": None, "progress": {}}
    view.update(fields)
    return view


def review_view(findings=FINDINGS, round_no=1):
    return make_view("AWAITING_REVIEW", values={"reconciliation_summary": SUMMARY},
                     payload={"run_id": RUN, "review_round": round_no, "exceptions": findings})


VIEWS = {
    "UNKNOWN": make_view("UNKNOWN"),
    "RUNNING": make_view("RUNNING", progress={"stage": "investigate", "investigated": 1, "total": 3,
                                              "total_claims": 353, "exception_count": 3}),
    "AWAITING_REVIEW": review_view(),
    "COMPLETED": make_view("COMPLETED", values={"reconciliation_summary": SUMMARY,
                                                "investigation_results": FINDINGS}),
    "FAILED": make_view("FAILED", progress={"stage": "failed", "error": "ValueError: boom"}),
    "INTERRUPTED": make_view("INTERRUPTED", values={"reconciliation_summary": SUMMARY}),
}


def all_files(markdown=b"# Report\n\nTotal $18,450.75 at 88.0%.\n"):
    return {"result_csv": b"a,b\n", "findings_csv": b"a,b\n", "markdown": markdown,
            "html": b"<html></html>", "metadata": b"{}"}


class FakeRunManager:
    """Same function names and return shapes as app.run_manager. Records every action."""

    def __init__(self):
        self.view = VIEWS["UNKNOWN"]
        self.calls: list[tuple] = []
        self.start_error: str | None = None
        self.resume_error: str | None = None
        self.files = all_files()

    def get_run_view(self, run_id):
        return self.view if run_id == RUN else make_view("UNKNOWN", run_id=run_id)

    def list_runs(self):
        return [{"run_id": RUN, "tpa_code": TPA, "client_code": CLIENT, "status": self.view["phase"],
                 "tolerance_limit": 5.0, "investigation_model": "claude-haiku-5-5",
                 "reporting_model": "claude-haiku-5-5", "started_at": "2026-12-25T12:00:00+00:00"}]

    def list_scopes(self):
        return [{"tpa_code": TPA, "client_code": CLIENT}]

    def start_run(self, tpa_code, client_code, tolerance, models):
        self.calls.append(("start_run", tpa_code, client_code, tolerance, models))
        if self.start_error:
            raise ValueError(self.start_error)
        return RUN

    def resume_run(self, run_id, decision):
        self.calls.append(("resume_run", run_id, decision))
        if self.resume_error:
            raise ValueError(self.resume_error)

    def continue_run(self, run_id):
        self.calls.append(("continue_run", run_id))

    def get_claim_detail(self, run_id, claim_number):
        return {"finding": None, "itd_row": {"claim_number": claim_number, "net_incurred": 200.0},
                "transactions": [], "batches": [], "adjustments": []}

    def get_report_files(self, run_id):
        return dict(self.files)


@pytest.fixture
def fake_rm(monkeypatch):
    fake = FakeRunManager()
    for name in ("get_run_view", "list_runs", "list_scopes", "start_run", "resume_run",
                 "continue_run", "get_claim_detail", "get_report_files"):
        monkeypatch.setattr(run_manager, name, getattr(fake, name))
    return fake


def open_app(fake, run_id=RUN):
    at = AppTest.from_file(str(APP), default_timeout=30)
    if run_id:
        at.query_params["run_id"] = run_id
    at.run()
    return at


def find_button(at, label):
    matches = [b for b in at.button if b.label == label]
    assert matches, f"no button named {label!r}; have {[b.label for b in at.button]}"
    return matches[0]


def texts(elements):
    return [e.value for e in elements]


# ---- decision building and filters (plain functions, no browser) ----------------------

def test_escape_dollars_escapes_every_dollar_sign():
    assert escape_dollars("Total $18,450.75 and $5") == "Total \\$18,450.75 and \\$5"


def test_money_puts_the_sign_first_and_escapes():
    assert money(18450.75) == "\\$18,450.75"
    assert money(-45) == "-\\$45.00"


def test_displayed_findings_filters_by_error_type_and_attention():
    assert [f["claim_number"] for f in review_tab.displayed_findings(FINDINGS, "ERR_DUP_TXN")] == ["C1"]
    assert [f["claim_number"] for f in review_tab.displayed_findings(FINDINGS, None, True)] == ["C2"]
    assert len(review_tab.displayed_findings(FINDINGS)) == 3


def test_editor_key_changes_with_displayed_claims_only():
    a = review_tab.editor_key(RUN, 1, ["C1"])
    assert a == review_tab.editor_key(RUN, 1, ["C1"])
    assert a != review_tab.editor_key(RUN, 1, ["C2"])          # same row count, different claim
    assert a != review_tab.editor_key(RUN, 2, ["C1"])          # new review round


def test_switching_filters_with_the_same_row_count_does_not_move_an_edit():
    edits: dict = {}
    # Filter 1 shows C1 only. The reviewer changes its remark.
    shown_1 = review_tab.displayed_findings(FINDINGS, "ERR_DUP_TXN")
    rows = review_tab.editor_rows(shown_1, edits).to_dict("records")
    rows[0]["remark"] = "Confirmed duplicate with TPA."
    review_tab.merge_editor_rows(edits, rows)

    # Filter 2 shows C2 only (same row count). Its table must show C2's own text, not C1's edit.
    shown_2 = review_tab.displayed_findings(FINDINGS, "ERR_MANUAL_ADJ")
    assert review_tab.editor_key(RUN, 1, [f["claim_number"] for f in shown_1]) != \
        review_tab.editor_key(RUN, 1, [f["claim_number"] for f in shown_2])
    shown_rows = review_tab.editor_rows(shown_2, edits).to_dict("records")
    assert shown_rows[0]["claim_number"] == "C2"
    assert shown_rows[0]["remark"] == "Manual reserve change."
    review_tab.merge_editor_rows(edits, shown_rows)

    # C1's edit is still there, and the decision includes it even though C1 is hidden now.
    assert edits["C1"]["remark"] == "Confirmed duplicate with TPA."
    decision = review_tab.build_decision("APPROVE", "Ana", "", FINDINGS, edits)
    assert decision["edited_rows"] == [{"claim_number": "C1", "error_type": "ERR_DUP_TXN",
                                        "remark": "Confirmed duplicate with TPA."}]


def test_approve_includes_only_changed_rows():
    edits = {
        "C1": {"error_type": "ERR_DUP_TXN", "remark": "Duplicate posting on 2026-01-05.  ", "send_back": False},
        "C2": {"error_type": "ERR_VOID_MISMATCH", "remark": "Manual reserve change.", "send_back": False},
        "C3": {"error_type": "ERR_ROUNDING_FX", "remark": "Rounding drift.", "send_back": True},
    }
    decision = review_tab.build_decision("APPROVE", "Ana", "Looks right", FINDINGS, edits)
    assert decision == {
        "action": "APPROVE", "reviewed_by": "Ana", "feedback": "Looks right",
        "edited_rows": [{"claim_number": "C2", "error_type": "ERR_VOID_MISMATCH",
                         "remark": "Manual reserve change."}],
        "claim_numbers": [],          # send-back checks are ignored on APPROVE
    }


def test_reject_lists_send_back_claims_in_finding_order_and_keeps_feedback():
    edits = {
        "C3": {"error_type": "ERR_ROUNDING_FX", "remark": "Rounding drift.", "send_back": True},
        "C1": {"error_type": "ERR_DUP_TXN", "remark": "Duplicate posting on 2026-01-05.", "send_back": True},
    }
    decision = review_tab.build_decision("REJECT", "Ana", "Check the FX rate.", FINDINGS, edits)
    assert decision["claim_numbers"] == ["C1", "C3"]
    assert decision["feedback"] == "Check the FX rate."
    assert decision["edited_rows"] == []


def test_blank_remark_is_passed_through_for_run_manager_to_reject():
    edits = {"C1": {"error_type": "ERR_DUP_TXN", "remark": "   ", "send_back": False}}
    decision = review_tab.build_decision("APPROVE", "Ana", "", FINDINGS, edits)
    assert decision["edited_rows"] == [{"claim_number": "C1", "error_type": "ERR_DUP_TXN", "remark": "   "}]


def test_error_type_codes_come_from_the_config_file():
    import yaml

    codes = review_tab.error_type_codes()
    data = yaml.safe_load((ROOT / "config" / "error_types.yaml").read_text(encoding="utf-8"))
    assert list(codes) == [e["code"] for e in data["error_types"]]
    assert "ERR_UNCLASSIFIED" in codes


def test_stage_mapping_for_running_and_finished_runs():
    assert run_tab.current_stage(make_view("RUNNING", progress={"stage": "starting"})) == 0
    assert run_tab.current_stage(make_view("RUNNING", progress={"stage": "investigate"})) == 1
    assert run_tab.current_stage(make_view("RUNNING", progress={"stage": "reconcile_done",
                                                                "exception_count": 0})) == 3
    assert run_tab.current_stage(VIEWS["AWAITING_REVIEW"]) == 2
    assert run_tab.current_stage(VIEWS["COMPLETED"]) == 4


def test_error_type_table_groups_variance_by_code():
    table = report_tab.error_type_table(FINDINGS + [finding("C4", "ERR_DUP_TXN", -10.0, "Again.")])
    dup = table[table["error_type"] == "ERR_DUP_TXN"].iloc[0]
    assert dup["claims"] == 2
    assert dup["abs_variance"] == pytest.approx(130.5)


def test_ui_imports_run_manager_but_not_agents_or_graph():
    """Spec 6 and the Phase 6 plan: the UI imports run_manager, not the agents or the graph."""
    forbidden = ("agents", "app.graph", "tools", "app.store", "app.llm_factory")
    for path in (ROOT / "ui").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            for name in names:
                assert not name.split(".")[0] in ("agents", "tools") and name not in forbidden, \
                    f"{path.name} imports {name}"


def test_unsafe_allow_html_is_not_used_in_ui():
    for path in (ROOT / "ui").glob("*.py"):
        assert "unsafe_allow_html" not in path.read_text(encoding="utf-8"), path.name


# ---- AppTest: the real script, with the fake run_manager ---------------------------------

@pytest.mark.parametrize("phase", list(VIEWS))
def test_app_renders_each_phase_without_error(fake_rm, phase):
    fake_rm.view = VIEWS[phase]
    at = open_app(fake_rm)
    assert not at.exception
    labels = [b.label for b in at.button]
    start = find_button(at, "Start reconciliation run")

    if phase == "UNKNOWN":
        assert any("not in the database" in w for w in texts(at.warning))
    if phase == "RUNNING":
        assert start.disabled
        assert any("Working" in c for c in texts(at.caption))
    if phase == "AWAITING_REVIEW":
        assert "Approve and generate report" in labels
        assert "Send back selected claims" in labels
        assert len(at.get("data_editor")) == 1
    if phase == "COMPLETED":
        assert len(at.get("download_button")) == 5
    if phase == "INTERRUPTED":
        assert "Continue run" in labels
    if phase == "FAILED":
        assert any("Run failed: ValueError: boom" in e for e in texts(at.error))


def test_start_error_is_shown(fake_rm):
    fake_rm.start_error = "No claims found for TPA TPA09 and client CL9."
    at = open_app(fake_rm, run_id=None)
    find_button(at, "Start reconciliation run").click().run()
    assert not at.exception
    assert any("No claims found" in e for e in texts(at.error))
    assert [c[0] for c in fake_rm.calls] == ["start_run"]


def test_approve_sends_reviewer_name_and_no_edits(fake_rm):
    fake_rm.view = VIEWS["AWAITING_REVIEW"]
    at = open_app(fake_rm)
    at.text_input[0].input("Ana Reviewer").run()
    find_button(at, "Approve and generate report").click().run()
    assert not at.exception
    name, run_id, decision = fake_rm.calls[-1]
    assert (name, run_id) == ("resume_run", RUN)
    assert decision == {"action": "APPROVE", "reviewed_by": "Ana Reviewer", "feedback": "",
                        "edited_rows": [], "claim_numbers": []}


def test_cell_edit_in_the_editor_reaches_the_approve_decision(fake_rm):
    """AppTest cannot type into a cell, so the editor's edit state is seeded (row 0 is C1 with no filter)."""
    fake_rm.view = VIEWS["AWAITING_REVIEW"]
    at = open_app(fake_rm)
    at.text_input[0].input("Ana Reviewer").run()
    key = review_tab.editor_key(RUN, 1, ["C1", "C2", "C3"])
    at.session_state[key] = {"edited_rows": {0: {"remark": "Confirmed with TPA."}},
                             "added_rows": [], "deleted_rows": []}
    find_button(at, "Approve and generate report").click().run()
    assert not at.exception
    _, _, decision = fake_rm.calls[-1]
    assert decision["action"] == "APPROVE"
    assert decision["edited_rows"] == [{"claim_number": "C1", "error_type": "ERR_DUP_TXN",
                                        "remark": "Confirmed with TPA."}]
    assert decision["claim_numbers"] == []


def test_send_back_from_the_editor_sends_only_the_checked_claim(fake_rm):
    fake_rm.view = VIEWS["AWAITING_REVIEW"]
    at = open_app(fake_rm)
    at.text_input[0].input("Ana Reviewer").run()
    at.text_area[0].input("Check the FX rate.").run()
    key = review_tab.editor_key(RUN, 1, ["C1", "C2", "C3"])
    at.session_state[key] = {"edited_rows": {2: {"send_back": True}}, "added_rows": [], "deleted_rows": []}
    find_button(at, "Send back selected claims").click().run()
    assert not at.exception
    _, _, decision = fake_rm.calls[-1]
    assert decision["action"] == "REJECT"
    assert decision["claim_numbers"] == ["C3"]
    assert decision["feedback"] == "Check the FX rate."


def test_resume_validation_error_is_shown_not_raised(fake_rm):
    fake_rm.view = VIEWS["AWAITING_REVIEW"]
    fake_rm.resume_error = "Enter the reviewer name before submitting."
    at = open_app(fake_rm)
    find_button(at, "Approve and generate report").click().run()
    assert not at.exception
    assert any("Enter the reviewer name" in e for e in texts(at.error))


def test_continue_run_calls_continue_for_an_interrupted_run(fake_rm):
    fake_rm.view = VIEWS["INTERRUPTED"]
    at = open_app(fake_rm)
    find_button(at, "Continue run").click().run()
    assert not at.exception
    assert ("continue_run", RUN) in fake_rm.calls


def test_report_dollar_signs_are_escaped_for_display_only(fake_rm):
    fake_rm.view = VIEWS["COMPLETED"]
    at = open_app(fake_rm)
    assert not at.exception
    assert any("Total \\$18,450.75 at 88.0%." in m for m in texts(at.markdown))
    assert b"$18,450.75" in fake_rm.files["markdown"]     # the file itself is unchanged


def test_missing_report_file_is_reported_not_raised(fake_rm):
    fake_rm.view = VIEWS["COMPLETED"]
    fake_rm.files["html"] = None
    at = open_app(fake_rm)
    assert not at.exception
    assert any("reconciliation_report.html is missing" in w for w in texts(at.warning))
    assert len(at.get("download_button")) == 5


def test_missing_markdown_is_reported_inline(fake_rm):
    fake_rm.view = VIEWS["COMPLETED"]
    fake_rm.files["markdown"] = None
    at = open_app(fake_rm)
    assert not at.exception
    assert any("reconciliation_report.md is missing" in w for w in texts(at.warning))
