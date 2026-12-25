"""Report tab (spec 11): KPI row, variance by error type, the full report inline, and 5 downloads.

The report is shown with $ escaped for display only. The file on disk is not changed. HTML is
download-only. Missing files are reported instead of raising.
"""
from __future__ import annotations

import pandas as pd
import streamlit as st

from app import run_manager
from ui.display import escape_dollars, money

# (key in run_manager.get_report_files, file name, button label, mime type)
DOWNLOADS = [
    ("result_csv", "reconciliation_result.csv", "Reconciliation result (CSV)", "text/csv"),
    ("findings_csv", "investigation_findings.csv", "Investigation findings (CSV)", "text/csv"),
    ("markdown", "reconciliation_report.md", "Report (Markdown)", "text/markdown"),
    ("html", "reconciliation_report.html", "Report (HTML)", "text/html"),
    ("metadata", "run_metadata.json", "Run metadata (JSON)", "application/json"),
]


def error_type_table(findings: list[dict]) -> pd.DataFrame:
    """One row per error type: claims, and the sum of absolute variance."""
    if not findings:
        return pd.DataFrame(columns=["error_type", "claims", "abs_variance"])
    df = pd.DataFrame([{"error_type": f["error_type"], "abs_variance": abs(float(f["variance_amount"]))}
                       for f in findings])
    out = df.groupby("error_type", as_index=False).agg(claims=("error_type", "size"),
                                                       abs_variance=("abs_variance", "sum"))
    return out.sort_values("abs_variance", ascending=False).reset_index(drop=True)


def render(run_id: str | None, view: dict | None) -> None:
    if not run_id or view is None or view["phase"] != "COMPLETED":
        st.info("The report appears here when the run completes.")
        return

    values = view.get("values") or {}
    summary = values.get("reconciliation_summary") or {}
    findings = values.get("investigation_results") or []

    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("Claims", f"{int(summary.get('total_claims', 0)):,}")
    k2.metric("Reconciliation rate", escape_dollars(f"{float(summary.get('reconciliation_rate_pct', 0)):.1f}%"))
    k3.metric("Exceptions", f"{int(summary.get('exception_count', 0)):,}")
    k4.metric("Total absolute variance", money(summary.get("total_abs_variance", 0.0)))
    k5.metric("Net variance", money(summary.get("net_variance", 0.0)))

    st.subheader("Exceptions and variance by error type")
    table = error_type_table(findings)
    if table.empty:
        st.caption("None")
    else:
        st.bar_chart(table, x="error_type", y="abs_variance")
        st.dataframe(table, hide_index=True)

    files = run_manager.get_report_files(run_id)
    st.subheader("Report")
    md = files.get("markdown")
    if md is None:
        st.warning("reconciliation_report.md is missing from the output folder.")
    else:
        st.markdown(escape_dollars(md.decode("utf-8")))

    st.subheader("Downloads")
    cols = st.columns(len(DOWNLOADS))
    for col, (key, name, label, mime) in zip(cols, DOWNLOADS):
        data = files.get(key)
        if data is None:
            col.warning(f"{name} is missing.")
            col.download_button(label, data=b"", file_name=name, disabled=True,
                                key=f"dl_{run_id}_{key}")
        else:
            col.download_button(label, data=data, file_name=name, mime=mime, on_click="ignore",
                                key=f"dl_{run_id}_{key}")
