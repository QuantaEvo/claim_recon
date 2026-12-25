"""Test doubles for the graph and run manager. No database, no paid model calls."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agents.rule_engine import RULE_ID_BY_TYPE, build_remark
from app.graph import GraphDeps

TPA, CLIENT = "TPA01", "CL100"
RECON_COLS = ["tpa_code", "claim_number", "claimant_number", "client_code", "claimant_name", "policy_number",
              "accident_date", "itd_net_incurred", "txn_sum_net_incurred", "variance_amount", "within_tolerance",
              "status", "error_type", "remark", "data_load_timestamp"]


class FakeStore:
    """Same method names as app.store.PgStore. Every write is appended to `writes`."""

    def __init__(self, scope_ok: bool = True):
        self.scope_ok = scope_ok
        self.runs: dict[str, dict] = {}
        self.exceptions: dict[str, dict[str, dict]] = {}   # run -> claim -> record + hitl fields
        self.reviews: dict[str, list[dict]] = {}
        self.writes: list[tuple] = []

    def _w(self, name, *args):
        self.writes.append((name, *args))

    # runs
    def upsert_run(self, run_id, tpa_code, client_code, tolerance, investigation_model, reporting_model,
                   output_folder):
        self._w("upsert_run", run_id)
        row = self.runs.get(run_id, {"started_at": datetime.now(timezone.utc).isoformat()})
        row.update(run_id=run_id, tpa_code=tpa_code, client_code=client_code, tolerance_limit=tolerance,
                   investigation_model=investigation_model, reporting_model=reporting_model,
                   output_folder=output_folder, status="RUNNING")
        self.runs[run_id] = row

    def set_run_status(self, run_id, status, completed=False):
        self._w("set_run_status", run_id, status)
        self.runs[run_id]["status"] = status
        if completed:
            self.runs[run_id]["completed_at"] = datetime.now(timezone.utc).isoformat()

    def update_counts(self, run_id, total, reconciled, exceptions):
        self._w("update_counts", run_id)
        self.runs[run_id].update(total_claims=total, reconciled_count=reconciled, exception_count=exceptions)

    def get_run(self, run_id):
        row = self.runs.get(run_id)
        return copy.deepcopy(row) if row else None

    def list_runs(self):
        return sorted((copy.deepcopy(r) for r in self.runs.values()), key=lambda r: r["started_at"], reverse=True)

    def scope_exists(self, tpa_code, client_code):
        return self.scope_ok and (tpa_code, client_code) == (TPA, CLIENT)

    def list_scopes(self):
        return [{"tpa_code": TPA, "client_code": CLIENT}]

    # exceptions
    def upsert_exceptions(self, run_id, records):
        self._w("upsert_exceptions", run_id, tuple(r["claim_number"] for r in records))
        table = self.exceptions.setdefault(run_id, {})
        for r in records:
            existing = table.get(r["claim_number"], {"hitl_status": "PENDING", "hitl_reviewed_by": None})
            merged = dict(existing)
            merged.update(copy.deepcopy(r))
            table[r["claim_number"]] = merged

    def set_review_status(self, run_id, claim_numbers, status, reviewed_by):
        self._w("set_review_status", run_id, tuple(claim_numbers), status)
        for c in claim_numbers:
            self.exceptions[run_id][c]["hitl_status"] = status
            self.exceptions[run_id][c]["hitl_reviewed_by"] = reviewed_by

    def reset_for_reinvestigation(self, run_id, claim_numbers):
        self._w("reset_for_reinvestigation", run_id, tuple(claim_numbers))
        for c in claim_numbers:
            self.exceptions[run_id][c]["hitl_status"] = "PENDING"
            self.exceptions[run_id][c]["hitl_reviewed_by"] = None

    def get_exception(self, run_id, claim_number):
        return copy.deepcopy(self.exceptions.get(run_id, {}).get(claim_number))

    def status_of(self, run_id, claim_number):
        return self.exceptions[run_id][claim_number]["hitl_status"]

    # review log
    def log_review(self, run_id, review_round, action, reviewed_by, feedback, claim_numbers):
        self._w("log_review", run_id, review_round, action)
        rows = [r for r in self.reviews.get(run_id, []) if r["review_round"] != review_round]
        rows.append({"review_round": review_round, "action": action, "reviewed_by": reviewed_by,
                     "feedback": feedback, "claim_numbers": list(claim_numbers)})
        self.reviews[run_id] = sorted(rows, key=lambda r: r["review_round"])

    def list_review_rounds(self, run_id):
        return copy.deepcopy(self.reviews.get(run_id, []))

    def claim_evidence(self, tpa_code, claim_number):
        return {"itd_row": None, "transactions": [], "batches": [], "adjustments": []}


class FakeInvestigator:
    """Stands in for the batch investigation. Answers with the rule-engine code unless told otherwise."""

    def __init__(self, engine_types: dict[str, str], llm_answers: dict[str, str] | None = None,
                 fail_on: set[str] | None = None):
        self.engine_types = engine_types
        self.llm_answers = llm_answers or {}
        self.fail_on = fail_on or set()
        self.calls: list[dict] = []          # one entry per investigate() call

    def __call__(self, claims, make_llm, limit, *, feedback="", previous=None, run_id="", on_done=None):
        self.calls.append({"claims": [c["claim_number"] for c in claims], "feedback": feedback,
                           "previous": sorted((previous or {}).keys())})
        records = []
        for claim in claims:
            cn = claim["claim_number"]
            if cn in self.fail_on:
                raise RuntimeError("investigation backend unavailable")
            etype = self.llm_answers.get(cn, self.engine_types[cn])
            variance = round(float(claim["variance_amount"]), 2)
            rec = dict(claim)
            rec.update({
                "error_type": etype, "rule_id": RULE_ID_BY_TYPE.get(etype),
                "remark": build_remark("Cause.", "Evidence.", variance, "Act."),
                "evidence_summary": "Evidence.", "supporting_tables_checked": ["claim_transactions"],
                "source": "LLM", "engine_error_type": self.engine_types[cn],
                "needs_attention": False, "attention_reason": "", "original_error_type": etype,
                "hitl_override_flag": False, "review_round": claim.get("review_round", 1),
            })
            records.append(rec)
            if on_done:
                on_done(cn)
        return records


def fake_reconcile_factory(exceptions: list[dict], reconciled: int = 2):
    """exceptions: dicts with claim_number, variance_amount, error_type. Returns a reconcile() stand-in."""
    def reconcile(tpa, client, tolerance):
        rows, excs = [], []
        for i in range(reconciled):
            rows.append({c: None for c in RECON_COLS} | {
                "tpa_code": tpa, "client_code": client, "claim_number": f"CLM-OK-{i}",
                "itd_net_incurred": 100.0, "txn_sum_net_incurred": 100.0, "variance_amount": 0.0,
                "within_tolerance": True, "status": "Reconciled", "error_type": "", "remark": ""})
        for e in exceptions:
            base = {"tpa_code": tpa, "client_code": client, "claim_number": e["claim_number"],
                    "claimant_number": "C-1", "claimant_name": "Name", "policy_number": "P-1",
                    "accident_date": "2026-01-01", "itd_net_incurred": 200.0 + e["variance_amount"],
                    "txn_sum_net_incurred": 200.0, "variance_amount": e["variance_amount"],
                    "status": "Not Reconciled", "rule_id": RULE_ID_BY_TYPE.get(e["error_type"]),
                    "error_type": e["error_type"],
                    "remark": build_remark("Cause.", "Evidence.", e["variance_amount"], "Act."),
                    "evidence_summary": "Evidence.", "supporting_tables_checked": ["claim_transactions"],
                    "source": "RULE_ENGINE", "engine_error_type": e["error_type"],
                    "needs_attention": False, "attention_reason": "", "original_error_type": e["error_type"],
                    "hitl_override_flag": False, "review_round": 1}
            excs.append(base)
            rows.append({c: None for c in RECON_COLS} | {
                "tpa_code": tpa, "client_code": client, "claim_number": e["claim_number"],
                "itd_net_incurred": base["itd_net_incurred"], "txn_sum_net_incurred": 200.0,
                "variance_amount": e["variance_amount"], "within_tolerance": False,
                "status": "Not Reconciled", "error_type": e["error_type"], "remark": base["remark"]})
        excs.sort(key=lambda r: -abs(r["variance_amount"]))
        summary = {"total_claims": len(rows), "reconciled_count": reconciled,
                   "exception_count": len(excs),
                   "reconciliation_rate_pct": round(reconciled / len(rows) * 100, 1) if rows else 0.0,
                   "total_abs_variance": round(sum(abs(e["variance_amount"]) for e in excs), 2),
                   "net_variance": round(sum(e["variance_amount"] for e in excs), 2)}
        return {"rows": rows, "exceptions": excs, "summary": summary}
    return reconcile


def fake_deps(tmp_path: Path, store: FakeStore, reconcile, investigator, *, progress=None,
              write_report_delay: float = 0.0) -> GraphDeps:
    import time

    from agents import reporting_agent

    def write_report(folder, built):
        if write_report_delay:
            time.sleep(write_report_delay)
        return reporting_agent.write_report_files(folder, built)

    def llm_factory(role, selected):
        if role == "reporting":
            raise RuntimeError("no reporting key in tests")     # template narrative, no paid call
        return "fake-llm"

    return GraphDeps(store=store, reconcile=reconcile, investigate=investigator, llm_factory=llm_factory,
                     output_root=tmp_path, progress=progress or (lambda run_id, **f: None),
                     write_report=write_report)


SELECTED_MODELS = {"investigation": {"provider": "anthropic", "model_name": "claude-haiku-5-5"},
                   "reporting": {"provider": "anthropic", "model_name": "claude-haiku-5-5"}}


def initial_state(run_id: str, tolerance: float = 5.0) -> dict:
    return {"run_id": run_id, "tpa_code": TPA, "client_code": CLIENT, "tolerance_limit": tolerance,
            "selected_models": SELECTED_MODELS, "errors": [], "review_round": 1}


class FakeAgentModel(BaseChatModel):
    """Chat model for the create_agent path. Accepts tool binding and always returns one JSON finding."""

    reply: str

    @property
    def _llm_type(self) -> str:
        return "fake-agent-model"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.reply))])


def finding_json(error_type: str = "ERR_UNCLASSIFIED") -> str:
    return json.dumps({"error_type": error_type, "root_cause": "Cause.", "evidence": "Evidence.",
                       "evidence_ids": [], "recommended_action": "Act."})
