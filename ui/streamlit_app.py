"""Streamlit shell (spec 11). The Run, Review and Report tabs live in ui/*_tab.py.

The UI imports run_manager (for runs and data) and the model catalog (for the selectors). It does not
import the agents or the graph. Only Claude models run. Other providers show as placeholders.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app.settings  # noqa: E402,F401  (must load before any langgraph or langchain import)
import streamlit as st  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from app import run_manager  # noqa: E402
from app.model_catalog import (  # noqa: E402
    default_for,
    load_catalog,
    model_options,
    option_label,
    resolve_selection,
)
from ui import report_tab, review_tab, run_tab  # noqa: E402
from ui.display import escape_dollars  # noqa: E402

load_dotenv(ROOT / ".env")

st.set_page_config(page_title="Claim Reconciliation", layout="wide")
cfg = load_catalog()
options = model_options(cfg)

ROLES = [
    ("investigation", "Investigation Agent model"),
    ("reporting", "Reporting Agent model"),
]

run_id = st.query_params.get("run_id") or None
runs = run_manager.list_runs()
run_row = next((r for r in runs if r["run_id"] == run_id), None)
view = run_manager.get_run_view(run_id) if run_id else None
running = view is not None and view["phase"] == "RUNNING"

with st.sidebar:
    st.header("Run setup")
    st.caption("Only Claude models are active for now. Other models are placeholders.")

    chosen = {}
    for role, title in ROLES:
        st.subheader(title)
        default = default_for(cfg, role)
        start = next(
            (i for i, o in enumerate(options)
             if o["provider"] == default["provider"] and o["model_name"] == default["model_name"]),
            0,
        )
        idx = st.selectbox(
            title,
            options=range(len(options)),
            index=start,
            format_func=lambda i: option_label(options[i]),
            key=f"{role}_model",
        )
        resolved, warning = resolve_selection(cfg, role, options[idx])
        if warning:
            st.warning(escape_dollars(warning))
        chosen[role] = resolved

    st.subheader("Scope and tolerance")
    scopes = run_manager.list_scopes()
    if scopes:
        labels = [f"{s['tpa_code']} / {s['client_code']}" for s in scopes]
        default_idx = next((i for i, s in enumerate(scopes)
                            if (s["tpa_code"], s["client_code"]) == ("TPA01", "CL100")), 0)
        scope_idx = st.selectbox("TPA and client", options=range(len(scopes)), index=default_idx,
                                 format_func=lambda i: labels[i], key="scope")
    else:
        scope_idx = None
        st.warning("No claims found in claim_itd_summary.")
    tolerance = st.number_input(
        "Variance tolerance ($)",
        min_value=0.0,
        max_value=1000.0,
        value=float(os.getenv("TOLERANCE_LIMIT", "5.00")),
        step=0.5,
    )

    if runs:
        ids = [r["run_id"] for r in runs]
        labels_by_id = {r["run_id"]: f"{r['run_id']} · {r['tpa_code']}/{r['client_code']} · {r['status']}"
                        for r in runs}
        pick = st.selectbox(
            "Past runs",
            options=ids,
            index=ids.index(run_id) if run_id in ids else None,
            format_func=lambda i: labels_by_id[i],
            placeholder="Pick a past run",
            key="past_run",
        )
        if pick and pick != run_id:
            st.query_params["run_id"] = pick
            st.rerun()

    if st.button("Start reconciliation run", type="primary", width="stretch",
                 disabled=running or scope_idx is None):
        scope = scopes[scope_idx]
        try:
            new_id = run_manager.start_run(scope["tpa_code"], scope["client_code"], float(tolerance), chosen)
        except ValueError as exc:
            st.error(escape_dollars(str(exc)))
        else:
            st.query_params["run_id"] = new_id
            st.rerun()

st.title("Insurance Claim Reconciliation")
tab_run, tab_review, tab_report = st.tabs(["Run", "Review", "Report"])
with tab_run:
    run_tab.render(run_id, view, run_row, chosen, float(tolerance))
with tab_review:
    review_tab.render(run_id, view)
with tab_report:
    report_tab.render(run_id, view)
