# Testing TGDrive changes as an agent

[Agent workflows](README.md) · [Test guide](../../tests/AGENTS.md) · [Contributor verification](../verify.md)

To drive a user journey and capture browser proof, use
[verify-tgdrive](../../.agents/skills/verify-tgdrive/SKILL.md) and the
[verification feature map](verification/README.md).

## Pick the checks

Find the owning code and tests in the
[repository map](../development.md#repository-map-and-test-map) and the commands for a
risky area in [validation commands](../development.md#validation-commands).

- **While you work:** `bash scripts/check.sh fast` and single test files.
- **Once, on the final revision:** `bash scripts/check.sh full`. With Docker it includes
  the MongoDB tests. Add the [Chromium tests](../../tests/AGENTS.md#browser-tests) of the
  areas you changed.
- **Transfers, playback or recovery:** test success, retry, cancellation and restart.
- **Docs:** [docs and media checks](../verify.md#check-docs-and-media).
- **Releases:** [release verification](../release.md).

Run live TGDrive checks only on an owner-approved hosted or isolated deployment.

## Read a CI failure

~~~bash
gh run list --workflow ci.yml --branch dev -L 5
gh run view <run> --json jobs --jq '.jobs[] | [.databaseId, .conclusion, .name] | @tsv'
gh api repos/TechShreyash/TGDrive/actions/jobs/<job>/logs | grep -A20 'short test summary'
~~~

`gh run view --log-failed` prints nothing with `gh` 2.46.

Every Chromium job uploads its traces. Pull requests and pushes to `dev` use part
`0`; manual runs and tags use `1` to `6`, the number in the job's name. One part can have
400 MB, and GitHub keeps it for 14 days.

~~~bash
gh run download <run> -n chromium-e2e-evidence-0 -D cache/browser-e2e/ci
uv run --frozen --group e2e playwright show-trace cache/browser-e2e/ci/<test>.zip
~~~

Tests that ran because of the changed files are in `cache/browser-e2e/ci/focused/`.

## What to test automatically vs. with humans

- **Write automated tests for deterministic logic:** state machines,
  cache eviction, validation, request queues, UI interactions, and real local
  decoder smoke checks (e.g., `ffmpeg` / `pdftoppm`).
- **Write no fake-Telegram transport tests or Chromium runs** that try to
  simulate real Telegram rate limits, large real-world media, or mobile/browser
  feel—mocks give false confidence there.
- **Hand off real-world validation to humans:** after a spec is implemented,
  produce a short, plain-English tester message (what changed, concrete checks
  with real files, and what to report) for the owner and support group.

<a name="hosted-product-checks"></a>

## Maintainer: hosted product checks

1. **Confirm target and provenance.** Use the current task or approved private
   handoff for the test URL, credentials, and disposable database/channel scope;
   ask for the missing reference when expired or unclear. Verify the deployed
   commit matches the candidate (`docker ps --format '{{.Names}} {{.Image}}'`,
   checking the image revision label or digest against the build record for
   mutable tags) and confirm `/health/ready` before exercising the product. When
   provenance or disposable scope cannot be confirmed, report the hosted check
   as pending and continue with isolated checks.
2. **Exercise disposable resources cleanly.** Use disposable Telegram channels
   and a unique test folder for writes. For transfers, wait for completion,
   verify full download bytes against the source, and verify exact bytes and
   `Content-Range` for ranged reads. Include Trash and restore when catalog
   lifecycle changes, then remove only the test entries you created.
3. **Run destructive recovery checks in isolation.** Rehearse restarts,
   interruptions, and Channel Backup recovery on an isolated instance with
   disposable MongoDB and Telegram data, using
   [live Telegram testing](../development.md#live-telegram-testing) and
   [release verification](../release.md) when broader coverage applies.

If a hosted check fails, trace the timestamp and request ID in owner Logs or
server logs ([where to read logs](../operations.md#read-useful-logs)).

## Maintainer: verify a merged batch

1. Assign one integrating agent to land completed worktrees into the `dev`
   candidate under the [push rules](../../AGENTS.md#owner-approval-rules).
   Serialize heavy Chromium runs, full backend suites, and container builds on
   shared test hosts.
2. Run affected acceptance checks on the merged revision, including workflows
   spanning multiple tickets in the batch. When Python files changed, run
   `uv run --frozen --all-groups pyright` on the merged checkout before pushing:
   `check.sh fast` does not check committed files.
3. Record the tested commit, verified deployment revision (for hosted checks),
   environment, exact commands or test IDs, and status (`passed`, `failed`,
   `collected only`, `skipped`, or `pending` with reason). Keep screenshots,
   traces, and logs local when they expose instance details; link sanitized
   evidence in the issue or pull request ([issue tracker guide](issue-tracker.md)).
