"""Reporting Agent (spec 10). The LLM writes only the executive summary and one remediation action
per error type. Every figure, table and section is produced by Python from templates/ (D9).
"""
from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel, ConfigDict

import app.settings  # noqa: F401  (must load before any langgraph or langchain import)
from langchain.agents import create_agent
from langchain.agents.structured_output import ProviderStrategy
from langchain_core.messages import HumanMessage

from agents.rule_engine import ERROR_TYPES
from app.skill_loader import load_skill

TEMPLATES_DIR = app.settings.ROOT / "templates"
REPORT_MD = "reconciliation_report.md"
REPORT_HTML = "reconciliation_report.html"
RUN_METADATA = "run_metadata.json"


class RemediationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    error_type: str
    action: str


class ReportNarrative(BaseModel):
    model_config = ConfigDict(extra="forbid")
    executive_summary: str
    remediation: list[RemediationItem]


# ---- formatting -----------------------------------------------------------------

def money(value) -> str:
    v = round(float(value), 2)
    return f"-${abs(v):,.2f}" if v < 0 else f"${v:,.2f}"


def pct(value) -> str:
    return f"{float(value):.1f}%"


def md_cell(value) -> str:
    """One line, and a pipe cannot end the table cell early."""
    text = " ".join(str(value if value is not None else "").split())
    return text.replace("|", "\\|")


def _env(autoescape: bool) -> Environment:
    env = Environment(loader=FileSystemLoader(TEMPLATES_DIR), autoescape=autoescape,
                      trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True)
    env.filters["md"] = md_cell
    return env


_md_env = _env(autoescape=False)
_html_env = _env(autoescape=True)


# ---- figure check (spec 10) -------------------------------------------------------

_FIGURE_RE = re.compile(r"-?\$-?\d[\d,]*(?:\.\d+)?|-?\d[\d,]*(?:\.\d+)?%")


def _figure_value(token: str) -> Decimal:
    return Decimal(token.replace("$", "").replace("%", "").replace(",", "").replace("-", ""))


def figures(text: str) -> set[Decimal]:
    """Every $ or % figure in the text, as a number. 88% and 88.0% compare equal."""
    return {_figure_value(m.group(0)) for m in _FIGURE_RE.finditer(text)}


def check_figures(narrative: ReportNarrative, payload_text: str) -> list[str]:
    """Figures in the LLM text that are not in the input. Empty list means the text is clean."""
    allowed = figures(payload_text)
    texts = [narrative.executive_summary] + [r.action for r in narrative.remediation]
    offending = {str(v) for text in texts for v in figures(text) if v not in allowed}
    return sorted(offending)


# ---- narrative --------------------------------------------------------------------

def build_narrative_agent(llm):
    return create_agent(
        llm, [],
        system_prompt=load_skill("reporting"),
        response_format=ProviderStrategy(ReportNarrative),
        checkpointer=False,
    )


def _plural(count, word: str) -> str:
    n = int(count)
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def template_narrative(payload: dict) -> dict:
    scope, k, review = payload["scope"], payload["kpis"], payload["review"]
    if int(k["exception_count"]) == 0:
        summary = (
            f"{scope['tpa_code']} / {scope['client_code']} has no exceptions. "
            f"{k['reconciled_count']} of {k['total_claims']} claims reconciled within the tolerance "
            f"of {scope['tolerance']}. No human review changes were needed."
        )
    else:
        largest, most = payload["largest_variance_type"], payload["most_claims_type"]
        attention = int(payload["attention"]["claims_flagged"])
        if int(review["rounds"]) == 0:
            review_text = "no human review was needed"
        else:
            review_text = (f"{_plural(review['rounds'], 'review round')} with "
                           f"{_plural(review['override_count'], 'override')}, final status {review['final_status']}")
        summary = (
            f"{scope['tpa_code']} / {scope['client_code']}: {k['reconciled_count']} of {k['total_claims']} "
            f"claims reconciled ({k['reconciliation_rate']}). {_plural(k['exception_count'], 'exception')} carry a "
            f"total absolute variance of {k['total_abs_variance']}. The largest variance is "
            f"{largest['error_type']} ({largest['abs_variance']}), and the most claims are in "
            f"{most['error_type']} ({_plural(most['claims'], 'claim')}). Human review: {review_text}. "
            + (f"Start with the {_plural(attention, 'claim')} flagged for attention."
               if attention else "No claims were flagged for attention.")
        )
    return {
        "executive_summary": summary,
        "remediation": [{"error_type": t["error_type"], "action": ERROR_TYPES[t["error_type"]]["remediation"]}
                        for t in payload["error_types"]],
        "source": "TEMPLATE",
        "reason": "",
    }


def merge_remediation(payload: dict, items) -> list[dict]:
    """One action per error type in the input. Missing types get the YAML text; unknown types are dropped."""
    wanted = [t["error_type"] for t in payload["error_types"]]
    given: dict[str, str] = {}
    for item in items:
        if item.error_type in wanted and item.error_type not in given:
            given[item.error_type] = item.action.strip()
    return [{"error_type": code, "action": given.get(code) or ERROR_TYPES[code]["remediation"]}
            for code in wanted]


def write_narrative(payload: dict, llm, agent_builder=None) -> dict:
    """Returns {executive_summary, remediation, source: LLM|TEMPLATE, reason}.
    Any LLM failure or an invented $/% figure falls back to the template text."""
    fallback = template_narrative(payload)
    if llm is None:
        return {**fallback, "reason": "LLM unavailable"}
    text = json.dumps(payload, sort_keys=True, indent=2)
    try:
        agent = (agent_builder or build_narrative_agent)(llm)
        out = agent.invoke({"messages": [HumanMessage(content=text)]})
        generated = out["structured_response"]
        if not isinstance(generated, ReportNarrative):
            generated = ReportNarrative.model_validate(generated)
    except Exception as exc:
        return {**fallback, "reason": f"LLM call failed ({type(exc).__name__})"}
    offending = check_figures(generated, text)
    if offending:
        return {**fallback, "reason": "figure not in the input: " + ", ".join(offending)}
    return {
        "executive_summary": generated.executive_summary.strip(),
        "remediation": merge_remediation(payload, generated.remediation),
        "source": "LLM",
        "reason": "",
    }


# ---- payload and context ------------------------------------------------------------

def _breakdown(exceptions: list[dict]) -> list[dict]:
    slots: dict[str, dict] = {}
    for e in exceptions:
        slot = slots.setdefault(e["error_type"], {"claims": 0, "abs": 0.0})
        slot["claims"] += 1
        slot["abs"] += abs(float(e["variance_amount"]))
    total = len(exceptions)
    rows = []
    for code, slot in slots.items():
        meta = ERROR_TYPES[code]
        rows.append({
            "error_type": code, "name": meta["name"], "severity": meta["severity"],
            "claims": slot["claims"],
            "pct": slot["claims"] / total * 100 if total else 0.0,
            "abs_variance": round(slot["abs"], 2),
        })
    rows.sort(key=lambda r: (-r["claims"], r["error_type"]))
    return rows


def build_payload(run: dict) -> dict:
    """The only data the LLM sees: formatted figures and error codes. No claimant or policy data."""
    s = run["reconciliation_summary"]
    rows = _breakdown(run["exceptions"])
    total, exc = int(s["total_claims"]), int(s["exception_count"])
    exc_rate = round(exc / total * 100, 1) if total else 0.0
    overrides = sum(1 for e in run["exceptions"] if e.get("hitl_override_flag"))
    attention = sum(1 for e in run["exceptions"] if e.get("needs_attention"))
    largest = max(rows, key=lambda r: r["abs_variance"], default=None)
    most = rows[0] if rows else None
    return {
        "scope": {"tpa_code": run["tpa_code"], "client_code": run["client_code"],
                  "tolerance": money(run["tolerance_limit"])},
        "kpis": {
            "total_claims": str(total),
            "reconciled_count": str(int(s["reconciled_count"])),
            "reconciliation_rate": pct(s["reconciliation_rate_pct"]),
            "exception_count": str(exc),
            "exception_rate": pct(exc_rate),
            "total_abs_variance": money(s["total_abs_variance"]),
            "net_variance": money(s["net_variance"]),
        },
        "error_types": [{
            "error_type": r["error_type"], "name": r["name"], "severity": r["severity"],
            "claims": str(r["claims"]), "pct_of_exceptions": pct(r["pct"]),
            "abs_variance": money(r["abs_variance"]),
        } for r in rows],
        "largest_variance_type": ({"error_type": largest["error_type"], "abs_variance": money(largest["abs_variance"])}
                                  if largest else None),
        "most_claims_type": ({"error_type": most["error_type"], "claims": str(most["claims"])}
                             if most else None),
        "review": {"final_status": run["hitl_status"], "rounds": str(len(run.get("review_rounds") or [])),
                   "override_count": str(overrides)},
        "attention": {"claims_flagged": str(attention)},
    }


def build_report(run: dict, llm, agent_builder=None) -> dict:
    """run keys: run_id, tpa_code, client_code, tolerance_limit, output_dir, selected_models,
    reconciliation_summary, exceptions (final ExceptionRecords), review_rounds (hitl_review_log rows),
    hitl_status, reviewed_by, started_at, completed_at, errors.

    Returns {"markdown", "html", "metadata", "narrative_source"} as text. Nothing is written here."""
    s = run["reconciliation_summary"]
    exceptions = run["exceptions"]
    review_rounds = run.get("review_rounds") or []
    models = run["selected_models"]
    payload = build_payload(run)
    narrative = write_narrative(payload, llm, agent_builder)
    overrides = sum(1 for e in exceptions if e.get("hitl_override_flag"))
    fallback_count = sum(1 for e in exceptions if e.get("source") == "RULE_ENGINE")
    label = "LLM" if narrative["source"] == "LLM" else f"Template (LLM not used: {narrative['reason'] or 'not run'})"

    kpis = payload["kpis"]
    context = {
        "run": {
            "run_id": run["run_id"], "tpa_code": run["tpa_code"], "client_code": run["client_code"],
            "tolerance": money(run["tolerance_limit"]),
            "started_at": run["started_at"], "completed_at": run["completed_at"],
        },
        "models": [
            {"role": "Investigation", "text": f"{models['investigation']['provider']} / {models['investigation']['model_name']}"},
            {"role": "Reporting", "text": f"{models['reporting']['provider']} / {models['reporting']['model_name']}"},
        ],
        "narrative": {"executive_summary": narrative["executive_summary"], "source": narrative["source"],
                      "label": label},
        "kpis": [
            {"label": "Total claims", "value": kpis["total_claims"]},
            {"label": "Reconciled", "value": f"{kpis['reconciled_count']} ({kpis['reconciliation_rate']})"},
            {"label": "Exceptions", "value": f"{kpis['exception_count']} ({kpis['exception_rate']})"},
            {"label": "Total absolute variance (exceptions)", "value": kpis["total_abs_variance"]},
            {"label": "Net variance (exceptions)", "value": kpis["net_variance"]},
        ],
        "breakdown": [{
            "error_type": r["error_type"], "name": r["name"], "claims": str(r["claims"]),
            "pct": pct(r["pct"]), "abs_variance": money(r["abs_variance"]), "severity": r["severity"],
        } for r in _breakdown(exceptions)],
        "exceptions": [{
            "claim_number": e["claim_number"], "variance": money(e["variance_amount"]),
            "error_type": e["error_type"], "remark": e.get("remark", ""),
        } for e in exceptions],
        "reviews": [{
            "round": str(r["review_round"]), "action": r["action"], "reviewer": r["reviewed_by"],
            "claims": ", ".join(r.get("claim_numbers") or []) or "-",
            "feedback": r.get("feedback") or "-",
        } for r in review_rounds],
        "overrides": str(overrides),
        "remediation": narrative["remediation"],
        "notes": {
            "investigation_model": f"{models['investigation']['provider']} / {models['investigation']['model_name']}",
            "reporting_model": f"{models['reporting']['provider']} / {models['reporting']['model_name']}",
            "fallback_count": str(fallback_count),
            "errors": list(run.get("errors") or []),
        },
    }
    metadata = {
        "run_id": run["run_id"],
        "tpa_code": run["tpa_code"],
        "client_code": run["client_code"],
        "tolerance_limit": round(float(run["tolerance_limit"]), 2),
        "output_dir": str(run["output_dir"]),
        "models": models,
        "metrics": {
            "total_claims": int(s["total_claims"]),
            "reconciled_count": int(s["reconciled_count"]),
            "exception_count": int(s["exception_count"]),
            "reconciliation_rate_pct": float(s["reconciliation_rate_pct"]),
            "total_abs_variance": round(float(s["total_abs_variance"]), 2),
            "net_variance": round(float(s["net_variance"]), 2),
        },
        "hitl": {"status": run["hitl_status"], "overrides_applied": overrides,
                 "reviewed_by": run.get("reviewed_by", "")},
        "timestamps": {"started_at": run["started_at"], "completed_at": run["completed_at"]},
        "review_rounds": len(review_rounds),
        "fallback_count": fallback_count,
        "narrative_source": narrative["source"],
    }
    return {
        "markdown": _md_env.get_template("report.md.j2").render(**context),
        "html": _html_env.get_template("report.html.j2").render(**context),
        "metadata": metadata,
        "narrative_source": narrative["source"],
    }


def write_report_files(output_dir, built: dict) -> dict[str, str]:
    """Writes the Markdown, HTML and run_metadata.json files. Returns the report_paths entries."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    md_path, html_path, meta_path = out / REPORT_MD, out / REPORT_HTML, out / RUN_METADATA
    md_path.write_text(built["markdown"], encoding="utf-8")
    html_path.write_text(built["html"], encoding="utf-8")
    meta_path.write_text(json.dumps(built["metadata"], indent=2, ensure_ascii=False), encoding="utf-8")
    return {"markdown": str(md_path), "html": str(html_path), "metadata": str(meta_path)}
