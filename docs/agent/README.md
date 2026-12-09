# TGDrive agent workflows

[Repository instructions](../../AGENTS.md)

## Find the guidance for your task

- **UI work** · Read the product brief and follow the [frontend workflow](frontend.md).
- **Testing** · Choose the relevant [isolated, hosted, or merged-batch checks](testing.md).
- **Transfers or recovery** · Read the relevant [architecture contracts](../architecture.md) before changing behavior.
- **GitHub issues, specs, and tickets** · Follow the [issue tracker guide](issue-tracker.md).
- **Glossary or architecture decisions** · Follow the [domain guide](domain.md).
- **Docs and media** · Use the [docs standard](../../CONTRIBUTING.md#documentation) and [docs checks](../verify.md#check-docs-and-media).

## Releases

Use [tgdrive-release](../../.agents/skills/tgdrive-release/SKILL.md) for
version bumps and releases. Major version bumps require the owner's direction.
[Release procedure](../release.md)

## Skills

Project skills live in [`.agents/skills/`](../../.agents/skills/). Codex,
Antigravity, and OpenCode discover them there. List the catalog with
`npx skills list`. [`skills-lock.json`](../../skills-lock.json) records the packages
installed with the Skills CLI. [Upstream licenses](../../.agents/licenses/)
cover the bundled third-party skills.

Impeccable's shared skill lives under `.agents/skills/impeccable/`. The design
checks use the [Antigravity workspace hook](../../.agents/hooks.json) and the
[Codex project hook](../../.codex/hooks.json).

- Use [$code-review-pro](../../.agents/skills/code-review-pro/SKILL.md) after
  implementation. Pass a comparison ref or a pull request to set the scope.
- Use [$architecture-review-pro](../../.agents/skills/architecture-review-pro/SKILL.md)
  to review a module or subsystem and rank structural improvements.
- Use [$ui-skill-pro](../../.agents/skills/ui-skill-pro/SKILL.md) to select
  Impeccable, Jakub Krehel, and Emil Kowalski guidance for the task.
- Use [create-verification-skill](../../.agents/skills/create-verification-skill/SKILL.md)
  to build a verification workflow. Put the generated TGDrive skill under
  `.agents/skills/` and reuse the project's [test harnesses](testing.md).

Update third-party skills one at a time and inspect the diff for local changes.
Keep Emil's UI prototyping skill under `emil-prototype` so TGDrive's existing
`prototype` skill stays available.
