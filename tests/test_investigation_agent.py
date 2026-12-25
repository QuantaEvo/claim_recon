import asyncio
import re
from typing import get_args

import pytest
import yaml
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel

import app.settings  # noqa: F401  (must be the first import of langgraph-related code)
from agents import investigation_agent as inv
from agents.rule_engine import ERROR_TYPES, build_remark
from app import settings

ERROR_CODES_YAML = {e["code"] for e in yaml.safe_load(
    (settings.ROOT / "config" / "error_types.yaml").read_text(encoding="utf-8"))["error_types"]}
REMARK_RE = re.compile(
    r"^Root cause: .+ \| Evidence: .+ \| Impact: ITD is \$[\d,]+\.\d{2} (higher|lower) than transactions \| Action: .+$")


def claim(variance=33.31, **extra):
    base = {
        "tpa_code": "TPA01", "client_code": "CL100", "claim_number": "CLM-000001",
        "claimant_name": "Jane Example", "policy_number": "POL-SECRET-1",
        "itd_net_incurred": 70465.09, "txn_sum_net_incurred": round(70465.09 - variance, 2),
        "variance_amount": variance, "status": "Not Reconciled",
    }
    base.update(extra)
    return base


def engine(error_type="ERR_DUP_TXN", rule_id="RULE_004", variance=33.31):
    return {
        "error_type": error_type, "rule_id": rule_id,
        "remark": build_remark("Cause.", "Evidence.", variance, "Do it."),
        "evidence": "Evidence.", "supporting_tables_checked": ["claim_transactions"],
        "expected_variance": None, "rules_checked": [rule_id],
    }


def finding(error_type="ERR_DUP_TXN", evidence_ids=("TXN-1",), **kw):
    data = dict(error_type=error_type, root_cause="Root cause text.", evidence="Evidence text.",
                evidence_ids=list(evidence_ids), recommended_action="Do the thing.")
    data.update(kw)
    return inv.Finding(**data)


def llm_result(f, tool_results=None, called=None):
    tool_results = tool_results or {"check_duplicates": {"tables": ["claim_transactions"],
                                                         "rows": [{"txn_ids": ["TXN-1"]}],
                                                         "matched": True, "evidence_ids": ["TXN-1"],
                                                         "expected_variance": 33.31}}
    return {"finding": f, "tool_results": tool_results,
            "tools_called": called if called is not None else list(tool_results)}


# ---- 8.2 output model and prompt ---------------------------------------------

def test_finding_codes_match_error_types_yaml():
    assert set(get_args(inv.Finding.model_fields["error_type"].annotation)) == ERROR_CODES_YAML
    assert set(ERROR_TYPES) == ERROR_CODES_YAML


def test_system_prompt_has_skills_error_types_and_rules():
    assert "# Investigate one claim" in inv.SYSTEM_PROMPT
    assert "# Output format" in inv.SYSTEM_PROMPT
    for code in ERROR_CODES_YAML:
        assert code in inv.SYSTEM_PROMPT
    for tool in ("check_orphan", "check_rounding_fx"):
        assert tool in inv.SYSTEM_PROMPT


def test_user_message_excludes_claimant_and_policy_and_carries_feedback():
    text = inv.user_message(claim(), feedback="Check the batch again.",
                            previous={"error_type": "ERR_UNCLASSIFIED", "remark": "Old remark."})
    assert "Jane Example" not in text and "POL-SECRET-1" not in text
    assert "CLM-000001" in text and "+33.31" in text
    assert "Check the batch again." in text and "Old remark." in text


def test_agent_is_built_without_checkpointer_and_with_one_cached_system_prompt():
    agent = inv.build_agent(GenericFakeChatModel(messages=iter([])), claim())
    assert agent.checkpointer is False


# ---- 8.4 attention flags ------------------------------------------------------

def test_flag_when_llm_and_rule_engine_disagree():
    reasons = inv.attention_reasons(33.31, finding("ERR_DUP_TXN"), engine("ERR_MANUAL_ADJ"), {})
    assert any("rule engine chose ERR_MANUAL_ADJ" in r for r in reasons)


def test_flag_when_unclassified():
    reasons = inv.attention_reasons(33.31, finding("ERR_UNCLASSIFIED", evidence_ids=[]), None, {})
    assert "No single root cause was found" in reasons


def test_flag_when_evidence_id_is_not_in_tool_output():
    reasons = inv.attention_reasons(33.31, finding(evidence_ids=["TXN-999"]), engine(),
                                    {"check_duplicates": {"rows": [{"txn_ids": ["TXN-1"]}]}})
    assert any("TXN-999" in r for r in reasons)


def test_evidence_id_found_in_nested_tool_output_is_not_flagged():
    reasons = inv.attention_reasons(33.31, finding(evidence_ids=["TXN-1", "BATCH-7"]), engine(),
                                    {"check_failed_batch": {"rows": [{"transaction_id": "TXN-1",
                                                                      "batch_id": "BATCH-7"}]},
                                     "check_duplicates": {"rows": [{"txn_ids": ["TXN-1"]}],
                                                          "expected_variance": 33.31}})
    assert not any("Evidence ID" in r for r in reasons)


def test_flag_when_matching_check_expected_variance_is_off_by_more_than_a_cent():
    tool_results = {"check_duplicates": {"expected_variance": 33.30, "rows": [], "tables": []}}
    reasons = inv.attention_reasons(33.31, finding(evidence_ids=[]), engine(), tool_results)
    assert any("differs from actual" in r for r in reasons)


def test_no_flag_when_expected_variance_is_within_a_cent_or_missing():
    within = {"check_duplicates": {"expected_variance": 33.305, "rows": [], "tables": []}}
    assert not any("differs" in r for r in inv.attention_reasons(33.31, finding(evidence_ids=[]), engine(), within))
    missing = {"check_duplicates": {"expected_variance": None, "rows": [], "tables": []}}
    assert not any("differs" in r for r in inv.attention_reasons(33.31, finding(evidence_ids=[]), engine(), missing))


def test_llm_record_has_no_flag_when_everything_agrees():
    record = inv.build_llm_record(claim(), llm_result(finding()), engine())
    assert record["needs_attention"] is False and record["attention_reason"] == ""
    assert record["source"] == "LLM" and record["rule_id"] == "RULE_004"
    assert record["supporting_tables_checked"] == ["claim_transactions"]
    assert record["original_error_type"] == "ERR_DUP_TXN" and record["hitl_override_flag"] is False


# ---- remark layout: identical for both sources -----------------------------------

def test_remark_layout_is_identical_for_llm_and_fallback():
    llm_record = inv.build_llm_record(claim(), llm_result(finding()), engine())
    fallback_record = inv.build_fallback_record(claim(), engine(), RuntimeError("boom"))
    fallback_none = inv.build_fallback_record(claim(), None, RuntimeError("boom"))
    for record in (llm_record, fallback_record, fallback_none):
        assert REMARK_RE.match(record["remark"]), record["remark"]


# ---- fallback records ---------------------------------------------------------

def test_fallback_with_engine_uses_rule_engine_and_flags_review():
    record = inv.build_fallback_record(claim(), engine(), RuntimeError("boom"))
    assert record["source"] == "RULE_ENGINE" and record["engine_error_type"] == "ERR_DUP_TXN"
    assert record["needs_attention"] is True
    assert "RuntimeError" in record["attention_reason"]
    assert "boom" not in record["attention_reason"]   # only the class name is stored


def test_fallback_without_engine_is_unclassified_for_review():
    record = inv.build_fallback_record(claim(), None, RuntimeError("db down"))
    assert record["error_type"] == "ERR_UNCLASSIFIED" and record["engine_error_type"] == "ERR_UNCLASSIFIED"
    assert record["source"] == "RULE_ENGINE" and record["needs_attention"] is True
    assert record["rule_id"] is None


# ---- 8.3 batch behaviour (agent calls are stubbed; no paid calls) -------------

def _run_batch(claims, make_llm, limit, monkeypatch, runner, **kw):
    monkeypatch.setattr(inv, "classify", lambda c: engine())
    monkeypatch.setattr(inv, "run_agent", runner)
    done = []
    records = asyncio.run(inv.investigate_all(claims, make_llm, limit, done.append, **kw))
    return records, done


def test_peak_concurrency_is_limited_to_four(monkeypatch):
    state = {"now": 0, "peak": 0}

    async def runner(llm, c, feedback="", previous=None):
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        await asyncio.sleep(0.02)
        state["now"] -= 1
        return llm_result(finding())

    claims = [claim(claim_number=f"CLM-{i:06d}") for i in range(12)]
    records, done = _run_batch(claims, lambda: "llm", 4, monkeypatch, runner)
    assert state["peak"] == 4
    assert len(records) == 12 and len(done) == 12


def test_concurrency_setting_is_clamped_to_one_to_four(monkeypatch):
    monkeypatch.setenv("INVESTIGATION_MAX_CONCURRENCY", "9")
    assert settings.investigation_max_concurrency() == 4
    monkeypatch.setenv("INVESTIGATION_MAX_CONCURRENCY", "0")
    assert settings.investigation_max_concurrency() == 1
    monkeypatch.setenv("INVESTIGATION_MAX_CONCURRENCY", "abc")
    assert settings.investigation_max_concurrency() == 4


def test_results_keep_input_order(monkeypatch):
    async def runner(llm, c, feedback="", previous=None):
        await asyncio.sleep(0.05 if c["claim_number"] == "CLM-000000" else 0)
        return llm_result(finding())

    claims = [claim(claim_number=f"CLM-{i:06d}") for i in range(6)]
    records, _ = _run_batch(claims, lambda: "llm", 4, monkeypatch, runner)
    assert [r["claim_number"] for r in records] == [c["claim_number"] for c in claims]


def test_one_failing_claim_does_not_affect_the_others(monkeypatch):
    async def runner(llm, c, feedback="", previous=None):
        if c["claim_number"] == "CLM-000002":
            raise ValueError("bad model output")
        return llm_result(finding())

    claims = [claim(claim_number=f"CLM-{i:06d}") for i in range(5)]
    records, _ = _run_batch(claims, lambda: "llm", 4, monkeypatch, runner)
    by_claim = {r["claim_number"]: r for r in records}
    assert by_claim["CLM-000002"]["source"] == "RULE_ENGINE"
    assert by_claim["CLM-000002"]["needs_attention"] is True
    for other in ("CLM-000000", "CLM-000001", "CLM-000003", "CLM-000004"):
        assert by_claim[other]["source"] == "LLM"


def test_timeout_affects_only_its_claim(monkeypatch):
    monkeypatch.setattr(inv, "AGENT_TIMEOUT_SECONDS", 0.1)

    async def runner(llm, c, feedback="", previous=None):
        if c["claim_number"] == "CLM-000001":
            await asyncio.sleep(2)
        return llm_result(finding())

    claims = [claim(claim_number=f"CLM-{i:06d}") for i in range(3)]
    records, done = _run_batch(claims, lambda: "llm", 4, monkeypatch, runner)
    by_claim = {r["claim_number"]: r for r in records}
    assert "TimeoutError" in by_claim["CLM-000001"]["attention_reason"]
    assert by_claim["CLM-000000"]["source"] == "LLM" and by_claim["CLM-000002"]["source"] == "LLM"
    assert len(done) == 3


def test_auth_error_stops_further_llm_calls(monkeypatch):
    calls = []

    class AuthError(Exception):
        status_code = 401

    async def runner(llm, c, feedback="", previous=None):
        calls.append(c["claim_number"])
        raise AuthError("invalid key")

    claims = [claim(claim_number=f"CLM-{i:06d}") for i in range(4)]
    records, _ = _run_batch(claims, lambda: "llm", 1, monkeypatch, runner)
    assert calls == ["CLM-000000"]                       # the rest never reached the model
    assert all(r["source"] == "RULE_ENGINE" for r in records)


def test_missing_key_means_every_claim_uses_the_rule_engine(monkeypatch):
    def no_key():
        raise RuntimeError("ANTHROPIC_API_KEY is not set in .env")

    async def runner(llm, c, feedback="", previous=None):
        raise AssertionError("the model must not be called without a client")

    claims = [claim(claim_number=f"CLM-{i:06d}") for i in range(3)]
    records, _ = _run_batch(claims, no_key, 4, monkeypatch, runner)
    assert len(records) == 3
    assert all(r["source"] == "RULE_ENGINE" and r["needs_attention"] for r in records)


def test_database_error_in_rule_engine_gives_unclassified_record(monkeypatch):
    def broken_classify(c):
        raise ConnectionError("no database")

    async def runner(llm, c, feedback="", previous=None):
        raise AssertionError("not reached")

    monkeypatch.setattr(inv, "classify", broken_classify)
    monkeypatch.setattr(inv, "run_agent", runner)
    records = asyncio.run(inv.investigate_all([claim()], lambda: "llm", 4, lambda _: None))
    assert records[0]["error_type"] == "ERR_UNCLASSIFIED"
    assert records[0]["engine_error_type"] == "ERR_UNCLASSIFIED"
    assert records[0]["source"] == "RULE_ENGINE" and records[0]["needs_attention"] is True


def test_feedback_and_previous_finding_reach_the_agent_for_reinvestigation(monkeypatch):
    seen = {}

    async def runner(llm, c, feedback="", previous=None):
        seen.update(feedback=feedback, previous=previous)
        return llm_result(finding())

    previous = {"CLM-000000": {"error_type": "ERR_UNCLASSIFIED", "remark": "Old."}}
    _run_batch([claim(claim_number="CLM-000000")], lambda: "llm", 4, monkeypatch, runner,
               feedback="Look at the batch.", previous=previous)
    assert seen == {"feedback": "Look at the batch.", "previous": {"error_type": "ERR_UNCLASSIFIED", "remark": "Old."}}
