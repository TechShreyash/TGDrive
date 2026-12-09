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

Project skills live in [`.agents/skills/`](../../.agents/skills/). List them with
`npx skills list --agent codex`. [`skills-lock.json`](../../skills-lock.json)
records their upstream sources.

Update third-party skills one at a time and review the diff for TGDrive-specific
instructions and links. TGDrive maintains `tgdrive-release` in this repository.
