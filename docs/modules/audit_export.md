# `terminus/audit_export.py` — original module docstring

```
Audit export for Terminus: build / verify / prune (stdlib only).

Productised from the B0 prototype (``research/audit_export_proto.py``): an audit
pack is a directory with

  ``manifest.json``
      schema ``terminus-audit-pack/1``; source path/sha256/bytes; ``files[]``
      (path/role/sha256/bytes); ``chain[]`` (seq/action/payload_sha256/prev_hash/
      hash, ``GENESIS`` root); ``seal`` {payload_sha256, chain_head,
      (+ ``hmac_sha256`` when a key was supplied)}; ``retention``
      (R0 raw 90d / R1 ledger 400d / R2 acceptance pack permanent); ``summary``
      extracted from the source report.
  ``files/``
      byte copies of the report plus any existing ``pack_path`` /
      ``acceptance_pack`` JSON refs found in the report.

Seal:
  ``payload_sha256 = sha256(canonical(manifest_without_seal))`` where the chain
  in that body is the chain *before* the trailing ``manifest_sealed`` event.
  With a key, ``hmac_sha256 = HMAC-SHA256(key, canonical({"payload_sha256":
  ..., "chain_head": ...}))``.

Verify rules:
  * every listed file must exist, match sha256 and byte size;
  * chain seq/prev/hash must recompute; seal.chain_head must equal chain head;
    seal.payload_sha256 must equal the recomputed body hash;
  * seal has ``hmac_sha256`` and a key is given -> must match (HMAC compare,
    wrong key fails);
  * seal has ``hmac_sha256`` and no key is given -> structural/integrity checks
    still apply and verification succeeds (authenticity is simply not checked);
  * seal has no ``hmac_sha256`` -> unsigned; a key given is ignored (no problem
    recorded), per Gate B PR-B3 spec.

Prune:
  * ``root/raw/**`` older than 90 days and ``root/ledger/**`` older than 400
    days (file mtime) are candidates; ``root/packs/**`` and everything else is
    never touched; symlinks are never followed or deleted;
  * dry-run by default; ``apply=True`` (CLI ``--apply``) is required to unlink.

The HMAC key is read from env ``TERMINUS_AUDIT_HMAC_KEY`` only by the CLI; it is
never printed or logged. ``build``/``verify`` take it as an explicit argument.

CLI:
  python -m terminus.audit_export build  --report X --out DIR
  python -m terminus.audit_export verify --pack DIR
  python -m terminus.audit_export prune  --root DIR [--now ISO] [--apply]
```
