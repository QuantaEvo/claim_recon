"""Run manager behaviour with InMemorySaver and fakes (no database, no paid calls)."""
import time
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

import app.settings  # noqa: F401  (must be the first import of langgraph-related code)
from app import run_manager as rm
from app.graph import build_graph
from tests.fakes import (SELECTED_MODELS, FakeInvestigator, FakeStore, fake_deps, fake_reconcile_factory)
from tests.test_graph_hitl import EXCEPTIONS

MODELS = SELECTED_MODELS


def build(tmp_path, store=None, saver=None, exceptions=EXCEPTIONS, fail_on=None, write_report_delay=0.0):
    store = store or FakeStore()
    saver = saver or InMemorySaver()
    engine = {e["claim_number"]: e["error_type"] for e in exceptions}
    inv = FakeInvestigator(engine, fail_on=fail_on)
    deps = fake_deps(tmp_path, store, fake_reconcile_factory(exceptions), inv,
                     progress=rm.progress_update, write_report_delay=write_report_delay)
    graph = build_graph(saver, deps)
    return rm.RunManager(graph, store), store


def wait_idle(run_id: str, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with rm._LOCK:
            thread = rm._ACTIVE.get(run_id)
        if thread is None:
            return
        thread.join(0.05)
    raise AssertionError("run did not finish in time")


def start_and_wait(manager, tpa="TPA01", client="CL100") -> str:
    run_id = manager.start_run(tpa, client, 5.0, MODELS)
    wait_idle(run_id)
    return run_id


def approve(reviewer="BSA One"):
    return {"action": "APPROVE", "reviewed_by": reviewer, "feedback": "", "edited_rows": [], "claim_numbers": []}


# ---- decisions rejected before anything resumes ------------------------------------

BAD_DECISIONS = [
    ("missing reviewer", {"action": "APPROVE", "reviewed_by": "  ", "edited_rows": [], "claim_numbers": []}),
    ("unknown action", {"action": "MAYBE", "reviewed_by": "BSA", "edited_rows": [], "claim_numbers": []}),
    ("bad error code", {"action": "APPROVE", "reviewed_by": "BSA", "claim_numbers": [],
                        "edited_rows": [{"claim_number": "CLM-A", "error_type": "ERR_MADE_UP", "remark": "x"}]}),
    ("empty remark", {"action": "APPROVE", "reviewed_by": "BSA", "claim_numbers": [],
                      "edited_rows": [{"claim_number": "CLM-A", "error_type": "ERR_DUP_TXN", "remark": "  "}]}),
    ("edit for a claim not in the run", {"action": "APPROVE", "reviewed_by": "BSA", "claim_numbers": [],
                                         "edited_rows": [{"claim_number": "CLM-ZZZ", "error_type": "ERR_DUP_TXN",
                                                          "remark": "x"}]}),
    ("send back with no claims", {"action": "REJECT", "reviewed_by": "BSA", "feedback": "Recheck",
                                  "edited_rows": [], "claim_numbers": []}),
    ("send back with no feedback", {"action": "REJECT", "reviewed_by": "BSA", "feedback": " ",
                                    "edited_rows": [], "claim_numbers": ["CLM-B"]}),
    ("send back a claim not in the run", {"action": "REJECT", "reviewed_by": "BSA", "feedback": "Recheck",
                                          "edited_rows": [], "claim_numbers": ["CLM-ZZZ"]}),
]


@pytest.mark.parametrize("label,decision", BAD_DECISIONS, ids=[b[0] for b in BAD_DECISIONS])
def test_invalid_decision_is_rejected_before_resume(tmp_path, label, decision):
    manager, store = build(tmp_path)
    run_id = start_and_wait(manager)
    writes_before = len(store.writes)
    with pytest.raises(ValueError):
        manager.resume_run(run_id, decision)
    assert manager.get_run_view(run_id)["phase"] == "AWAITING_REVIEW"
    assert len(store.writes) == writes_before       # nothing was written


def test_valid_decision_resumes_and_completes(tmp_path):
    manager, store = build(tmp_path)
    run_id = start_and_wait(manager)
    manager.resume_run(run_id, approve())
    wait_idle(run_id)
    assert manager.get_run_view(run_id)["phase"] == "COMPLETED"


# ---- single active run -----------------------------------------------------------

def test_double_resume_is_refused_while_the_first_is_running(tmp_path):
    manager, store = build(tmp_path, write_report_delay=0.4)
    run_id = start_and_wait(manager)
    manager.resume_run(run_id, approve())
    with pytest.raises(ValueError, match="already working"):
        manager.resume_run(run_id, approve())
    wait_idle(run_id)
    assert manager.get_run_view(run_id)["phase"] == "COMPLETED"
    with pytest.raises(ValueError, match="not waiting for review"):
        manager.resume_run(run_id, approve())


def test_continue_is_refused_for_a_run_waiting_for_review(tmp_path):
    manager, _ = build(tmp_path)
    run_id = start_and_wait(manager)
    with pytest.raises(ValueError, match="interrupted"):
        manager.continue_run(run_id)


# ---- failures ----------------------------------------------------------------------

def test_error_sets_run_to_failed_and_keeps_the_message(tmp_path):
    manager, store = build(tmp_path, fail_on={"CLM-A"})
    run_id = start_and_wait(manager)
    view = manager.get_run_view(run_id)
    assert view["phase"] == "FAILED"
    assert store.runs[run_id]["status"] == "FAILED"
    assert view["progress"]["error"].startswith("RuntimeError:")
    with pytest.raises(ValueError):
        manager.resume_run(run_id, approve())        # FAILED is final


def test_invalid_start_creates_no_run(tmp_path):
    manager, store = build(tmp_path)
    store.scope_ok = False
    with pytest.raises(ValueError, match="No claims found"):
        manager.start_run("TPA99", "CL999", 5.0, MODELS)
    assert store.runs == {}


def test_negative_tolerance_is_refused_before_any_run(tmp_path):
    manager, store = build(tmp_path)
    with pytest.raises(ValueError, match="0 or more"):
        manager.start_run("TPA01", "CL100", -1.0, MODELS)
    assert store.runs == {}


# ---- restart: a new graph on the same saver resumes the paused run ------------------

def test_new_graph_on_same_saver_resumes_a_paused_run(tmp_path):
    saver = InMemorySaver()
    store = FakeStore()
    first, _ = build(tmp_path, store=store, saver=saver)
    run_id = start_and_wait(first)
    assert first.get_run_view(run_id)["phase"] == "AWAITING_REVIEW"

    second, _ = build(tmp_path, store=store, saver=saver)    # a new process would do the same
    second.resume_run(run_id, approve("BSA After Restart"))
    wait_idle(run_id)
    assert second.get_run_view(run_id)["phase"] == "COMPLETED"
    assert store.get_exception(run_id, "CLM-B")["hitl_reviewed_by"] == "BSA After Restart"


# ---- views and files -----------------------------------------------------------------

def test_unknown_run_is_unknown(tmp_path):
    manager, _ = build(tmp_path)
    assert manager.get_run_view("run_20260101_000000_deadbeef")["phase"] == "UNKNOWN"


def test_awaiting_view_carries_the_review_payload_and_progress(tmp_path):
    manager, _ = build(tmp_path)
    run_id = start_and_wait(manager)
    view = manager.get_run_view(run_id)
    assert [e["claim_number"] for e in view["payload"]["exceptions"]] == ["CLM-A", "CLM-B", "CLM-C"]
    assert view["progress"]["stage"] == "review"


def test_report_files_are_returned_and_missing_ones_are_none(tmp_path):
    manager, store = build(tmp_path)
    run_id = start_and_wait(manager)
    manager.resume_run(run_id, approve())
    wait_idle(run_id)
    files = manager.get_report_files(run_id)
    assert set(files) == {"result_csv", "findings_csv", "markdown", "html", "metadata"}
    assert all(isinstance(v, bytes) and v for v in files.values())
    (Path(store.runs[run_id]["output_folder"]) / "reconciliation_report.html").unlink()
    assert manager.get_report_files(run_id)["html"] is None


def test_claim_detail_returns_the_finding(tmp_path):
    manager, _ = build(tmp_path)
    run_id = start_and_wait(manager)
    detail = manager.get_claim_detail(run_id, "CLM-A")
    assert detail["finding"]["claim_number"] == "CLM-A"
    assert detail["transactions"] == [] and detail["itd_row"] is None
