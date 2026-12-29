# `terminus/model_profiles.py` — original module docstring

```
Per-model profile table loader (``terminus/model_windows.json``).

One place shared by the continuity layer and the provider adapter. Every field
is optional; a feature only requires the fields it uses:

  context:  window_tokens, soft_ratio, hard_ratio, output_reserve
  provider: base_url, key_env, price_in_per_m, price_out_per_m, timeout_s
  meta:     source, verified_at

Call-site precedence: explicit env / policy.context.* > table[model] > provider defaults.
Set ``TERMINUS_MODEL_TABLE`` to point at a different JSON file (tests/deployments).
```
