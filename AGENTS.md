# TGDrive agent guide

TGDrive is a self-hosted file drive storing file bytes in Telegram and its
catalog in MongoDB. Use `uv` for Python (`.python-version`) and
`npm --prefix website` for the frontend (`.nvmrc`). On Windows, work inside WSL
Ubuntu's Linux filesystem. Keep secrets, `.env`, `data/`, and `cache/` untracked.

## Fast checks

Keep diffs minimal and scoped. Run fast inner-loop checks while iterating, and
run heavy suites (`check.sh full`, `with-test-mongo.sh`, `npm run build`,
`TGDRIVE_E2E=1` Chromium) once on the final candidate or merged batch:

- Inner loop (lint, types, formatting): `bash scripts/check.sh fast`. Without file
  names, Pyright checks only uncommitted Python files.
- Single Python test: `uv run --frozen python -m pytest -q --tb=short <path>`
- Single frontend test: `npm test --prefix website -- src/<path>`
- Everything offline: `bash scripts/check.sh full`. It skips the MongoDB tests without
  Docker. CI adds Chromium, dependency audits and the media tests in the image.

## Traps

- **Stored data must survive an update**, and the previous version must still open the
  drive. Before you change a record, setting, job or backup, read
  [Change stored data](docs/agent/README.md#change-stored-data).
- **One process per drive.** Never add workers or a second instance: jobs, caches and
  the database lease belong to one process ([why](docs/architecture.md#the-short-version)).
- **Telegram messages of a saved file are never deleted**, not even after a permanent
  delete ([ADR 0007](docs/adr/0007-permanent-delete-does-not-wait-for-a-backup.md)).
  A copy lists the same messages ([ADR 0008](docs/adr/0008-copies-share-telegram-messages.md)).
- **`require_admin` also admits demo visitors.** The server must refuse them on
  owner-only routes ([Add an API route](docs/agent/README.md#add-an-api-route)).
- **No database, disk or heavy CPU work on the event loop.** Use
  `asyncio.to_thread` or `tgdrive/core/workers.py`.
- **A push to `dev` with only Markdown or `docs/` runs no CI.** Run the
  [docs checks](docs/verify.md#check-docs-and-media) yourself.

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

- **Add a setting, route or stored field, speed up a query, update a library**:
  [change recipes](docs/agent/README.md#change-recipes).
- **Find the code**: [backend](docs/architecture.md#components) and
  [repository map](docs/development.md#repository-map-and-test-map).
- **Frontend and page texts**: [website/AGENTS.md](website/AGENTS.md), then
  [ui-skill-pro](.agents/skills/ui-skill-pro/SKILL.md) for layout or new controls.
- **Tests and fixtures**: [tests/AGENTS.md](tests/AGENTS.md).
- **A GitHub check failed**: [read a CI failure](docs/agent/testing.md#read-a-ci-failure).
- **Prove a user journey in a browser**: [verify-tgdrive](.agents/skills/verify-tgdrive/SKILL.md).
- **Uploads, imports and restarts**: [transfer pipeline](docs/architecture.md#transfer-pipeline).
  Playback: [media](docs/architecture.md#media-and-performance). Backups:
  [recovery](docs/architecture.md#database-safety-copies-and-security).
- **Demo mode**: [demo access boundaries](docs/architecture.md#demo-access-boundaries).
- **Code style**: [code conventions](docs/development.md#code-conventions).
- **Commits, PRs and docs**: [CONTRIBUTING.md](CONTRIBUTING.md).
- **Issues and labels**: [issue tracker](docs/agent/issue-tracker.md).
- **Terms and past decisions**: [GLOSSARY.md](GLOSSARY.md) and [docs/adr/](docs/adr/).
- **Reviews and releases, only when the user asks**:
  [code-review-pro](.agents/skills/code-review-pro/SKILL.md),
  [architecture-review-pro](.agents/skills/architecture-review-pro/SKILL.md),
  [tgdrive-release](.agents/skills/tgdrive-release/SKILL.md).
