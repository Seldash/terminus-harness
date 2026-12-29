# `terminus/library.py` — original module docstring

```
Role-scoped shared skill library helpers (core-external, read-only).

Scope string forms in SKILL.md frontmatter (flat key/value):
  absent / ""        -> private:<owner_role>   (owner_role defaults to "default" for library/)
  all                -> visible to every role
  roles:a,b          -> visible to the listed roles only
  private:<role>     -> visible to that role only; must equal owner_role
  group:*            -> unsupported in this MVP (fail-closed)

Roots scanned for a role, in order:
  plugins/skills      legacy/local root, private to the running role
  roles/<role>/skills role overlay, must stay private
  library/skills      shared root, filtered by scope visibility

Policy: a visible skill name coming from >1 source with different tree sha256
is a SCOPE_CONFLICT (not loaded); identical sha is de-duplicated by caller.
```
