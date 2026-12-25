"""Investigation Agent (spec 8.2 to 8.4). One claim per agent run; at most N runs at once.

The chat model is passed in (built by app/llm_factory.py). This module never imports a provider
SDK and never names a model (D8, D11).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict

import app.settings  # noqa: F401  (must load before any langgraph or langchain import)
from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain.agents.structured_output import ProviderStrategy
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from agents.rule_engine import ERROR_TYPES, RULE_ID_BY_TYPE, RULES, build_remark, classify, collapse
from app.logging_setup import get_logger, log_event
from app.skill_loader import load_skill
from tools.sql_investigation_tools import build_tools

MATCH_TOLERANCE = 0.01
AGENT_TIMEOUT_SECONDS = 120
TOOL_FOR_TYPE = {r["target_error_type"]: r["tool"] for r in RULES}
_log = get_logger("recon.investigation")


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    error_type: Literal["ERR_DUP_TXN", "ERR_MISSING_BATCH", "ERR_TIMING_CUTOFF", "ERR_VOID_MISMATCH",
                        "ERR_MANUAL_ADJ", "ERR_ORPHAN_TXN", "ERR_ROUNDING_FX", "ERR_UNCLASSIFIED"]
    root_cause: str
    evidence: str
    evidence_ids: list[str]
    recommended_action: str


# ---- prompt -------------------------------------------------------------------

def _error_type_lines() -> str:
    return "\n".join(f"- {code}: {e['name']}. {e['default_description']}" for code, e in ERROR_TYPES.items())


def _rule_lines() -> str:
    return "\n".join(
        f"- {r['rule_id']} (priority {r['priority']}, tool {r['tool']}) -> {r['target_error_type']}: "
        f"{r['detection_logic']}"
        for r in RULES)


# Identical for every claim so the provider can cache it.
SYSTEM_PROMPT = "\n\n".join([
    load_skill("investigation"),
    load_skill("investigation-output"),
    "# Error types\n" + _error_type_lines(),
    "# Rules\n" + _rule_lines(),
])


def user_message(claim: dict, feedback: str = "", previous: dict | None = None) -> str:
    """Claim figures, plus reviewer feedback and the earlier remark when re-investigating.
    Claimant name and policy number are never sent (spec 12)."""
    variance = round(float(claim["variance_amount"]), 2)
    lines = [
        "Investigate this claim.",
        f"TPA: {claim['tpa_code']}",
        f"Client: {claim['client_code']}",
        f"Claim number: {claim['claim_number']}",
        f"ITD net incurred: ${float(claim['itd_net_incurred']):,.2f}",
        f"Posted transaction total: ${float(claim['txn_sum_net_incurred']):,.2f}",
        f"Variance (ITD minus transactions): {variance:+,.2f}",
    ]
    if previous:
        lines += [
            "Previous finding, to be re-checked:",
            f"error_type: {previous.get('error_type', '')}",
            f"remark: {previous.get('remark', '')}",
        ]
    if feedback:
        lines += ["Reviewer feedback (address it directly):", feedback]
    return "\n".join(lines)


# ---- agent ----------------------------------------------------------------------

def build_agent(llm, claim: dict):
    return create_agent(
        llm, build_tools(claim),
        system_prompt=SystemMessage(content=[{"type": "text", "text": SYSTEM_PROMPT,
                                              "cache_control": {"type": "ephemeral"}}]),
        response_format=ProviderStrategy(Finding),
        middleware=[ModelCallLimitMiddleware(run_limit=6, exit_behavior="error")],
        checkpointer=False,   # required: otherwise it inherits the sync PostgresSaver and ainvoke fails
    )


def _tool_results(messages) -> tuple[dict, list[str]]:
    """Parsed output of each tool call, plus the tool names in the order they were called."""
    names: dict[str, str] = {}
    for m in messages:
        for call in getattr(m, "tool_calls", None) or []:
            names[call["id"]] = call["name"]
    results: dict[str, dict] = {}
    called: list[str] = []
    for m in messages:
        if not isinstance(m, ToolMessage):
            continue
        name = names.get(m.tool_call_id) or m.name
        if not name:
            continue
        if name not in called:
            called.append(name)
        try:
            results[name] = json.loads(m.content) if isinstance(m.content, str) else {}
        except json.JSONDecodeError:
            results[name] = {}
    return results, called


async def run_agent(llm, claim: dict, feedback: str = "", previous: dict | None = None) -> dict:
    agent = build_agent(llm, claim)
    out = await agent.ainvoke({"messages": [HumanMessage(content=user_message(claim, feedback, previous))]})
    finding = out["structured_response"]
    if not isinstance(finding, Finding):
        finding = Finding.model_validate(finding)
    tool_results, called = _tool_results(out["messages"])
    return {"finding": finding, "tool_results": tool_results, "tools_called": called}


# ---- records --------------------------------------------------------------------

def _all_strings(obj) -> set[str]:
    if isinstance(obj, str):
        return {obj}
    if isinstance(obj, dict):
        out: set[str] = set()
        for v in obj.values():
            out |= _all_strings(v)
        return out
    if isinstance(obj, list):
        out = set()
        for v in obj:
            out |= _all_strings(v)
        return out
    return set()


def _tables(called: list[str], results: dict) -> list[str]:
    """Tables read by the tools that were actually called, in call order."""
    tables: list[str] = []
    for name in called:
        for t in (results.get(name) or {}).get("tables", []):
            if t not in tables:
                tables.append(t)
    return tables


def attention_reasons(variance: float, finding: Finding, engine: dict | None, tool_results: dict) -> list[str]:
    """Spec 8.4. Empty list means no flag."""
    reasons: list[str] = []
    if engine is not None and engine["error_type"] != finding.error_type:
        reasons.append(f"LLM chose {finding.error_type}; rule engine chose {engine['error_type']}")
    if finding.error_type == "ERR_UNCLASSIFIED":
        reasons.append("No single root cause was found")
    seen = _all_strings(tool_results)
    missing = [i for i in finding.evidence_ids if i not in seen]
    if missing:
        reasons.append("Evidence ID not in the tool output: " + ", ".join(missing))
    tool = TOOL_FOR_TYPE.get(finding.error_type)
    expected = (tool_results.get(tool) or {}).get("expected_variance") if tool else None
    if expected is not None and abs(float(expected) - variance) > MATCH_TOLERANCE:
        reasons.append(f"Expected variance {float(expected):,.2f} differs from actual {variance:,.2f}")
    return reasons


def build_llm_record(claim: dict, result: dict, engine: dict | None) -> dict:
    if engine is None:
        raise ValueError("A rule-engine result is required to build an LLM record")
    finding: Finding = result["finding"]
    variance = round(float(claim["variance_amount"]), 2)
    reasons = attention_reasons(variance, finding, engine, result["tool_results"])
    record = dict(claim)
    record.update({
        "error_type": finding.error_type,
        "rule_id": RULE_ID_BY_TYPE.get(finding.error_type),
        "remark": build_remark(finding.root_cause, finding.evidence, variance, finding.recommended_action),
        "evidence_summary": collapse(finding.evidence),
        "supporting_tables_checked": _tables(result["tools_called"], result["tool_results"]),
        "source": "LLM",
        "engine_error_type": engine["error_type"],
        "needs_attention": bool(reasons),
        "attention_reason": "; ".join(reasons),
        "original_error_type": finding.error_type,
        "hitl_override_flag": False,
    })
    return record


def build_fallback_record(claim: dict, engine: dict | None, exc: BaseException) -> dict:
    """Used when the LLM fails. Only the exception class name is stored, never its message."""
    variance = round(float(claim["variance_amount"]), 2)
    kind = type(exc).__name__
    record = dict(claim)
    if engine is None:
        error = ERROR_TYPES["ERR_UNCLASSIFIED"]
        evidence = f"The rule engine could not run ({kind})."
        record.update({
            "error_type": "ERR_UNCLASSIFIED",
            "rule_id": None,
            "evidence_summary": evidence,
            "supporting_tables_checked": [],
            "engine_error_type": "ERR_UNCLASSIFIED",
            "attention_reason": f"Rule engine could not run ({kind}); review the claim manually",
        })
        remark = build_remark(error["default_description"], evidence, variance, error["remediation"])
    else:
        record.update({
            "error_type": engine["error_type"],
            "rule_id": engine["rule_id"],
            "evidence_summary": engine["evidence"],
            "supporting_tables_checked": list(engine["supporting_tables_checked"]),
            "engine_error_type": engine["error_type"],
            "attention_reason": f"LLM investigation failed ({kind}); rule engine result used",
        })
        remark = engine["remark"]
    record.update({
        "remark": remark,
        "source": "RULE_ENGINE",
        "needs_attention": True,
        "original_error_type": record["error_type"],
        "hitl_override_flag": False,
    })
    return record


# ---- batch ----------------------------------------------------------------------

async def investigate_all(claims, make_llm, limit, on_done, *, feedback: str = "",
                          previous: dict | None = None, run_id: str = "") -> list[dict]:
    """Spec 8.3. Returns one record per claim, in input order. A failure affects only its own claim.
    A 401/403 stops further LLM calls in this batch."""
    previous = previous or {}
    sem = asyncio.Semaphore(limit)      # create inside the coroutine
    auth_failed = asyncio.Event()
    llm, llm_error = None, None
    try:
        llm = make_llm()                # also inside: the client belongs to this event loop
    except Exception as exc:
        llm_error = exc

    async def one(claim):
        async with sem:
            started = time.perf_counter()
            engine = None
            try:
                engine = await asyncio.to_thread(classify, claim)      # rule engine
                if llm is None:
                    raise RuntimeError(f"LLM unavailable: {llm_error}")
                if auth_failed.is_set():
                    raise RuntimeError("LLM credentials rejected")
                result = await asyncio.wait_for(
                    run_agent(llm, claim, feedback=feedback, previous=previous.get(claim["claim_number"])),
                    AGENT_TIMEOUT_SECONDS)
                record = build_llm_record(claim, result, engine)
            except Exception as exc:                                   # never reaches gather
                if getattr(exc, "status_code", None) in (401, 403):
                    auth_failed.set()
                record = build_fallback_record(claim, engine, exc)       # engine may be None
            finally:
                on_done(claim["claim_number"])
            log_event(_log, logging.INFO, "claim investigated", run_id=run_id,
                      agent_name="investigation", tpa_code=claim["tpa_code"],
                      claim_number=claim["claim_number"],
                      latency_ms=int((time.perf_counter() - started) * 1000))
            return record

    return await asyncio.gather(*(one(c) for c in claims))             # keeps input order
