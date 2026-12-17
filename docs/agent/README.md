# TGDrive agent workflows

[Repository instructions](../../AGENTS.md)

## Agent guides

- [Frontend conventions](frontend.md) · TGDrive stack, Mantine/`ui-sdk`, and browser check targets.
- [Agent testing guide](testing.md) · check selection, hosted provenance, and merged batches.
- [Verification feature map](verification/README.md) · reproducible user journeys for [verify-tgdrive](../../.agents/skills/verify-tgdrive/SKILL.md).
- [Issue tracker guide](issue-tracker.md) and [triage labels](triage-labels.md) · GitHub CLI conventions for `TechShreyash/TGDrive`.
- [Domain guide](domain.md) · `GLOSSARY.md` and `docs/adr/` rules.
- [Docs standard](../../CONTRIBUTING.md#documentation) and [docs checks](../verify.md#check-docs-and-media) · guide updates and media captures.

## Skills

Project skills live in [`.agents/skills/`](../../.agents/skills/). Codex,
Antigravity, and OpenCode discover them there. List the catalog with
`npx skills list`. [`skills-lock.json`](../../skills-lock.json) records packages
installed with the Skills CLI, and [`.agents/licenses/`](../../.agents/licenses/)
holds upstream licenses for bundled third-party skills.

Impeccable's shared skill lives under `.agents/skills/impeccable/`. Design checks
use the [Antigravity workspace hook](../../.agents/hooks.json) and the
[Codex project hook](../../.codex/hooks.json).

- Run [verify-tgdrive](../../.agents/skills/verify-tgdrive/SKILL.md) for
  browser-level acceptance proof. Use
  [create-verification-skill](../../.agents/skills/create-verification-skill/SKILL.md)
  only when authoring a new verification skill.
- Update third-party skills one at a time and inspect the diff to preserve
  TGDrive-local overlays. Keep Emil's UI prototyping skill under `emil-prototype`
  so TGDrive's `prototype` skill remains distinct.
