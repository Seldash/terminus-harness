---
name: skill-authoring-guide
description: Guide authors through SKILL.md frontmatter, validation rules, and progressive disclosure references. Use when adding or patching a skill in the sandbox.
---

# Skill Authoring Guide

How to add a valid skill under `plugins/skills/<name>/SKILL.md`.

## When to use

- Creating a new skill directory in the sandbox.
- Patching an existing `SKILL.md` without breaking validation.
- Adding optional L3 files such as references.

## Required frontmatter

- `name`: lowercase letters, digits, and hyphens only; at most 64 characters;
  no leading or trailing hyphen; no reserved words (`anthropic`, `claude`);
  no XML characters (`<`, `>`, `&`).
- `description`: non-empty, at most 1024 characters, no XML characters.
  Write what the skill does and when to use it.

## Validation

Run the validator before writing:

- `python -m terminus.skill_validate plugins/skills/<name>`
- Exit 0 prints `OK`; exit 1 prints `REJECT` with reasons.
- Files must stay under 100000 characters.
- Frontmatter must parse and must not repeat top-level keys.

## Progressive disclosure

Keep frontmatter small because it is the L1 index. Put detailed examples
in `references/*.md` and load them only when the body asks for them.
See `references/x.md` in this skill for a minimal L3 example.

## Output

Report the validator output and the resulting line count.
Never put the skill body into `skill_index.json`.
