"""Tests for the provider registry (model_windows.json top-level ``providers``). Offline."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from terminus.model_profiles import load_provider_table
from terminus.providers.openai_compat import (
    OpenAICompatProvider,
    ProviderConfigError,
    provider_names,
    provider_spec,
)

_CLEAN_ENV_KEYS = (
    "TERMINUS_PROVIDER_API_KEY", "TERMINUS_PROVIDER_BASE_URL", "TERMINUS_PROVIDER_MODEL",
    "TERMINUS_PROVIDER_TIMEOUT", "TERMINUS_PRICE_IN_PER_M", "TERMINUS_PRICE_OUT_PER_M",
    "TERMINUS_THINKING", "TERMINUS_REASONING_EFFORT", "TERMINUS_PROVIDER_KEY_QWEN",
    "TERMINUS_PROVIDER_KEY_FOO", "DEEPSEEK_API_KEY",
)


def _write_table(tmp_path: Path, data: dict) -> Path:
    p = tmp_path / "table.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def _clean(monkeypatch):
    for k in _CLEAN_ENV_KEYS:
        monkeypatch.delenv(k, raising=False)


def test_provider_registry_resolves_table_provider(monkeypatch, tmp_path):
    table = _write_table(tmp_path, {
        "providers": {"qwen": {
            "base_url": "https://example.invalid/v1",
            "model": "qwen4-35b-a3b",
            "key_env": "TERMINUS_PROVIDER_KEY_QWEN",
            "timeout_s": 30,
            "price_in_per_m": 0.06,
            "price_out_per_m": 0.36,
        }},
        "models": {},
    })
    monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table))
    _clean(monkeypatch)
    monkeypatch.setenv("TERMINUS_PROVIDER_KEY_QWEN", "registry-secret-value")

    p = OpenAICompatProvider.from_env("qwen")
    assert p.model == "qwen4-35b-a3b"
    assert p.base_url == "https://example.invalid/v1"
    assert p.timeout == 30.0
    assert p.name == "qwen"
    assert p.cost_known is True
    assert "registry-secret-value" not in repr(p)
    assert provider_names() == ["deepseek", "qwen"]


def test_provider_key_env_defaults_to_namespaced_var(monkeypatch, tmp_path):
    table = _write_table(tmp_path, {"providers": {"foo": {
        "base_url": "https://example.invalid/v1", "model": "foo-model",
    }}})
    monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table))
    _clean(monkeypatch)
    with pytest.raises(ProviderConfigError) as exc:
        OpenAICompatProvider.from_env("foo")
    assert "TERMINUS_PROVIDER_KEY_FOO" in str(exc.value)
    monkeypatch.setenv("TERMINUS_PROVIDER_KEY_FOO", "k")
    p = OpenAICompatProvider.from_env("foo")
    assert p.model == "foo-model" and p.timeout == 60.0


def test_unknown_provider_lists_known(monkeypatch, tmp_path):
    table = _write_table(tmp_path, {"providers": {"qwen": {
        "base_url": "https://example.invalid/v1", "model": "m",
    }}})
    monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table))
    _clean(monkeypatch)
    with pytest.raises(ProviderConfigError) as exc:
        provider_spec("nope")
    msg = str(exc.value)
    assert "unknown provider" in msg and "deepseek" in msg and "qwen" in msg


def test_table_provider_validation(monkeypatch, tmp_path):
    cases = [
        ({"providers": {"bad": {"base_url": "https://x", "model": "m", "unknown": 1}}}, "unknown field"),
        ({"providers": {"bad": {"base_url": "https://x", "model": "m", "key_env": ""}}}, "key_env"),
        ({"providers": {"bad": {"base_url": "", "model": "m"}}}, "base_url"),
        ({"providers": {"bad": {"base_url": "https://x"}}}, "missing model"),
        ({"providers": {"bad": "not-an-object"}}, "must be an object"),
    ]
    for data, needle in cases:
        table = _write_table(tmp_path, data)
        monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table))
        _clean(monkeypatch)
        monkeypatch.setenv("TERMINUS_PROVIDER_KEY_BAD", "k")
        with pytest.raises(ProviderConfigError) as exc:
            OpenAICompatProvider.from_env("bad")
        assert needle in str(exc.value), (needle, str(exc.value))


def test_env_overrides_provider_table(monkeypatch, tmp_path):
    table = _write_table(tmp_path, {"providers": {"qwen": {
        "base_url": "https://example.invalid/v1", "model": "qwen4-35b-a3b",
        "key_env": "TERMINUS_PROVIDER_KEY_QWEN",
    }}})
    monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table))
    _clean(monkeypatch)
    monkeypatch.setenv("TERMINUS_PROVIDER_KEY_QWEN", "k")
    monkeypatch.setenv("TERMINUS_PROVIDER_MODEL", "qwen-other")
    monkeypatch.setenv("TERMINUS_PROVIDER_BASE_URL", "https://override.invalid/v1")
    p = OpenAICompatProvider.from_env("qwen")
    assert p.model == "qwen-other"
    assert p.base_url == "https://override.invalid/v1"


def test_model_profile_base_url_beats_provider_table(monkeypatch, tmp_path):
    table = _write_table(tmp_path, {
        "providers": {"qwen": {"base_url": "https://provider.invalid/v1", "model": "m",
                               "key_env": "TERMINUS_PROVIDER_KEY_QWEN"}},
        "models": {"m": {"base_url": "https://model.invalid/v1"}},
    })
    monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table))
    _clean(monkeypatch)
    monkeypatch.setenv("TERMINUS_PROVIDER_KEY_QWEN", "k")
    assert OpenAICompatProvider.from_env("qwen").base_url == "https://model.invalid/v1"


def test_deepseek_defaults_unchanged(monkeypatch, tmp_path):
    table = _write_table(tmp_path, {"providers": {}, "models": {}})
    monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table))
    _clean(monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    p = OpenAICompatProvider.from_env("deepseek")
    assert p.model == "deepseek-chat"
    assert p.base_url == "https://api.deepseek.com/v1"
    assert p.name == "deepseek"


def test_load_provider_table_tolerates_missing_or_bad(tmp_path):
    empty = tmp_path / "empty.json"
    empty.write_text("{}", encoding="utf-8")
    assert load_provider_table(empty) == {}
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert load_provider_table(bad) == {}


def test_provider_key_env_beats_generic_key(monkeypatch, tmp_path):
    table = _write_table(tmp_path, {"providers": {"qwen": {
        "base_url": "https://example.invalid/v1", "model": "m",
        "key_env": "TERMINUS_PROVIDER_KEY_QWEN",
    }}})
    monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table))
    _clean(monkeypatch)
    monkeypatch.setenv("TERMINUS_PROVIDER_API_KEY", "generic-deepseek-key")
    monkeypatch.setenv("TERMINUS_PROVIDER_KEY_QWEN", "qwen-specific-key")
    assert OpenAICompatProvider.from_env("qwen")._api_key == "qwen-specific-key"


def test_deepseek_still_falls_back_to_generic_key(monkeypatch, tmp_path):
    table = _write_table(tmp_path, {"providers": {}, "models": {}})
    monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table))
    _clean(monkeypatch)
    monkeypatch.setenv("TERMINUS_PROVIDER_API_KEY", "generic-deepseek-key")
    assert OpenAICompatProvider.from_env("deepseek")._api_key == "generic-deepseek-key"


def test_bench_provider_gate_uses_registry(monkeypatch, tmp_path):
    from terminus.bench import BenchError, run_terminus_task

    table = _write_table(tmp_path, {"providers": {"qwen": {
        "base_url": "https://example.invalid/v1", "model": "m",
    }}})
    monkeypatch.setenv("TERMINUS_MODEL_TABLE", str(table))
    with pytest.raises(BenchError) as exc:
        run_terminus_task({"id": "x", "layer": "L1", "prompt": "p"}, Path.cwd(), 1, provider="nope")
    assert "deepseek" in str(exc.value) and "qwen" in str(exc.value)
