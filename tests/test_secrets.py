"""Tests for Terminus-owned secret file loader (G1)."""
from __future__ import annotations

import os

import pytest

from terminus.secrets import SecretFileError, default_secret_file, load_terminus_env, parse_env_text


def test_parse_only_terminus_keys_and_quotes():
    text = '''
# comment
TERMINUS_PROVIDER_API_KEY="abc123"
TERMINUS_HOME=/tmp/state
FEISHU_APP_ID=should_ignore
DEEPSEEK_API_KEY=also_ignore
BAD LINE
'''
    out = parse_env_text(text)
    assert out == {"TERMINUS_PROVIDER_API_KEY": "abc123", "TERMINUS_HOME": "/tmp/state"}


def test_load_sets_env_without_override(tmp_path):
    f = tmp_path / "secrets.env"
    f.write_text("TERMINUS_PROVIDER_API_KEY=new\nTERMINUS_X=1\n", encoding="utf-8")
    os.chmod(f, 0o600)
    env = {"TERMINUS_PROVIDER_API_KEY": "old"}
    loaded = load_terminus_env(f, env=env)
    assert loaded["TERMINUS_X"] == "1"
    assert env["TERMINUS_PROVIDER_API_KEY"] == "old"  # explicit env wins
    assert env["TERMINUS_X"] == "1"


def test_load_rejects_open_permissions(tmp_path):
    f = tmp_path / "secrets.env"
    f.write_text("TERMINUS_X=1\n", encoding="utf-8")
    os.chmod(f, 0o644)
    with pytest.raises(SecretFileError):
        load_terminus_env(f, env={})


def test_load_missing_file_returns_empty(tmp_path):
    assert load_terminus_env(tmp_path / "missing.env", env={}) == {}


def test_default_secret_file_honors_env(monkeypatch, tmp_path):
    monkeypatch.setenv("TERMINUS_SECRETS_FILE", str(tmp_path / "s.env"))
    assert str(default_secret_file()) == str(tmp_path / "s.env")
