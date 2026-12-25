import os
import re

import pytest
import yaml

from app import settings
from app.model_catalog import load_catalog

ROOT = settings.ROOT

ERROR_CODES = {
    "ERR_DUP_TXN", "ERR_MISSING_BATCH", "ERR_TIMING_CUTOFF", "ERR_VOID_MISMATCH",
    "ERR_MANUAL_ADJ", "ERR_ORPHAN_TXN", "ERR_ROUNDING_FX", "ERR_UNCLASSIFIED",
}


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_strict_msgpack_is_enabled():
    assert settings.STRICT_MSGPACK_ENABLED is True
    assert os.environ["LANGGRAPH_STRICT_MSGPACK"] == "true"


def test_models_yaml_max_tokens_is_8000_for_both_roles():
    cfg = load_catalog()
    assert cfg["defaults"]["investigation"]["max_tokens"] == 8000
    assert cfg["defaults"]["reporting"]["max_tokens"] == 8000


@pytest.mark.parametrize(
    "raw, expected",
    [(None, 4), ("", 4), ("abc", 4), ("0", 1), ("-3", 1), ("1", 1), ("2", 2), ("4", 4), ("9", 4)],
)
def test_investigation_concurrency_defaults_and_clamps(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("INVESTIGATION_MAX_CONCURRENCY", raising=False)
    else:
        monkeypatch.setenv("INVESTIGATION_MAX_CONCURRENCY", raw)
    assert settings.investigation_max_concurrency() == expected


def test_env_example_lists_concurrency_setting():
    assert re.search(r"^INVESTIGATION_MAX_CONCURRENCY=4$", _read(".env.example"), re.MULTILINE)


def test_requirements_drop_sqlalchemy_and_tenacity_and_add_jinja2():
    names = {
        re.split(r"[<>=\[ ]", line.strip(), maxsplit=1)[0].lower()
        for line in _read("requirements.txt").splitlines()
        if line.strip() and not line.startswith("#")
    }
    assert "sqlalchemy" not in names
    assert "tenacity" not in names
    assert "jinja2" in names


def test_error_types_match_the_finding_codes_and_have_remediation():
    data = yaml.safe_load(_read("config/error_types.yaml"))
    entries = data["error_types"]
    assert {e["code"] for e in entries} == ERROR_CODES
    assert len(entries) == len(ERROR_CODES)  # no duplicates
    for e in entries:
        for key in ("name", "category", "severity", "default_description", "remediation"):
            assert isinstance(e.get(key), str) and e[key].strip(), f"{e.get('code')} lacks {key}"


def test_investigation_rules_are_complete_and_consistent():
    data = yaml.safe_load(_read("config/investigation_rules.yaml"))
    assert data["fx_drift_max"] == 45.00

    rules = data["rules"]
    assert [r["priority"] for r in rules] == list(range(1, 8))
    assert [r["rule_id"] for r in rules] == [f"RULE_00{i}" for i in range(1, 8)]
    assert [r["tool"] for r in rules] == [
        "check_orphan", "check_manual_adjustment", "check_failed_batch", "check_duplicates",
        "check_void_reversals", "check_late_transactions", "check_rounding_fx",
    ]
    for r in rules:
        assert r["target_error_type"] in ERROR_CODES
        assert r["detection_logic"].strip()


def test_investigation_rules_contain_no_sql():
    text = _read("config/investigation_rules.yaml")
    assert not re.search(r"\b(SELECT|FROM|WHERE|JOIN)\b", text)
