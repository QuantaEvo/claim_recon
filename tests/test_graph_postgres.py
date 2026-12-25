"""One run on the real PostgreSQL checkpointer and run tables, through the real create_agent path.
The chat model is a fake, so no paid calls. InMemorySaver hides a missing checkpointer=False or
non-serialisable state; this test does not.
"""
from pathlib import Path

import pytest
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command

import app.settings  # noqa: F401  (must be the first import of langgraph-related code)
from agents.reconciliation_agent import reconcile_scope
from agents.supervisor_agent import new_run_id
from app.db import app_pool
from app.graph import GraphDeps, build_graph
from app.run_manager import _investigate_sync, progress_update
from app.store import PgStore
from tests.fakes import FakeAgentModel, finding_json, initial_state


def _deps(store, tmp_path, llm):
    def llm_factory(role, selected):
        if role == "investigation":
            return llm
        raise RuntimeError("no reporting key in tests")       # template narrative, no paid call
    return GraphDeps(store=store, reconcile=reconcile_scope, investigate=_investigate_sync,
                     llm_factory=llm_factory, output_root=tmp_path, progress=progress_update)


def _cleanup(saver, run_id):
    saver.delete_thread(run_id)
    with app_pool().connection() as conn:
        conn.execute("DELETE FROM reconciliation_runs WHERE run_id = %s", (run_id,))


@pytest.mark.usefixtures("postgres_up")
def test_paused_run_resumes_on_a_new_graph_and_checkpointer(tmp_path):
    """Spec 13: a paused run survives a restart. A second graph and checkpointer finish it."""
    store = PgStore()
    run_id = new_run_id()
    config = {"configurable": {"thread_id": run_id}}
    llm = FakeAgentModel(reply=finding_json("ERR_UNCLASSIFIED"))
    first_saver = PostgresSaver(app_pool())
    first_saver.setup()
    try:
        build_graph(first_saver, _deps(store, tmp_path, llm)).invoke(initial_state(run_id), config)
        assert store.get_run(run_id)["status"] == "AWAITING_HITL"

        # "Restart": nothing from the first graph is reused except what is in PostgreSQL.
        second_saver = PostgresSaver(app_pool())
        second_saver.setup()
        second = build_graph(second_saver, _deps(store, tmp_path, llm))
        decision = {"action": "APPROVE", "reviewed_by": "BSA Restart", "feedback": "",
                    "edited_rows": [], "claim_numbers": []}
        second.invoke(Command(resume=decision), config)

        assert store.get_run(run_id)["status"] == "COMPLETED"
        statuses = {r["hitl_status"] for r in _exception_rows(run_id)}
        assert statuses == {"APPROVED"}
        assert len(_exception_rows(run_id)) == 43
        folder = Path(store.get_run(run_id)["output_folder"])
        assert (folder / "reconciliation_report.html").is_file()
        assert (folder / "investigation_findings.csv").is_file()
    finally:
        _cleanup(first_saver, run_id)


def _exception_rows(run_id):
    with app_pool().connection() as conn:
        return conn.execute("SELECT claim_number, hitl_status FROM reconciliation_exceptions WHERE run_id = %s",
                            (run_id,)).fetchall()


@pytest.mark.usefixtures("postgres_up")
def test_real_create_agent_path_on_postgres_checkpointer(tmp_path):
    store = PgStore()
    run_id = new_run_id()
    config = {"configurable": {"thread_id": run_id}}
    llm = FakeAgentModel(reply=finding_json("ERR_UNCLASSIFIED"))

    def llm_factory(role, selected):
        if role == "investigation":
            return llm
        raise RuntimeError("no reporting key in tests")       # template narrative, no paid call

    saver = PostgresSaver(app_pool())
    saver.setup()
    deps = GraphDeps(store=store, reconcile=reconcile_scope, investigate=_investigate_sync,
                     llm_factory=llm_factory, output_root=tmp_path, progress=progress_update)
    graph = build_graph(saver, deps)
    try:
        graph.invoke(initial_state(run_id, tolerance=5.0), config)
        snap = graph.get_state(config)
        assert snap.interrupts, "the run should pause for review"
        payload = snap.interrupts[0].value
        assert len(payload["exceptions"]) == 43               # TPA01/CL100 reference scope (spec 1)
        sources = {e["claim_number"]: e["source"] for e in payload["exceptions"]}
        assert set(sources.values()) == {"LLM"}, sources
        assert store.get_run(run_id)["status"] == "AWAITING_HITL"
    finally:
        saver.delete_thread(run_id)
        with app_pool().connection() as conn:
            conn.execute("DELETE FROM reconciliation_runs WHERE run_id = %s", (run_id,))
