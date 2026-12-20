# TGDrive agent guide

TGDrive is a self-hosted file drive that stores files in Telegram and keeps its
catalog in MongoDB.

Use `uv` for Python and `npm` for `website/`. On Windows, work from WSL Ubuntu's
Linux filesystem. Commit tracked source and lockfiles only; keep secrets,
`.env`, `data/`, and `cache/` untracked. Keep diffs minimal and scoped; verify
each ticket with targeted tests and run heavy MongoDB/Chromium suites once on
the merged batch.

## Owner approval rules

- **Push**: push verified commits on `dev` to `origin/dev`; name the remote and
  branch or tag and wait for owner approval before pushing `main` or tags.
- **Questions**: answer in prose and hold code edits; explain the tradeoff when
  another approach better serves the owner's goal.

## Where to look

- **Frontend work**: [ui-skill-pro](.agents/skills/ui-skill-pro/SKILL.md).
- **Post-implementation code review**: [code-review-pro](.agents/skills/code-review-pro/SKILL.md).
- **Module or subsystem architecture review**: [architecture-review-pro](.agents/skills/architecture-review-pro/SKILL.md).
- **Testing, hosted checks, and merged batches**: [agent testing guide](docs/agent/testing.md).
- **Browser verification and user-journey proof**: [verify-tgdrive](.agents/skills/verify-tgdrive/SKILL.md).
- **Transfers, playback, or recovery changes**: [architecture contracts](docs/architecture.md).
- **Setup, build, typecheck, and conventions**: [development guide](docs/development.md).
- **Commits, pull requests, and docs changes**: [contribution guide](CONTRIBUTING.md).
- **Releases and version bumps**: [tgdrive-release](.agents/skills/tgdrive-release/SKILL.md) and [release procedure](docs/release.md).
- **JS/TS lint rules**: [migrate-oxlint-config](.agents/skills/migrate-oxlint-config/SKILL.md).
- **Agent setup and skill catalog**: [agent workflows](docs/agent/README.md).

## Agent skills

- **Issue tracker**: GitHub Issues for `TechShreyash/TGDrive` via `gh`. See [issue-tracker.md](docs/agent/issue-tracker.md).
- **Triage labels**: five canonical roles mapped for `TechShreyash/TGDrive`. See [triage-labels.md](docs/agent/triage-labels.md).
- **Domain docs**: single-context (`GLOSSARY.md` and `docs/adr/`). See [domain.md](docs/agent/domain.md).
