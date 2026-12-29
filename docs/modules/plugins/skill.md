# `terminus/plugins/skill.py` — original module docstring

```
SkillPlugin (kind="skill"): progressive disclosure L1 index -> L2 body.

L1: scan plugins/skills/*/SKILL.md frontmatter -> plugins/skills/skill_index.json
    (only name / description / path; never the body).
L2: read_body(name, ctx) reads SKILL.md body and records exactly one
    kind="skill.load" trace event on first load of that skill in this plugin
    instance (attrs: name, chars). Repeat calls return the cached body without
    recording another event.
```
