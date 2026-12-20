# TGDrive agent workflows

[Repository instructions](../../AGENTS.md) · [Frontend guide](../../website/AGENTS.md) · [Test guide](../../tests/AGENTS.md)

## Guides

- [Agent testing guide](testing.md) · check selection, hosted checks, and merged batches.
- [Verification feature map](verification/README.md) · reproducible user journeys for [verify-tgdrive](../../.agents/skills/verify-tgdrive/SKILL.md).
- [Issue tracker guide](issue-tracker.md) and [triage labels](triage-labels.md) · GitHub CLI conventions for `TechShreyash/TGDrive`.
- [Domain guide](domain.md) · `GLOSSARY.md` and `docs/adr/` rules.
- [Docs standard](../../CONTRIBUTING.md#documentation) and [docs checks](../verify.md#check-docs-and-media) · guide updates and media captures.

## Skills

Project skills live in [`.agents/skills/`](../../.agents/skills/) and are kept
tool-agnostic. [`skills-lock.json`](../../skills-lock.json) tracks installed
third-party skills.

- Keep the ambient **model-invoked** budget small (enforced in
  [`tests/core/test_agent_setup_guards.py`](../../tests/core/test_agent_setup_guards.py)).
  Mark workflow/review/release skills `disable-model-invocation: true` so they
  add zero per-turn token overhead until explicitly invoked.
- Keep personal workflow skills in your user-global skills folder rather than
  committing them to TGDrive.
- When updating third-party skills, inspect the diff to preserve TGDrive-local
  notes and verify links with `uv run --frozen python -m pytest -q tests/core/test_agent_setup_guards.py`.
