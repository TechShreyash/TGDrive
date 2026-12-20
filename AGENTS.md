# TGDrive agent guide

TGDrive is a self-hosted file drive storing file bytes in Telegram and its
catalog in MongoDB. Use `uv` for Python (`.python-version`) and
`npm --prefix website` for the frontend (`.nvmrc`). On Windows, work inside WSL
Ubuntu's Linux filesystem. Keep secrets, `.env`, `data/`, and `cache/` untracked.

## Fast checks

Keep diffs minimal and scoped. Run fast inner-loop checks while iterating, and
run heavy suites (`with-test-mongo.sh`, `npm run build`, `TGDRIVE_E2E=1`
Chromium) once on the final candidate or merged batch:

- Inner loop (lint + changed-file Pyright + frontend check): `bash scripts/check.sh fast`
- Single Python test: `uv run --frozen python -m pytest -q --tb=short <path>`
- Single frontend test: `npx --prefix website vitest run <path>`
- Full offline check (CI parity): `bash scripts/check.sh full`

## Plan Mode

- Make plans extremely concise; sacrifice grammar for concision.
- End every plan with a list of unresolved questions to answer, if any.

<a name="owner-approval-rules"></a>

## Contributor and maintainer rules

- **Pull requests**: target `dev` (`main` receives reviewed, versioned releases).
- **Questions**: answer in prose and hold code edits; explain tradeoffs when a
  different approach better fits the goal.
- **Maintainer push approval**: push verified commits on `dev` to `origin/dev`;
  name the remote and branch or tag and wait for explicit owner approval before
  pushing `main` or tags.

## Where to look

- **Frontend work**: [website/AGENTS.md](website/AGENTS.md) and [ui-skill-pro](.agents/skills/ui-skill-pro/SKILL.md).
- **Tests and fixtures**: [tests/AGENTS.md](tests/AGENTS.md) and [agent testing guide](docs/agent/testing.md).
- **Browser user-journey proof**: [verify-tgdrive](.agents/skills/verify-tgdrive/SKILL.md).
- **Transfers, playback, or recovery contracts**: [architecture](docs/architecture.md#the-short-version) ([code map](docs/architecture.md#components)).
- **Setup, commands, and conventions**: [validation commands](docs/development.md#validation-commands) and [code conventions](docs/development.md#code-conventions).
- **Commits, PRs, and docs rules**: [CONTRIBUTING.md](CONTRIBUTING.md).
- **Issue tracker and labels**: [issue-tracker.md](docs/agent/issue-tracker.md) and [triage-labels.md](docs/agent/triage-labels.md).
- **Domain glossary and ADRs**: [GLOSSARY.md](GLOSSARY.md), [docs/adr/](docs/adr/), and [domain.md](docs/agent/domain.md).
- **Reviews and releases (user-invoked)**: `/code-review-pro`, `/architecture-review-pro`, `/tgdrive-release` ([release procedure](docs/release.md)).
- **Agent setup and skills**: [agent workflows](docs/agent/README.md).
