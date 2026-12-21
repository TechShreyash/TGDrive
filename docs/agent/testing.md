# Testing TGDrive changes as an agent

[Agent workflows](README.md) · [Test guide](../../tests/AGENTS.md) · [Contributor verification](../verify.md)

To drive a user journey and capture browser proof, use
[verify-tgdrive](../../.agents/skills/verify-tgdrive/SKILL.md) and the
[verification feature map](verification/README.md).

## Pick the checks

Start from the issue's acceptance criteria. Locate the owning code and tests in
the [repository map](../development.md#repository-map-and-test-map) and pick the
matching commands from the canonical check matrix in
[validation commands](../development.md#validation-commands).

- **Inner loop:** run `bash scripts/check.sh fast` (Ruff, changed-file Pyright,
  `oxlint`, `tsc`, Prettier) plus targeted `pytest` / `vitest` files.
- **Final candidate or merged batch:** run `bash scripts/check.sh full`, plus
  heavy suites (`with-test-mongo.sh` and `TGDRIVE_E2E=1` Chromium) once on the
  final revision.
- **Transfer, playback, or recovery changes:** read
  [architecture contracts](../architecture.md#the-short-version) and cover both
  success and failure paths.
- **Docs or release artifacts:** follow
  [docs and media checks](../verify.md#check-docs-and-media) or
  [release verification](../release.md).

Run static checks and isolated tests directly from the checkout; run live
TGDrive checks only on an owner-approved hosted or isolated deployment.

## What to test automatically vs. with humans

- **Write automated tests only for deterministic logic:** state machines,
  cache eviction, validation, request queues, UI interactions, and real local
  decoder smoke checks (e.g., `ffmpeg` / `pdftoppm`). Keep existing CI green.
- **Skip new fake-Telegram transport tests and synthetic E2E runs** that try to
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
   candidate and coordinate push approval. Serialize heavy Chromium runs, full
   backend suites, and container builds on shared test hosts.
2. Run affected acceptance checks on the merged revision, including workflows
   spanning multiple tickets in the batch. When Python source or Python tests
   (including fixtures) changed, run the pinned [CI](../../.github/workflows/ci.yml)
   Pyright command from the merged checkout before pushing:

   ~~~bash
   uv run --frozen --all-groups --python 3.14.8 pyright
   ~~~

3. Record the tested commit, verified deployment revision (for hosted checks),
   environment, exact commands or test IDs, and status (`passed`, `failed`,
   `collected only`, `skipped`, or `pending` with reason). Keep screenshots,
   traces, and logs local when they expose instance details; link sanitized
   evidence in the issue or pull request ([issue tracker guide](issue-tracker.md)).
