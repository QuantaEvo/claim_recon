"""Streamlit front end. Phase 1 scope: run setup and model selection only.

Only Claude models run. Other providers show in the dropdowns as placeholders and fall back
to the Claude default with a warning. The pipeline and HITL tabs are added in later phases.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from app.model_catalog import (  # noqa: E402
    default_for,
    load_catalog,
    model_options,
    option_label,
    resolve_selection,
)

load_dotenv(ROOT / ".env")

st.set_page_config(page_title="Claim Reconciliation", layout="wide")
cfg = load_catalog()
options = model_options(cfg)

ROLES = [
    ("investigation", "Investigation Agent model"),
    ("reporting", "Reporting Agent model"),
]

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
            st.warning(warning)
        chosen[role] = resolved

    st.subheader("Tolerance")
    tolerance = st.number_input(
        "Variance tolerance ($)",
        min_value=0.0,
        max_value=1000.0,
        value=float(os.getenv("TOLERANCE_LIMIT", "5.00")),
        step=0.5,
    )

    st.button("Start reconciliation run", type="primary", width="stretch", disabled=True,
              help="Enabled in Phase 4 (LangGraph pipeline).")

st.title("Insurance Claim Reconciliation")
st.info("Phase 1: model selection is ready. Scope selectors, the live pipeline and HITL review "
        "are added in later phases.")

col1, col2, col3 = st.columns(3)
col1.metric("Investigation model", chosen["investigation"]["model_name"])
col2.metric("Reporting model", chosen["reporting"]["model_name"])
col3.metric("Tolerance ($)", f"{tolerance:.2f}")
