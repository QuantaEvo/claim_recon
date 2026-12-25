"""The only module the UI calls for runs and data (spec 6). Runs execute in background threads.
Worker threads write progress to a lock-protected module dict and never touch Streamlit.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path

import app.settings  # noqa: F401  (must load before any langgraph or langchain import)
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command

from agents.investigation_agent import investigate_all
from agents.reconciliation_agent import reconcile_scope
from agents.rule_engine import ERROR_TYPES
from agents.supervisor_agent import new_run_id, validate_request
from app.db import app_pool
from app.graph import FINDINGS_NAME, RESULT_NAME, GraphDeps, build_graph
from app.llm_factory import get_llm
from app.logging_setup import get_logger, log_event
from app.store import PgStore

ROOT = app.settings.ROOT
PHASES = ("UNKNOWN", "RUNNING", "AWAITING_REVIEW", "COMPLETED", "FAILED", "INTERRUPTED")
REPORT_FILES = {
    "result_csv": RESULT_NAME, "findings_csv": FINDINGS_NAME,
    "markdown": "reconciliation_report.md", "html": "reconciliation_report.html",
    "metadata": "run_metadata.json",
}
_log = get_logger("recon.run_manager")

_LOCK = threading.Lock()
_PROGRESS: dict[str, dict] = {}      # run_id -> progress fields, written by worker threads
_ACTIVE: dict[str, threading.Thread] = {}


def progress_update(run_id: str, **fields) -> None:
    with _LOCK:
        _PROGRESS.setdefault(run_id, {}).update(fields)


def _progress(run_id: str) -> dict:
    with _LOCK:
        return dict(_PROGRESS.get(run_id, {}))


def _is_active(run_id: str) -> bool:
    with _LOCK:
        thread = _ACTIVE.get(run_id)
        return thread is not None and thread.is_alive()


# ---- decision validation (spec 9) ----------------------------------------------

def validate_decision(decision: dict, run_claims: set[str]) -> dict:
    """Raises ValueError with a readable message. Returns the cleaned decision used to resume."""
    action = decision.get("action")
    if action not in ("APPROVE", "REJECT"):
        raise ValueError("The action must be APPROVE or REJECT.")
    reviewer = (decision.get("reviewed_by") or "").strip()
    if not reviewer:
        raise ValueError("Enter the reviewer name before submitting.")
    feedback = (decision.get("feedback") or "").strip()

    edited = []
    for row in decision.get("edited_rows") or []:
        claim = row.get("claim_number")
        if claim not in run_claims:
            raise ValueError(f"Claim {claim} is not part of this run.")
        if row.get("error_type") not in ERROR_TYPES:
            raise ValueError(f"'{row.get('error_type')}' is not a valid error type for claim {claim}.")
        remark = (row.get("remark") or "").strip()
        if not remark:
            raise ValueError(f"The remark for claim {claim} is empty.")
        edited.append({"claim_number": claim, "error_type": row["error_type"], "remark": remark})

    claims = list(decision.get("claim_numbers") or [])
    for claim in claims:
        if claim not in run_claims:
            raise ValueError(f"Claim {claim} is not part of this run.")
    if action == "REJECT":
        if not claims:
            raise ValueError("Check at least one claim to send back.")
        if not feedback:
            raise ValueError("Write feedback before sending claims back.")
    return {"action": action, "reviewed_by": reviewer, "feedback": feedback,
            "edited_rows": edited, "claim_numbers": claims if action == "REJECT" else []}


# ---- manager ----------------------------------------------------------------------

class RunManager:
    def __init__(self, graph, store):
        self.graph = graph
        self.store = store

    def _config(self, run_id: str) -> dict:
        return {"configurable": {"thread_id": run_id}}

    def _start(self, run_id: str, work, guard=None) -> None:
        with _LOCK:
            if guard is not None:
                guard()
            thread = _ACTIVE.get(run_id)
            if thread is not None and thread.is_alive():
                raise ValueError("This run is already working. Wait for it to finish.")
            thread = threading.Thread(target=self._work, args=(run_id, work), daemon=True,
                                      name=f"run-{run_id}")
            _ACTIVE[run_id] = thread
        thread.start()

    def _work(self, run_id: str, work) -> None:
        try:
            work()
        except Exception as exc:                 # FAILED is final (spec 6)
            try:
                self.store.set_run_status(run_id, "FAILED")
            except Exception:
                pass
            progress_update(run_id, stage="failed", error=f"{type(exc).__name__}: {str(exc)[:300]}")
            log_event(_log, logging.ERROR, "run failed", run_id=run_id, agent_name="run_manager")
        finally:
            with _LOCK:
                _ACTIVE.pop(run_id, None)

    def start_run(self, tpa_code: str, client_code: str, tolerance: float, models: dict) -> str:
        validate_request(tpa_code, client_code, tolerance, models, scope_exists=self.store.scope_exists)
        run_id = new_run_id()
        initial = {
            "run_id": run_id, "tpa_code": tpa_code, "client_code": client_code,
            "tolerance_limit": float(tolerance), "selected_models": models, "errors": [], "review_round": 1,
        }
        progress_update(run_id, stage="starting", error="")
        self._start(run_id, lambda: self.graph.invoke(initial, self._config(run_id)))
        return run_id

    def get_run_view(self, run_id: str) -> dict:
        progress = _progress(run_id)
        if _is_active(run_id):
            return {"run_id": run_id, "phase": "RUNNING", "values": {}, "payload": None, "progress": progress}
        row = self.store.get_run(run_id)
        if row is not None and row.get("status") == "FAILED":
            return {"run_id": run_id, "phase": "FAILED", "values": {}, "payload": None, "progress": progress}
        snap = self.graph.get_state(self._config(run_id))
        if not snap.values:
            return {"run_id": run_id, "phase": "UNKNOWN", "values": {}, "payload": None, "progress": progress}
        if snap.interrupts:
            return {"run_id": run_id, "phase": "AWAITING_REVIEW", "values": dict(snap.values),
                    "payload": snap.interrupts[0].value, "progress": progress}
        if not snap.next:
            return {"run_id": run_id, "phase": "COMPLETED", "values": dict(snap.values), "payload": None,
                    "progress": progress}
        return {"run_id": run_id, "phase": "INTERRUPTED", "values": dict(snap.values), "payload": None,
                "progress": progress}

    def resume_run(self, run_id: str, decision: dict) -> None:
        view = self.get_run_view(run_id)
        if view["phase"] == "RUNNING":
            raise ValueError("This run is already working. Wait for it to finish.")
        if view["phase"] != "AWAITING_REVIEW":
            raise ValueError(f"This run is not waiting for review (current phase: {view['phase']}).")
        claims = {e["claim_number"] for e in view["payload"]["exceptions"]}
        clean = validate_decision(decision, claims)          # validated before anything resumes
        self._start(run_id, lambda: self.graph.invoke(Command(resume=clean), self._config(run_id)))

    def continue_run(self, run_id: str) -> None:
        view = self.get_run_view(run_id)
        if view["phase"] != "INTERRUPTED":
            raise ValueError(f"Only an interrupted run can be continued (current phase: {view['phase']}).")
        self._start(run_id, lambda: self.graph.invoke(None, self._config(run_id)))

    def list_runs(self) -> list[dict]:
        return self.store.list_runs()

    def list_scopes(self) -> list[dict]:
        return self.store.list_scopes()

    def get_claim_detail(self, run_id: str, claim_number: str) -> dict:
        row = self.store.get_run(run_id)
        if row is None:
            raise ValueError(f"Unknown run {run_id}.")
        evidence = self.store.claim_evidence(row["tpa_code"], claim_number)
        return {"finding": self.store.get_exception(run_id, claim_number), **evidence}

    def get_report_files(self, run_id: str) -> dict[str, bytes | None]:
        row = self.store.get_run(run_id)
        if row is None or not row.get("output_folder"):
            return {key: None for key in REPORT_FILES}
        folder = Path(row["output_folder"])
        out: dict[str, bytes | None] = {}
        for key, name in REPORT_FILES.items():
            path = folder / name
            out[key] = path.read_bytes() if path.is_file() else None
        return out


# ---- wiring ------------------------------------------------------------------------

def _investigate_sync(claims, make_llm, limit, *, feedback, previous, run_id, on_done):
    return asyncio.run(investigate_all(claims, make_llm, limit, on_done,
                                       feedback=feedback, previous=previous, run_id=run_id))


def _llm_for(role: str, selected: dict):
    choice = selected[role]
    return get_llm(role, choice["provider"], choice["model_name"])


def default_deps(store=None) -> GraphDeps:
    return GraphDeps(
        store=store or PgStore(),
        reconcile=reconcile_scope,
        investigate=_investigate_sync,
        llm_factory=_llm_for,
        output_root=ROOT / "outputs",
        progress=progress_update,
    )


_manager: RunManager | None = None


def get_manager() -> RunManager:
    """Compiles the graph once, with the PostgreSQL checkpointer, and calls setup() once."""
    global _manager
    with _LOCK:
        if _manager is None:
            saver = PostgresSaver(app_pool())
            saver.setup()
            store = PgStore()
            _manager = RunManager(build_graph(saver, default_deps(store)), store)
        return _manager


# Module-level API used by the UI.
def start_run(tpa_code, client_code, tolerance, models) -> str:
    return get_manager().start_run(tpa_code, client_code, tolerance, models)


def resume_run(run_id, decision) -> None:
    get_manager().resume_run(run_id, decision)


def continue_run(run_id) -> None:
    get_manager().continue_run(run_id)


def get_run_view(run_id) -> dict:
    return get_manager().get_run_view(run_id)


def list_runs() -> list[dict]:
    return get_manager().list_runs()


def list_scopes() -> list[dict]:
    return get_manager().list_scopes()


def get_claim_detail(run_id, claim_number) -> dict:
    return get_manager().get_claim_detail(run_id, claim_number)


def get_report_files(run_id) -> dict[str, bytes | None]:
    return get_manager().get_report_files(run_id)
