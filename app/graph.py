"""LangGraph workflow (spec 6, 9). build_graph(checkpointer, deps) so tests can inject fakes.

START -> supervisor -> reconcile --(0 exceptions)---------------------------> report -> END
                          |                                                    ^
                          +--> investigate -> prepare_review -> hitl_gate       |
                                   ^                                 |          |
                                   |                           apply_review ---+ (APPROVE)
                                   +-------------(REJECT)-----------+
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import app.settings  # noqa: F401  (must load before any langgraph or langchain import)
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from agents import reporting_agent
from agents.artifacts import read_csv_back, write_findings_csv, write_reconciliation_csv
from agents.rule_engine import RULE_ID_BY_TYPE
from agents.supervisor_agent import output_folder, validate_request
from app.logging_setup import get_logger, log_event
from app.settings import investigation_max_concurrency
from app.state import ReconciliationState

FINDINGS_NAME = "investigation_findings.csv"
RESULT_NAME = "reconciliation_result.csv"
_log = get_logger("recon.graph")


@dataclass
class GraphDeps:
    store: Any                                   # app/store.py PgStore, or a fake in tests
    reconcile: Callable[[str, str, float], dict]  # agents.reconciliation_agent.reconcile_scope
    investigate: Callable[..., list[dict]]       # async batch run, called synchronously (D3)
    llm_factory: Callable[[str, dict], Any]      # (role, selected_models) -> chat model; raises if unusable
    output_root: Path
    progress: Callable[..., None] = field(default=lambda run_id, **fields: None)
    build_report: Callable[..., dict] = field(default=lambda run, llm: reporting_agent.build_report(run, llm))
    write_report: Callable[..., dict] = field(default=reporting_agent.write_report_files)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def finding_row(rec: dict) -> dict:
    """One row of investigation_findings.csv (spec 7)."""
    return {
        "tpa_code": rec["tpa_code"], "claim_number": rec["claim_number"],
        "itd_net_incurred": rec["itd_net_incurred"], "txn_sum_net_incurred": rec["txn_sum_net_incurred"],
        "variance_amount": rec["variance_amount"], "error_type": rec["error_type"],
        "rule_id": rec.get("rule_id") or "", "evidence_summary": rec.get("evidence_summary", ""),
        "supporting_tables_checked": rec.get("supporting_tables_checked") or [],
        "remark": rec["remark"], "hitl_override_flag": bool(rec.get("hitl_override_flag", False)),
        "source": rec.get("source", "LLM"), "needs_attention": bool(rec.get("needs_attention", False)),
        "review_round": int(rec.get("review_round", 1)),
    }


def _rewrite_csvs(state: ReconciliationState, records: list[dict]) -> None:
    """Both CSVs are rebuilt from the current records, so they always match the database (spec 9)."""
    recon_path = Path(state["recon_csv_path"])
    by_claim = {r["claim_number"]: r for r in records}
    rows = read_csv_back(recon_path).to_dict("records")
    for row in rows:
        rec = by_claim.get(row["claim_number"])
        if rec is not None and row["status"] != "Reconciled":
            row["error_type"] = rec["error_type"]
            row["remark"] = rec["remark"]
    write_reconciliation_csv(recon_path, rows)
    write_findings_csv(Path(state["output_dir"]) / FINDINGS_NAME, [finding_row(r) for r in records])


# ---- nodes ----------------------------------------------------------------------

def supervisor(state: ReconciliationState, deps: GraphDeps) -> dict:
    run_id, tpa, client = state["run_id"], state["tpa_code"], state["client_code"]
    models = state["selected_models"]
    validate_request(tpa, client, state["tolerance_limit"], models, scope_exists=deps.store.scope_exists)
    folder = output_folder(deps.output_root, run_id, tpa, client)
    folder.mkdir(parents=True, exist_ok=True)
    deps.store.upsert_run(run_id, tpa, client, float(state["tolerance_limit"]),
                          models["investigation"]["model_name"], models["reporting"]["model_name"], str(folder))
    deps.progress(run_id, stage="reconcile")
    return {"output_dir": str(folder), "review_round": 1, "errors": [], "current_step": "supervisor"}


def reconcile(state: ReconciliationState, deps: GraphDeps) -> dict:
    run_id = state["run_id"]
    result = deps.reconcile(state["tpa_code"], state["client_code"], float(state["tolerance_limit"]))
    folder = Path(state["output_dir"])
    recon_path = write_reconciliation_csv(folder / RESULT_NAME, result["rows"])
    summary, exceptions = result["summary"], result["exceptions"]
    deps.store.update_counts(run_id, summary["total_claims"], summary["reconciled_count"], summary["exception_count"])
    update: dict = {
        "reconciliation_summary": summary, "recon_csv_path": str(recon_path),
        "exceptions_list": exceptions, "investigation_results": [],
        "claims_to_investigate": [e["claim_number"] for e in exceptions],
        "review_round": 1, "current_step": "reconcile",
    }
    if not exceptions:
        write_findings_csv(folder / FINDINGS_NAME, [])     # header only
        update["hitl_status"] = "SKIPPED"
    deps.progress(run_id, stage="reconcile_done", total_claims=summary["total_claims"],
                  exception_count=summary["exception_count"])
    return update


def investigate(state: ReconciliationState, deps: GraphDeps) -> dict:
    run_id = state["run_id"]
    round_no = int(state.get("review_round", 1))
    exceptions_by_claim = {e["claim_number"]: e for e in state["exceptions_list"]}
    targets = list(state["claims_to_investigate"])
    prior = {r["claim_number"]: r for r in state.get("investigation_results", [])}
    claims = [dict(exceptions_by_claim[cn], review_round=round_no) for cn in targets]
    previous = {cn: prior[cn] for cn in targets if cn in prior}
    feedback = state.get("hitl_feedback", "") if round_no > 1 else ""

    done = {"n": 0}
    total = len(claims)

    def on_done(_claim_number: str) -> None:
        done["n"] += 1
        deps.progress(run_id, stage="investigate", investigated=done["n"], total=total)

    deps.progress(run_id, stage="investigate", investigated=0, total=total)
    new = deps.investigate(
        claims, lambda: deps.llm_factory("investigation", state["selected_models"]),
        investigation_max_concurrency(), feedback=feedback, previous=previous,
        run_id=run_id, on_done=on_done)

    by_claim = dict(prior)
    for rec in new:
        by_claim[rec["claim_number"]] = rec
    results = [by_claim[e["claim_number"]] for e in state["exceptions_list"] if e["claim_number"] in by_claim]

    errors = list(state.get("errors", []))
    for rec in new:
        if rec.get("source") == "RULE_ENGINE":
            errors.append(f"Claim {rec['claim_number']}: {rec.get('attention_reason', 'rule engine used')}")
    return {"investigation_results": results, "errors": errors, "current_step": "investigate"}


def prepare_review(state: ReconciliationState, deps: GraphDeps) -> dict:
    run_id = state["run_id"]
    results = state["investigation_results"]
    deps.store.upsert_exceptions(run_id, results)
    deps.store.reset_for_reinvestigation(run_id, state["claims_to_investigate"])
    _rewrite_csvs(state, results)
    deps.store.set_run_status(run_id, "AWAITING_HITL")
    deps.progress(run_id, stage="review", review_round=state.get("review_round", 1))
    return {"hitl_status": "PENDING", "current_step": "prepare_review"}


def hitl_gate(state: ReconciliationState) -> dict:
    """Only pauses (spec 6). No writes: this node runs again from the top on resume."""
    payload = {
        "run_id": state["run_id"],
        "review_round": state.get("review_round", 1),
        "exceptions": state["investigation_results"],
    }
    decision = interrupt(payload)
    return {"review_decision": decision, "current_step": "hitl_gate"}


def apply_review(state: ReconciliationState, deps: GraphDeps) -> dict:
    """Spec 9: edits are saved in both cases; APPROVE finalises, REJECT sends claims back."""
    run_id = state["run_id"]
    decision = state["review_decision"]
    round_no = int(state.get("review_round", 1))
    reviewer = decision["reviewed_by"]
    feedback = decision.get("feedback", "")
    results = [dict(r) for r in state["investigation_results"]]
    by_claim = {r["claim_number"]: r for r in results}

    edited = []
    for row in decision.get("edited_rows", []):
        rec = by_claim[row["claim_number"]]
        rec["error_type"] = row["error_type"]
        rec["remark"] = row["remark"]
        rec["rule_id"] = RULE_ID_BY_TYPE.get(row["error_type"])
        rec["hitl_override_flag"] = True          # original_error_type keeps the first value
        edited.append(rec)
    if edited:
        deps.store.upsert_exceptions(run_id, edited)

    if decision["action"] == "APPROVE":
        overridden = [r["claim_number"] for r in results if r.get("hitl_override_flag")]
        approved = [r["claim_number"] for r in results if not r.get("hitl_override_flag")]
        deps.store.set_review_status(run_id, overridden, "OVERRIDDEN", reviewer)
        deps.store.set_review_status(run_id, approved, "APPROVED", reviewer)
        deps.store.log_review(run_id, round_no, "APPROVE", reviewer, feedback, [])
        _rewrite_csvs(state, results)
        return {"investigation_results": results, "hitl_status": "APPROVED", "reviewed_by": reviewer,
                "current_step": "apply_review"}

    chosen = list(decision["claim_numbers"])
    deps.store.set_review_status(run_id, chosen, "REJECTED", reviewer)
    deps.store.set_run_status(run_id, "RE_INVESTIGATING")
    deps.store.log_review(run_id, round_no, "REJECT", reviewer, feedback, chosen)
    _rewrite_csvs(state, results)
    return {"investigation_results": results, "review_round": round_no + 1, "claims_to_investigate": chosen,
            "hitl_status": "REJECTED", "hitl_feedback": feedback, "reviewed_by": reviewer,
            "current_step": "apply_review"}


def report(state: ReconciliationState, deps: GraphDeps) -> dict:
    run_id = state["run_id"]
    row = deps.store.get_run(run_id)
    completed = _utc_now()
    run = {
        "run_id": run_id, "tpa_code": state["tpa_code"], "client_code": state["client_code"],
        "tolerance_limit": float(state["tolerance_limit"]), "output_dir": state["output_dir"],
        "selected_models": state["selected_models"],
        "reconciliation_summary": state["reconciliation_summary"],
        "exceptions": state.get("investigation_results", []),
        "review_rounds": deps.store.list_review_rounds(run_id),
        "hitl_status": state.get("hitl_status", "SKIPPED"), "reviewed_by": state.get("reviewed_by", ""),
        "started_at": _iso(row["started_at"]), "completed_at": completed.isoformat(timespec="seconds"),
        "errors": state.get("errors", []),
    }
    try:
        llm = deps.llm_factory("reporting", state["selected_models"])
    except Exception:            # no key or inactive provider: the template narrative is used
        llm = None
    built = deps.build_report(run, llm)
    folder = Path(state["output_dir"])
    paths = deps.write_report(folder, built)
    report_paths = {
        "result_csv": str(folder / RESULT_NAME), "findings_csv": str(folder / FINDINGS_NAME),
        "markdown": paths["markdown"], "html": paths["html"], "metadata": paths["metadata"],
    }
    deps.store.set_run_status(run_id, "COMPLETED", completed=True)
    deps.progress(run_id, stage="completed")
    log_event(_log, logging.INFO, "run completed", run_id=run_id, agent_name="report",
              tpa_code=state["tpa_code"])
    return {"report_paths": report_paths, "current_step": "report"}


def _iso(value) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


# ---- routing and build ----------------------------------------------------------

def route_after_reconcile(state: ReconciliationState) -> str:
    return "investigate" if state.get("exceptions_list") else "report"


def route_after_review(state: ReconciliationState) -> str:
    return "report" if state.get("hitl_status") == "APPROVED" else "investigate"


def build_graph(checkpointer, deps: GraphDeps):
    b = StateGraph(ReconciliationState)
    b.add_node("supervisor", lambda s: supervisor(s, deps))
    b.add_node("reconcile", lambda s: reconcile(s, deps))
    b.add_node("investigate", lambda s: investigate(s, deps))
    b.add_node("prepare_review", lambda s: prepare_review(s, deps))
    b.add_node("hitl_gate", hitl_gate)
    b.add_node("apply_review", lambda s: apply_review(s, deps))
    b.add_node("report", lambda s: report(s, deps))

    b.add_edge(START, "supervisor")
    b.add_edge("supervisor", "reconcile")
    b.add_conditional_edges("reconcile", route_after_reconcile, {"investigate": "investigate", "report": "report"})
    b.add_edge("investigate", "prepare_review")
    b.add_edge("prepare_review", "hitl_gate")
    b.add_edge("hitl_gate", "apply_review")
    b.add_conditional_edges("apply_review", route_after_review, {"report": "report", "investigate": "investigate"})
    b.add_edge("report", END)
    return b.compile(checkpointer=checkpointer)
