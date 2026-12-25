import json
from decimal import Decimal

import pytest

import app.settings  # noqa: F401  (must be the first import of langgraph-related code)
from agents import reporting_agent as rep
from agents.rule_engine import ERROR_TYPES

SECTIONS = [
    "1. Run Scope", "2. Executive Summary", "3. Key Performance Indicators", "4. Root-Cause Breakdown",
    "5. Exception Details", "6. Human Review Summary", "7. Remediation Plan", "8. Run Notes",
]


def exception(claim_number, variance, error_type, remark="Root cause: x | Evidence: y | Impact: z | Action: w",
              **extra):
    base = {"claim_number": claim_number, "variance_amount": variance, "error_type": error_type,
            "remark": remark, "source": "LLM", "needs_attention": False, "hitl_override_flag": False}
    base.update(extra)
    return base


def run_dict(exceptions=None, review_rounds=None, total=353, reconciled=310, hitl_status="APPROVED"):
    exceptions = exceptions if exceptions is not None else [
        exception("CLM-000001", 1200.50, "ERR_DUP_TXN"),
        exception("CLM-000002", -450.25, "ERR_DUP_TXN"),
        exception("CLM-000003", 80.00, "ERR_MANUAL_ADJ", needs_attention=True),
    ]
    exc_count = len(exceptions)
    return {
        "run_id": "run_20260101_120000_abcdef12", "tpa_code": "TPA01", "client_code": "CL100",
        "tolerance_limit": 5.0, "output_dir": "outputs/TPA01_CL100_20260101_120000",
        "selected_models": {"investigation": {"provider": "anthropic", "model_name": "claude-haiku-5-5"},
                            "reporting": {"provider": "anthropic", "model_name": "claude-haiku-5-5"}},
        "reconciliation_summary": {
            "total_claims": total, "reconciled_count": reconciled if exc_count else total,
            "exception_count": exc_count, "reconciliation_rate_pct": round(reconciled / total * 100, 1)
            if exc_count else 100.0,
            "total_abs_variance": round(sum(abs(e["variance_amount"]) for e in exceptions), 2),
            "net_variance": round(sum(e["variance_amount"] for e in exceptions), 2),
        },
        "exceptions": exceptions,
        "review_rounds": review_rounds if review_rounds is not None else [],
        "hitl_status": hitl_status if exc_count else "SKIPPED",
        "reviewed_by": "BSA Tester",
        "started_at": "2026-01-01T12:00:00+00:00", "completed_at": "2026-01-01T12:05:00+00:00",
        "errors": [],
    }


class StubAgent:
    def __init__(self, result):
        self.result = result

    def invoke(self, _):
        if isinstance(self.result, Exception):
            raise self.result
        return {"structured_response": self.result}


def stub_builder(result):
    return lambda llm: StubAgent(result)


def good_narrative(payload_figures_ok=True):
    return rep.ReportNarrative(
        executive_summary="The scope reconciled 310 of 353 claims. The exceptions carry the variance shown.",
        remediation=[rep.RemediationItem(error_type="ERR_DUP_TXN", action="Ask the TPA to void the duplicate.")],
    )


def section(text: str, title: str) -> str:
    """The text of one section, up to the next '## ' (Markdown) or '<h2>' (HTML) heading."""
    if "<h2>" in text:
        start = text.index(f"<h2>{title}</h2>") + len(f"<h2>{title}</h2>")
        end = text.find("<h2>", start)
    else:
        start = text.index(f"## {title}") + len(f"## {title}")
        end = text.find("\n## ", start)
    return text[start:end if end != -1 else len(text)]


# ---- structure ----------------------------------------------------------------

@pytest.mark.parametrize("fmt", ["markdown", "html"])
def test_eight_sections_in_order(fmt):
    built = rep.build_report(run_dict(review_rounds=[{
        "review_round": 1, "action": "APPROVE", "reviewed_by": "BSA", "claim_numbers": [], "feedback": ""}]),
        llm=None)
    text = built[fmt]
    positions = []
    for title in SECTIONS:
        marker = f"<h2>{title}</h2>" if fmt == "html" else f"## {title}"
        assert text.count(marker) == 1, title
        positions.append(text.index(marker))
    assert positions == sorted(positions)


def test_zero_exception_report_keeps_all_sections_and_says_none():
    built = rep.build_report(run_dict(exceptions=[], hitl_status="SKIPPED"), llm=None)
    for fmt in ("markdown", "html"):
        text = built["markdown"] if fmt == "markdown" else built["html"]
        for title in SECTIONS:
            assert title in text
        for title in ("4. Root-Cause Breakdown", "5. Exception Details", "6. Human Review Summary",
                      "7. Remediation Plan"):
            assert "None" in section(text, title), (fmt, title)
    assert built["narrative_source"] == "TEMPLATE"
    assert "no exceptions" in built["markdown"].lower()


def test_markdown_cell_escapes_pipes_and_line_breaks():
    remark = "Root cause: a | b\nnext line | Evidence: c | Impact: d | Action: e"
    built = rep.build_report(run_dict(exceptions=[exception("CLM-000009", 5.0, "ERR_DUP_TXN", remark=remark)]),
                             llm=None)
    row = [line for line in built["markdown"].splitlines() if "CLM-000009" in line][0]
    assert "a \\| b next line \\| Evidence" in row
    # A four-column row has five real column separators; the escaped pipes are not separators.
    real_separators = len(row) - len(row.replace("|", "")) - row.count("\\|")
    assert real_separators == 5


def test_html_escapes_remark_text():
    remark = "Root cause: <script>alert(1)</script> | Evidence: x | Impact: y | Action: z"
    built = rep.build_report(run_dict(exceptions=[exception("CLM-000010", 5.0, "ERR_DUP_TXN", remark=remark)]),
                             llm=None)
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in built["html"]
    assert "<script>alert(1)" not in built["html"]


def test_human_review_rows_and_override_count():
    exceptions = [exception("CLM-000001", 10.0, "ERR_DUP_TXN", hitl_override_flag=True)]
    rounds = [{"review_round": 1, "action": "REJECT", "reviewed_by": "BSA One",
               "claim_numbers": ["CLM-000001"], "feedback": "Recheck | the batch"},
              {"review_round": 2, "action": "APPROVE", "reviewed_by": "BSA Two",
               "claim_numbers": [], "feedback": ""}]
    built = rep.build_report(run_dict(exceptions=exceptions, review_rounds=rounds), llm=None)
    review = section(built["markdown"], "6. Human Review Summary")
    assert "BSA One" in review and "CLM-000001" in review and "Recheck \\| the batch" in review
    assert "Overrides applied: 1" in review
    assert built["metadata"]["review_rounds"] == 2


# ---- narrative figure check and fallbacks ------------------------------------

def test_equal_percentages_are_accepted():
    payload = {"kpis": {"reconciliation_rate": "88.0%"}}
    text = json.dumps(payload)
    narrative = rep.ReportNarrative(executive_summary="Rate is 88% overall.", remediation=[])
    assert rep.check_figures(narrative, text) == []


def test_invented_dollar_figure_triggers_template_fallback():
    run = run_dict()
    bad = rep.ReportNarrative(executive_summary="Total exposure is $99,999.99 across the scope.",
                              remediation=[])
    result = rep.write_narrative(rep.build_payload(run), object(), stub_builder(bad))
    assert result["source"] == "TEMPLATE"
    assert "figure not in the input" in result["reason"] and "99999.99" in result["reason"]


def test_invented_figure_in_remediation_triggers_fallback():
    run = run_dict()
    bad = rep.ReportNarrative(executive_summary="Fine.",
                              remediation=[rep.RemediationItem(error_type="ERR_DUP_TXN",
                                                               action="Recover 12% of the duplicates.")])
    result = rep.write_narrative(rep.build_payload(run), object(), stub_builder(bad))
    assert result["source"] == "TEMPLATE"


def test_llm_failure_triggers_template_fallback():
    run = run_dict()
    result = rep.write_narrative(rep.build_payload(run), object(), stub_builder(RuntimeError("timeout")))
    assert result["source"] == "TEMPLATE"
    assert result["reason"] == "LLM call failed (RuntimeError)"


def test_missing_llm_uses_template():
    result = rep.write_narrative(rep.build_payload(run_dict()), None, None)
    assert result["source"] == "TEMPLATE" and result["reason"] == "LLM unavailable"


def test_llm_narrative_is_used_when_figures_are_clean():
    run = run_dict()
    result = rep.write_narrative(rep.build_payload(run), object(), stub_builder(good_narrative()))
    assert result["source"] == "LLM"
    assert result["executive_summary"].startswith("The scope reconciled 310 of 353")


def test_remediation_fills_missing_types_and_drops_unknown_ones():
    run = run_dict()   # ERR_DUP_TXN and ERR_MANUAL_ADJ are in the input
    odd = rep.ReportNarrative(
        executive_summary="Plain summary.",
        remediation=[rep.RemediationItem(error_type="ERR_MADE_UP", action="Do something."),
                     rep.RemediationItem(error_type="ERR_DUP_TXN", action="Void the duplicate.")])
    result = rep.write_narrative(rep.build_payload(run), object(), stub_builder(odd))
    assert result["source"] == "LLM"
    codes = [r["error_type"] for r in result["remediation"]]
    assert codes == ["ERR_DUP_TXN", "ERR_MANUAL_ADJ"]
    assert result["remediation"][0]["action"] == "Void the duplicate."
    assert result["remediation"][1]["action"] == ERROR_TYPES["ERR_MANUAL_ADJ"]["remediation"]


def test_narrative_is_rendered_with_source_label():
    built = rep.build_report(run_dict(), llm=object(), agent_builder=stub_builder(good_narrative()))
    assert "Narrative source: LLM." in built["markdown"]
    fallback = rep.build_report(run_dict(), llm=None)
    assert "Template (LLM not used: LLM unavailable)" in fallback["markdown"]


def test_payload_has_no_claimant_or_policy_data():
    run = run_dict(exceptions=[exception("CLM-000001", 10.0, "ERR_DUP_TXN",
                                         claimant_name="Jane Example", policy_number="POL-SECRET-9")])
    text = json.dumps(rep.build_payload(run))
    assert "Jane Example" not in text and "POL-SECRET-9" not in text and "CLM-000001" not in text


# ---- metadata and files --------------------------------------------------------

def test_run_metadata_shape(tmp_path):
    built = rep.build_report(run_dict(), llm=None)
    assert set(built["metadata"]) == {
        "run_id", "tpa_code", "client_code", "tolerance_limit", "output_dir", "models", "metrics", "hitl",
        "timestamps", "review_rounds", "fallback_count", "narrative_source"}
    assert set(built["metadata"]["metrics"]) == {
        "total_claims", "reconciled_count", "exception_count", "reconciliation_rate_pct",
        "total_abs_variance", "net_variance"}
    assert built["metadata"]["fallback_count"] == 0     # every sample exception came from the LLM
    assert built["metadata"]["narrative_source"] == "TEMPLATE"


def test_write_report_files_writes_three_files(tmp_path):
    built = rep.build_report(run_dict(), llm=None)
    paths = rep.write_report_files(tmp_path / "out", built)
    assert set(paths) == {"markdown", "html", "metadata"}
    md = (tmp_path / "out" / "reconciliation_report.md").read_text(encoding="utf-8")
    assert md == built["markdown"]
    meta = json.loads((tmp_path / "out" / "run_metadata.json").read_text(encoding="utf-8"))
    assert meta["run_id"] == "run_20260101_120000_abcdef12"


def test_figure_regex_reads_dollars_and_percentages_as_decimals():
    assert rep.figures("-$18,450.75 and 88.0% and $5.00") == {
        Decimal("18450.75"), Decimal("88.0"), Decimal("5.00")}
