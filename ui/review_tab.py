"""Review tab (spec 9, 11). Shown when the run is AWAITING_REVIEW.

Edits are kept in st.session_state keyed by claim number, not by table row, because Streamlit keeps
editor changes by row position. Decision building is in plain functions so tests need no browser.
The UI imports run_manager only. Error codes come from config/error_types.yaml, the same file the
rule engine reads, so this module does not import agents.
"""
from __future__ import annotations

import hashlib
import math
from functools import lru_cache
from pathlib import Path

import pandas as pd
import streamlit as st
import yaml

from app import run_manager
from ui.display import escape_dollars

ROOT = Path(__file__).resolve().parent.parent
EDITOR_COLUMNS = ["claim_number", "variance_amount", "source", "needs_attention",
                  "error_type", "remark", "send_back", "edited"]
DISABLED_COLUMNS = ["claim_number", "variance_amount", "source", "needs_attention", "edited"]


@lru_cache(maxsize=1)
def error_type_codes() -> tuple[str, ...]:
    data = yaml.safe_load((ROOT / "config" / "error_types.yaml").read_text(encoding="utf-8"))
    return tuple(e["code"] for e in data["error_types"])


def _text(value) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return str(value)


def displayed_findings(findings: list[dict], error_type: str | None = None,
                       attention_only: bool = False) -> list[dict]:
    """The claims the filters show. Hidden claims keep their edits (see merge_editor_rows)."""
    out = []
    for f in findings:
        if error_type and f["error_type"] != error_type:
            continue
        if attention_only and not f.get("needs_attention"):
            continue
        out.append(f)
    return out


def editor_key(run_id: str, review_round: int, claim_numbers: list[str]) -> str:
    """Changes when the displayed claims change, so the editor is rebuilt and cannot move an edit to another claim."""
    digest = hashlib.sha256("\n".join(claim_numbers).encode("utf-8")).hexdigest()[:12]
    return f"review_editor_{run_id}_{review_round}_{digest}"


def overlay(finding: dict, edit: dict | None) -> dict:
    """The current error type, remark and send-back state of one claim: the saved edit, or the finding."""
    if edit is None:
        return {"error_type": finding["error_type"], "remark": _text(finding["remark"]), "send_back": False}
    return {"error_type": edit["error_type"], "remark": edit["remark"], "send_back": edit["send_back"]}


def _is_edited(finding: dict, current: dict) -> bool:
    return (current["error_type"] != finding["error_type"]
            or current["remark"].strip() != _text(finding["remark"]).strip())


def editor_rows(shown: list[dict], edits: dict) -> pd.DataFrame:
    rows = []
    for f in shown:
        cur = overlay(f, edits.get(f["claim_number"]))
        rows.append({
            "claim_number": f["claim_number"],
            "variance_amount": float(f["variance_amount"]),
            "source": f.get("source", ""),
            "needs_attention": bool(f.get("needs_attention", False)),
            "error_type": cur["error_type"],
            "remark": cur["remark"],
            "send_back": cur["send_back"],
            "edited": _is_edited(f, cur),
        })
    return pd.DataFrame(rows, columns=EDITOR_COLUMNS)


def merge_editor_rows(edits: dict, records: list[dict]) -> None:
    """Copies the editor's output into the claim-keyed dict. Rows hidden by a filter are not in
    records, so their edits stay as they are."""
    for r in records:
        edits[r["claim_number"]] = {
            "error_type": _text(r["error_type"]),
            "remark": _text(r["remark"]),
            "send_back": bool(r["send_back"]),
        }


def build_decision(action: str, reviewer: str, feedback: str, findings: list[dict], edits: dict) -> dict:
    """The resume payload (spec 9). Built from ALL findings and the claim-keyed edits, so rows hidden
    by a filter are included. Only changed rows go in edited_rows. claim_numbers is used on REJECT only."""
    edited_rows: list[dict] = []
    send_back: list[str] = []
    for f in findings:
        claim = f["claim_number"]
        edit = edits.get(claim)
        if edit is None:
            continue
        if _is_edited(f, edit):
            edited_rows.append({"claim_number": claim, "error_type": edit["error_type"],
                                "remark": edit["remark"]})
        if edit["send_back"]:
            send_back.append(claim)
    return {
        "action": action,
        "reviewed_by": reviewer,
        "feedback": feedback,
        "edited_rows": edited_rows,
        "claim_numbers": send_back if action == "REJECT" else [],
    }


def _edits_for(run_id: str, review_round: int) -> dict:
    store = st.session_state.setdefault("review_edits", {})
    return store.setdefault(f"{run_id}:{review_round}", {})


def render(run_id: str | None, view: dict | None) -> None:
    if not run_id or view is None:
        st.info("No run selected.")
        return
    if view["phase"] != "AWAITING_REVIEW":
        st.info(f"No review is waiting for this run (phase: {view['phase']}).")
        return

    payload = view["payload"]
    review_round = int(payload["review_round"])
    findings = payload["exceptions"]
    edits = _edits_for(run_id, review_round)
    codes = list(error_type_codes())
    flagged = sum(1 for f in findings if f.get("needs_attention"))

    st.subheader(f"Review round {review_round}")
    st.caption(f"{flagged} of {len(findings)} claims need attention.")
    reviewer = st.text_input("Reviewer name (required)", key=f"reviewer_{run_id}_{review_round}")

    c1, c2 = st.columns(2)
    error_filter = c1.selectbox("Error type", ["All"] + codes, key=f"filter_error_{run_id}_{review_round}")
    attention_only = c2.checkbox("Needs attention only", key=f"filter_attention_{run_id}_{review_round}")
    shown = displayed_findings(findings, None if error_filter == "All" else error_filter, attention_only)
    st.caption(f"Showing {len(shown)} of {len(findings)} claims. Edits to claims that are hidden are kept.")

    claims = [f["claim_number"] for f in shown]
    edited_df = st.data_editor(
        editor_rows(shown, edits),
        key=editor_key(run_id, review_round, claims),
        column_config={
            "claim_number": st.column_config.TextColumn("Claim"),
            "variance_amount": st.column_config.NumberColumn("Variance (USD)", format="%.2f"),
            "source": st.column_config.TextColumn("Source"),
            "needs_attention": st.column_config.CheckboxColumn("Needs attention"),
            "error_type": st.column_config.SelectboxColumn("Error type", options=codes, required=True),
            "remark": st.column_config.TextColumn("Remark", width="large"),
            "send_back": st.column_config.CheckboxColumn("Send back"),
            "edited": st.column_config.CheckboxColumn("Edited"),
        },
        disabled=DISABLED_COLUMNS,
        num_rows="fixed",
        width="stretch",
        hide_index=True,
    )
    merge_editor_rows(edits, pd.DataFrame(edited_df).to_dict("records"))
    if any(e["send_back"] for e in edits.values()):
        st.caption("Checked 'Send back' claims are used only by the Send back button.")

    feedback = st.text_area("Feedback for the Investigation Agent (required to send back)",
                            key=f"feedback_{run_id}_{review_round}")
    b1, b2 = st.columns(2)
    approve = b1.button("Approve and generate report", type="primary", width="stretch",
                        key=f"approve_{run_id}_{review_round}")
    send = b2.button("Send back selected claims", width="stretch", key=f"send_{run_id}_{review_round}")
    if approve or send:
        decision = build_decision("APPROVE" if approve else "REJECT", reviewer, feedback, findings, edits)
        try:
            run_manager.resume_run(run_id, decision)
        except ValueError as exc:
            st.error(escape_dollars(str(exc)))
        else:
            st.rerun()

    st.subheader("Claim detail")
    if not shown:
        st.caption("No claims match the filters.")
        return
    pick = st.selectbox("Claim", claims, key=f"detail_claim_{run_id}_{review_round}")
    finding = next(f for f in shown if f["claim_number"] == pick)
    cur = overlay(finding, edits.get(pick))
    st.markdown(escape_dollars(
        f"**Variance:** ${float(finding['variance_amount']):,.2f}  \n"
        f"**Error type (current):** {cur['error_type']}  \n"
        f"**Rule engine said:** {finding.get('engine_error_type', '')}  \n"
        f"**Attention reason:** {finding.get('attention_reason') or 'none'}  \n"
        f"**Evidence:** {finding.get('evidence_summary', '')}  \n"
        f"**Remark (current):** {cur['remark']}"))

    detail = run_manager.get_claim_detail(run_id, pick)
    _table("ITD summary", [detail["itd_row"]] if detail.get("itd_row") else [])
    _table("Transactions", detail.get("transactions", []))
    _table("ETL batches", detail.get("batches", []))
    _table("Adjustments", detail.get("adjustments", []))


def _table(title: str, rows: list[dict]) -> None:
    st.caption(title)
    if not rows:
        st.caption("None")
        return
    st.dataframe(pd.DataFrame(rows), hide_index=True)
