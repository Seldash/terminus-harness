"""Per-model profile table loader (``terminus/model_windows.json``).

One place shared by the continuity layer and the provider adapter. Every field
is optional; a feature only requires the fields it uses:

  context:  window_tokens, soft_ratio, hard_ratio, output_reserve
  provider: base_url, key_env, price_in_per_m, price_out_per_m, timeout_s
  meta:     source, verified_at

Call-site precedence: explicit env / policy.context.* > table[model] > provider defaults.
Set ``TERMINUS_MODEL_TABLE`` to point at a different JSON file (tests/deployments).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

MODEL_PROFILES_PATH = Path(__file__).with_name("model_windows.json")


def model_profiles_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    env = os.environ.get("TERMINUS_MODEL_TABLE")
    if env and env.strip():
        return Path(env.strip())
    return MODEL_PROFILES_PATH


def _load(path: str | Path | None = None) -> dict:
    p = model_profiles_path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_model_table(path: str | Path | None = None) -> dict:
    models = _load(path).get("models")
    return models if isinstance(models, dict) else {}


def load_provider_table(path: str | Path | None = None) -> dict:
    """Top-level ``providers`` registry (name -> base_url/model/key_env/...)."""
    providers = _load(path).get("providers")
    return providers if isinstance(providers, dict) else {}


def load_model_profile(model: str | None, *, path: str | Path | None = None) -> dict:
    if not model:
        return {}
    entry = load_model_table(path).get(str(model))
    return dict(entry) if isinstance(entry, dict) else {}
