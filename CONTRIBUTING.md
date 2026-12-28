# Contributing to TGDrive

Thanks for helping. This page covers how to propose changes; the
[development guide](docs/development.md) covers setup, commands and tests.

## Before you start

- Bugs and feature ideas: open an [issue](https://github.com/TechShreyash/TGDrive/issues/new/choose).
- Security problems: do not open a public issue; follow [SECURITY.md](SECURITY.md).
- Start your branch from `dev` in your fork, and open the pull request against `dev`.
  `main` receives reviewed, versioned releases ([release procedure](docs/release.md)).

## Pull requests

- Keep each PR to one change. Follow the [code conventions](docs/development.md#code-conventions).
- Add or update tests for behavior changes. Follow [Verify a change](docs/verify.md)
  and report the checks you ran in the PR. Agents follow the [owner rules for each push](AGENTS.md#owner-approval-rules).
- Update documentation in the same PR when behavior, settings, defaults or limits change.
  If you change a text in the app, search `docs/` and `tests/` for the old one.
- Use a specific, imperative commit title, such as `Adapt device upload concurrency
  to measured throughput`. The description explains the problem, the change,
  checks actually run and any migration steps. TGDrive has no `CHANGELOG.md`;
  commit history is the change record.

## Documentation

- Write for readers new to TGDrive. Start with what surprises people and what to do
  about it. Use the exact labels of the app and show the expected result.
- Use short everyday sentences. Cut every sentence that a reader could skip.
- Start a page with more than three sections, or more than 80 lines, with an
  **On this page** list. A docs check compares it with the headings.
- Give each fact one authoritative home. Use Learn for concepts, guides for
  procedures, and Reference for settings, limits, and API behavior. Link new guides
  from the [docs index](docs/README.md).
- Check every command and claim against the code, the Compose files or the app. Name the
  version when it holds only for some versions.
- When you move content, keep its public address and anchor working with a forwarding
  page or `<a id="old-anchor"></a>`.
- The **Results** part of the [benchmarks](docs/benchmarks/README.md#results) is
  generated. Do not edit it by hand.
- Replace a screenshot that no longer matches: [media capture guide](docs/assets/README.md).
- Run the [docs checks](docs/verify.md#check-docs-and-media) and record the results
  in the pull request.
