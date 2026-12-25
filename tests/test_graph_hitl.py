"""Graph and human-review behaviour with InMemorySaver and fakes (no database, no paid calls)."""
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

import app.settings  # noqa: F401  (must be the first import of langgraph-related code)
from agents.artifacts import read_csv_back
from app.graph import build_graph
from tests.fakes import (FakeInvestigator, FakeStore, fake_deps, fake_reconcile_factory, initial_state)

EXCEPTIONS = [
    {"claim_number": "CLM-A", "variance_amount": 100.0, "error_type": "ERR_DUP_TXN"},
    {"claim_number": "CLM-B", "variance_amount": -50.0, "error_type": "ERR_MANUAL_ADJ"},
    {"claim_number": "CLM-C", "variance_amount": 20.0, "error_type": "ERR_TIMING_CUTOFF"},
]
RUN_ID = "run_20260101_120000_0000abcd"


def make(tmp_path: Path, exceptions=EXCEPTIONS, llm_answers=None):
    store = FakeStore()
    engine = {e["claim_number"]: e["error_type"] for e in exceptions}
    inv = FakeInvestigator(engine, llm_answers)
    deps = fake_deps(tmp_path, store, fake_reconcile_factory(exceptions), inv)
    return build_graph(InMemorySaver(), deps), store, inv


def cfg(run_id: str = RUN_ID) -> dict:
    return {"configurable": {"thread_id": run_id}}


def pause(graph, run_id: str = RUN_ID) -> dict:
    graph.invoke(initial_state(run_id), cfg(run_id))
    snap = graph.get_state(cfg(run_id))
    assert snap.interrupts, "the run should be waiting for review"
    return snap.interrupts[0].value


def resume(graph, decision: dict, run_id: str = RUN_ID) -> dict:
    graph.invoke(Command(resume=decision), cfg(run_id))
    return graph.get_state(cfg(run_id))


def approve(reviewer="BSA One", edited=None) -> dict:
    return {"action": "APPROVE", "reviewed_by": reviewer, "feedback": "",
            "edited_rows": edited or [], "claim_numbers": []}


def send_back(claims, feedback="Recheck these claims.", reviewer="BSA One", edited=None) -> dict:
    return {"action": "REJECT", "reviewed_by": reviewer, "feedback": feedback,
            "edited_rows": edited or [], "claim_numbers": claims}


def folder_of(store: FakeStore, run_id: str = RUN_ID) -> Path:
    return Path(store.runs[run_id]["output_folder"])


def claims_in_payload(payload) -> list[str]:
    return [e["claim_number"] for e in payload["exceptions"]]


# ---- paths -----------------------------------------------------------------------

def test_zero_exception_run_completes_without_review(tmp_path):
    graph, store, inv = make(tmp_path, exceptions=[])
    graph.invoke(initial_state(RUN_ID), cfg())
    snap = graph.get_state(cfg())
    assert not snap.interrupts and not snap.next
    assert store.runs[RUN_ID]["status"] == "COMPLETED"
    assert inv.calls == []
    findings = read_csv_back(folder_of(store) / "investigation_findings.csv")
    assert len(findings) == 0                              # header only
    report = (folder_of(store) / "reconciliation_report.md").read_text(encoding="utf-8")
    assert "## 4. Root-Cause Breakdown\n\nNone" in report


def test_run_pauses_with_every_exception_and_writes_pending_rows(tmp_path):
    graph, store, _ = make(tmp_path)
    payload = pause(graph)
    assert payload["run_id"] == RUN_ID and payload["review_round"] == 1
    assert claims_in_payload(payload) == ["CLM-A", "CLM-B", "CLM-C"]
    assert store.runs[RUN_ID]["status"] == "AWAITING_HITL"
    assert all(store.status_of(RUN_ID, c) == "PENDING" for c in ("CLM-A", "CLM-B", "CLM-C"))


def test_hitl_gate_writes_nothing(tmp_path):
    graph, store, _ = make(tmp_path)
    pause(graph)
    # prepare_review is the last writer; the gate that pauses after it adds no write.
    assert store.writes[-1] == ("set_run_status", RUN_ID, "AWAITING_HITL")


def test_approve_finalises_and_writes_report(tmp_path):
    graph, store, _ = make(tmp_path)
    pause(graph)
    snap = resume(graph, approve())
    assert not snap.next
    assert store.runs[RUN_ID]["status"] == "COMPLETED"
    assert all(store.status_of(RUN_ID, c) == "APPROVED" for c in ("CLM-A", "CLM-B", "CLM-C"))
    assert store.list_review_rounds(RUN_ID)[0]["action"] == "APPROVE"
    findings = read_csv_back(folder_of(store) / "investigation_findings.csv")
    assert list(findings["claim_number"]) == ["CLM-A", "CLM-B", "CLM-C"]
    assert set(findings["hitl_override_flag"]) == {"False"}
    assert (folder_of(store) / "reconciliation_report.html").is_file()
    assert (folder_of(store) / "run_metadata.json").is_file()


def test_edit_is_saved_and_marked_overridden(tmp_path):
    graph, store, _ = make(tmp_path)
    pause(graph)
    edit = {"claim_number": "CLM-A", "error_type": "ERR_MANUAL_ADJ", "remark": "Corrected by BSA."}
    resume(graph, approve(edited=[edit]))
    assert store.status_of(RUN_ID, "CLM-A") == "OVERRIDDEN"
    assert store.status_of(RUN_ID, "CLM-B") == "APPROVED"
    saved = store.get_exception(RUN_ID, "CLM-A")
    assert saved["error_type"] == "ERR_MANUAL_ADJ" and saved["rule_id"] == "RULE_002"
    assert saved["original_error_type"] == "ERR_DUP_TXN" and saved["hitl_override_flag"] is True
    findings = read_csv_back(folder_of(store) / "investigation_findings.csv").set_index("claim_number")
    assert findings.loc["CLM-A", "error_type"] == "ERR_MANUAL_ADJ"
    assert findings.loc["CLM-A", "hitl_override_flag"] == "True"
    assert findings.loc["CLM-A", "remark"] == "Corrected by BSA."


def test_send_back_reinvestigates_only_chosen_claims(tmp_path):
    graph, store, inv = make(tmp_path)
    pause(graph)
    snap = resume(graph, send_back(["CLM-B"], feedback="Check the adjustment."))
    assert snap.interrupts, "the second round should pause again"
    assert inv.calls[-1]["claims"] == ["CLM-B"]
    assert inv.calls[-1]["feedback"] == "Check the adjustment."
    assert inv.calls[-1]["previous"] == ["CLM-B"]
    round2 = snap.interrupts[0].value
    assert round2["review_round"] == 2 and claims_in_payload(round2) == ["CLM-A", "CLM-B", "CLM-C"]
    assert store.status_of(RUN_ID, "CLM-B") == "PENDING"
    assert store.runs[RUN_ID]["status"] == "AWAITING_HITL"
    assert store.get_exception(RUN_ID, "CLM-A")["review_round"] == 1
    assert store.get_exception(RUN_ID, "CLM-B")["review_round"] == 2


def test_send_back_keeps_other_edits(tmp_path):
    graph, store, inv = make(tmp_path)
    pause(graph)
    edit_c = {"claim_number": "CLM-C", "error_type": "ERR_TIMING_CUTOFF", "remark": "Edited C remark."}
    snap = resume(graph, send_back(["CLM-B"], edited=[edit_c]))
    round2 = {e["claim_number"]: e for e in snap.interrupts[0].value["exceptions"]}
    assert round2["CLM-C"]["remark"] == "Edited C remark."
    assert round2["CLM-C"]["hitl_override_flag"] is True
    assert inv.calls[-1]["claims"] == ["CLM-B"]


def test_reinvestigated_claim_replaces_its_earlier_edit(tmp_path):
    graph, store, _ = make(tmp_path)
    pause(graph)
    edit_b = {"claim_number": "CLM-B", "error_type": "ERR_TIMING_CUTOFF", "remark": "Edited B."}
    snap = resume(graph, send_back(["CLM-B"], edited=[edit_b]))
    record_b = {e["claim_number"]: e for e in snap.interrupts[0].value["exceptions"]}["CLM-B"]
    assert record_b["hitl_override_flag"] is False
    assert record_b["error_type"] == "ERR_MANUAL_ADJ" and record_b["original_error_type"] == "ERR_MANUAL_ADJ"


def test_two_send_back_rounds_then_approve(tmp_path):
    graph, store, inv = make(tmp_path)
    pause(graph)
    resume(graph, send_back(["CLM-B"]))
    snap = resume(graph, send_back(["CLM-C"], feedback="Second look at C."))
    assert snap.interrupts[0].value["review_round"] == 3
    assert [c["claims"] for c in inv.calls] == [["CLM-A", "CLM-B", "CLM-C"], ["CLM-B"], ["CLM-C"]]
    resume(graph, approve())
    rounds = store.list_review_rounds(RUN_ID)
    assert [(r["review_round"], r["action"]) for r in rounds] == [(1, "REJECT"), (2, "REJECT"), (3, "APPROVE")]
    assert store.runs[RUN_ID]["status"] == "COMPLETED"


def test_edit_from_round_one_is_still_overridden_after_round_two_approval(tmp_path):
    graph, store, _ = make(tmp_path)
    pause(graph)
    edit_a = {"claim_number": "CLM-A", "error_type": "ERR_MANUAL_ADJ", "remark": "Round one edit."}
    resume(graph, send_back(["CLM-B"], edited=[edit_a]))
    resume(graph, approve())
    assert store.status_of(RUN_ID, "CLM-A") == "OVERRIDDEN"
    assert store.status_of(RUN_ID, "CLM-B") == "APPROVED"
    assert store.status_of(RUN_ID, "CLM-C") == "APPROVED"
    assert store.get_exception(RUN_ID, "CLM-A")["hitl_override_flag"] is True
