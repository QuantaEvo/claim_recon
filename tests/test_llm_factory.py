import copy

import pytest

from app import llm_factory
from app.llm_factory import get_llm
from app.model_catalog import load_catalog

FAKE_KEY = "sk-ant-test-not-a-real-key"


@pytest.fixture
def anthropic_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)


def test_claude_haiku_gets_no_temperature(anthropic_key):
    llm = get_llm("investigation", "anthropic", "claude-haiku-5-5")
    assert llm.temperature is None
    assert "temperature" not in llm.model_fields_set
    assert llm.max_tokens == 8000
    assert llm.max_retries == 3
    assert llm.model == "claude-haiku-5-5"


def test_claude_sonnet_gets_no_temperature(anthropic_key):
    llm = get_llm("reporting", "anthropic", "claude-sonnet-5-6")
    assert "temperature" not in llm.model_fields_set
    assert llm.max_tokens == 8000


def test_temperature_is_passed_only_when_the_model_allows_it(anthropic_key, monkeypatch):
    cfg = copy.deepcopy(load_catalog())
    for m in cfg["providers"]["anthropic"]["models"]:
        m["allow_temperature"] = True
    monkeypatch.setattr(llm_factory, "load_catalog", lambda: cfg)
    llm = get_llm("reporting", "anthropic", "claude-haiku-5-5")
    assert llm.temperature == 0.2


def test_missing_key_raises(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        get_llm("investigation", "anthropic", "claude-haiku-5-5")


def test_placeholder_key_raises(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "your-anthropic-api-key")
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        get_llm("investigation", "anthropic", "claude-haiku-5-5")


def test_inactive_provider_raises(anthropic_key):
    with pytest.raises(ValueError, match="not enabled"):
        get_llm("investigation", "openai", "gpt-6-luna")


def test_provider_change_without_matching_model_raises(anthropic_key):
    with pytest.raises(ValueError, match="not listed under provider 'anthropic'"):
        get_llm("investigation", "anthropic", "gpt-6-luna")


def test_unknown_role_raises(anthropic_key):
    with pytest.raises(ValueError, match="Unknown agent role"):
        get_llm("judge", "anthropic", "claude-haiku-5-5")


def test_enabled_but_unwired_provider_is_refused_before_import(monkeypatch):
    cfg = copy.deepcopy(load_catalog())
    cfg["providers"]["openai"]["enabled"] = True
    monkeypatch.setattr(llm_factory, "load_catalog", lambda: cfg)
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    with pytest.raises(NotImplementedError, match="not wired"):
        get_llm("investigation", "openai", "gpt-6-luna")
