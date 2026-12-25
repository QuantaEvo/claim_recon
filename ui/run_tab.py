"""Run tab (spec 11): five stages, selected models, claim counts, progress, and Continue run.

Progress is polled with @st.fragment(run_every=...) while a run is RUNNING. When the phase changes,
the fragment calls st.rerun() once so the other tabs catch up.
"""
from __future__ import annotations

import streamlit as st

from app import run_manager
from ui.display import escape_dollars

STAGES = ["Reconcile", "Investigate", "Review", "Report", "Complete"]


def current_stage(view: dict) -> int:
    """Index into STAGES. The graph reports no progress while the report is written, so Report is shown
    only once the run is COMPLETED. Until then the run stays on Review."""
    phase = view["phase"]
    if phase == "COMPLETED":
        return 4
    if phase == "AWAITING_REVIEW":
        return 2
    progress = view.get("progress") or {}
    stage = progress.get("stage", "starting")
    if stage == "investigate":
        return 1
    if stage == "reconcile_done":
        return 3 if progress.get("exception_count", 0) == 0 else 1
    if stage == "review":
        return 2
    return 0


def counts(view: dict) -> dict:
    summary = (view.get("values") or {}).get("reconciliation_summary")
    if summary:
        return {"total_claims": summary.get("total_claims"),
                "reconciled_count": summary.get("reconciled_count"),
                "exception_count": summary.get("exception_count")}
    progress = view.get("progress") or {}
    return {"total_claims": progress.get("total_claims"),
            "reconciled_count": progress.get("reconciled_count"),
            "exception_count": progress.get("exception_count")}


def _fmt(value) -> str:
    return "—" if value is None else f"{int(value):,}"


def render(run_id: str | None, view: dict | None, run_row: dict | None,
           chosen: dict, tolerance: float) -> None:
    if not run_id or view is None:
        st.subheader("No run selected")
        st.caption("Models and tolerance for the next run:")
        m1, m2, m3 = st.columns(3)
        m1.metric("Investigation model", chosen["investigation"]["model_name"])
        m2.metric("Reporting model", chosen["reporting"]["model_name"])
        m3.metric("Tolerance ($)", f"{tolerance:.2f}")
        return

    st.subheader(f"Run {run_id}")
    if run_row:
        st.caption(escape_dollars(
            f"TPA {run_row['tpa_code']} · client {run_row['client_code']} · "
            f"tolerance ${float(run_row['tolerance_limit']):.2f} · status {run_row['status']}"))
        st.caption(f"Investigation model: {run_row['investigation_model']} · "
                   f"Reporting model: {run_row['reporting_model']}")

    running = view["phase"] == "RUNNING"
    seen_key = f"phase_seen_{run_id}"
    st.session_state[seen_key] = view["phase"]

    @st.fragment(run_every=1.0 if running else None)
    def panel() -> None:
        now = run_manager.get_run_view(run_id)
        if now["phase"] != st.session_state.get(seen_key):
            st.session_state[seen_key] = now["phase"]
            st.rerun()
        _body(run_id, now)

    panel()


def _body(run_id: str, view: dict) -> None:
    phase = view["phase"]
    if phase == "UNKNOWN":
        st.warning("This run ID is not in the database.")
        return
    if phase == "FAILED":
        message = (view.get("progress") or {}).get("error")
        st.error(escape_dollars(f"Run failed: {message}") if message else "Run failed; see the log.")
        return
    if phase == "INTERRUPTED":
        st.warning("This run was cut off, usually by an app restart. Its progress is kept.")
        if st.button("Continue run", type="primary", key=f"continue_{run_id}"):
            try:
                run_manager.continue_run(run_id)
            except ValueError as exc:
                st.error(escape_dollars(str(exc)))
            else:
                st.rerun()
        return

    stage = current_stage(view)
    cols = st.columns(len(STAGES))
    for i, name in enumerate(STAGES):
        done = i < stage or (phase == "COMPLETED" and i == stage)
        mark = "✅" if done else ("▶" if i == stage else "·")
        cols[i].markdown(f"{mark} {name}")

    c = counts(view)
    m1, m2, m3 = st.columns(3)
    m1.metric("Claims", _fmt(c["total_claims"]))
    m2.metric("Reconciled", _fmt(c["reconciled_count"]))
    m3.metric("Exceptions", _fmt(c["exception_count"]))

    progress = view.get("progress") or {}
    if "total" in progress and phase in ("RUNNING", "AWAITING_REVIEW"):
        st.write(f"{progress.get('investigated', 0)} of {progress['total']} claims investigated")

    if phase == "RUNNING":
        st.caption("Working. This panel refreshes every second.")
    elif phase == "AWAITING_REVIEW":
        st.info("Waiting for review. Open the Review tab.")
    elif phase == "COMPLETED":
        st.success("Run complete. See the Report tab.")
