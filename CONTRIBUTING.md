# Contributing to TGDrive

Thanks for helping. This page covers how to propose changes; the
[development guide](docs/development.md) covers setup, commands and tests.

## Before you start

- Bugs and feature ideas: open an [issue](https://github.com/TechShreyash/TGDrive/issues/new/choose).
- Security problems: do not open a public issue; follow [SECURITY.md](SECURITY.md).
- Work on the `dev` branch and open pull requests against `dev`. `main` receives
  reviewed, versioned releases ([release procedure](docs/release.md)).

## Pull requests

- Keep each PR to one change. Follow the [code conventions](docs/development.md#code-conventions).
- Add or update tests for behavior changes. Follow [Verify a change](docs/verify.md)
  and report the checks you ran in the PR. Agents follow the [owner rules for each push](AGENTS.md#owner-approval-rules).
- Update documentation in the same PR when behavior, settings, defaults or limits change.
- Use a specific, imperative commit title, such as `Adapt device upload concurrency
  to measured throughput`. The description explains the problem, the change,
  checks actually run and any migration steps. TGDrive has no `CHANGELOG.md`;
  commit history is the change record.

## Documentation

- Write for readers new to TGDrive. Start with the task, use the interface's
  exact labels, and show the expected result. Keep essential steps and warnings visible.
- Give each fact one authoritative home. Use Learn for concepts, guides for
  procedures, and Reference for settings, limits, and API behavior. Link new guides
  from the [docs index](docs/README.md).
- Name the version each command or claim applies to. Check it against the code,
  Compose files, or interface at that revision. Preserve public URLs and anchors
  with forwarding pages or heading aliases when moving content.
- Update the affected guides, reference entries, examples, and screenshots in
  the same change as the behavior. Follow the [media capture guide](docs/assets/README.md).
- Run the [docs checks](docs/verify.md#check-docs-and-media) and record the results
  in the pull request.
