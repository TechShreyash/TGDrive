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

## Where to look

- Setup, build, and typecheck. [Development guide](docs/development.md)
- Commits, pull requests, and docs changes. [Contribution guide](CONTRIBUTING.md)
- Choosing tests, hosted checks, and merged batches. [Testing guide](docs/agent/testing.md)
- UI, transfers, recovery, issues, and releases. [Agent workflows](docs/agent/README.md)
