# TGDrive agent guide

TGDrive is a self-hosted file drive that stores files in Telegram and keeps its
catalog in MongoDB.

Use `uv` for Python and `npm` for the website. On Windows, work from the
Linux filesystem in WSL Ubuntu. Keep lockfiles. Keep secrets, `.env`, `data/`,
and `cache/` out of commits.

## Owner approval rules

- Get approval for each push. Finish locally, name the remote and branch or
  tag, then wait for approval before pushing.
- Answer questions without editing code. Explain the tradeoff when another
  approach better serves the owner's goal.

## Project skills

- For frontend work, use [UI Skill Pro](.agents/skills/ui-skill-pro/SKILL.md).
- For post-implementation code review, use
  [Code Review Pro](.agents/skills/code-review-pro/SKILL.md).
- For a module or subsystem architecture review, use
  [Architecture Review Pro](.agents/skills/architecture-review-pro/SKILL.md).
- When setting up, migrating, or changing JavaScript or TypeScript lint rules,
  load [migrate-oxlint-config](.agents/skills/migrate-oxlint-config/SKILL.md)
  and apply the steps relevant to the requested change.

## Where to look

- Setup, build, and typecheck. [Development guide](docs/development.md)
- Commits, pull requests, and docs changes. [Contribution guide](CONTRIBUTING.md)
- Choosing tests, hosted checks, and merged batches. [Testing guide](docs/agent/testing.md)
- UI, transfers, recovery, issues, and releases. [Agent workflows](docs/agent/README.md)
