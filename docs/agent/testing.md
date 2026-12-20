# Testing TGDrive changes as an agent

[Agent workflows](README.md) · [Contributor verification](../verify.md)

To drive a user journey and capture browser proof, use
[verify-tgdrive](../../.agents/skills/verify-tgdrive/SKILL.md) and the
[verification feature map](verification/README.md).

## Pick the checks

Start from the issue's acceptance criteria. Locate the owning code and tests in
the [repository map](../development.md#repository-map-and-test-map), then run
the matching commands from
[validation commands](../development.md#validation-commands). For multi-ticket
specs, verify each ticket with targeted unit tests and static checks (`ruff`,
`pyright`, `typecheck`, Vitest), and run heavy suites (`with-test-mongo.sh`,
`npm run build`, and `TGDRIVE_E2E=1` Chromium) once on the merged batch.

| What you need to prove | Where to look |
| --- | --- |
| Python logic or HTTP behavior | Run the test module in the owning backend domain. HTTP tests live in [`tests/web/`](../../tests/web/) and use shared [app fixtures](../../tests/support/app_fixtures.py). |
| MongoDB writes, queries, or recovery | Run [MongoDB integration tests](../../tests/storage/test_mongodb.py) with the [isolated replica-set harness](../development.md#opt-in-mongodb-replica-set-tests). |
| UI state or interaction | Start with Vitest beside the feature, then run the matching [Chromium scenario](../../tests/browser/). Reuse [browser fixtures](../../tests/support/browser_fixtures.py) and the [synthetic backend](../../tests/support/browser_transfer_app.py). |
| Transfer, playback, or recovery | Read [architecture contracts](../architecture.md), then cover the affected success and failure paths. Use [hosted checks](#hosted-product-checks) for real Telegram or deployed config criteria. |
| Docs or release artifacts | Follow [docs and media checks](../verify.md#check-docs-and-media) or [release verification](../release.md). |

Use an explicit state or response hold for timing-sensitive tests: verify the
intermediate state, release the hold, then verify the final outcome. Run static
checks and isolated tests directly from the checkout; run live TGDrive checks
only on an owner-approved hosted or isolated deployment.

## Hosted product checks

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

## Verify a merged batch

1. Assign one integrating agent to land completed worktrees into the `dev`
   candidate and coordinate push approval. Serialize heavy Chromium runs, full
   backend suites, and container builds on the shared Azure test VM.
2. Run affected acceptance checks on the merged revision, including workflows
   spanning multiple tickets in the batch (for example, upload recovery sharing
   a folder with concurrent folder deletion). When Python source or Python tests
   (including fixtures) changed, run the pinned [CI](../../.github/workflows/ci.yml)
   Pyright command from the merged checkout before requesting push approval:

   ~~~bash
   uv run --frozen --all-groups --python 3.14.8 pyright
   ~~~

3. Record the tested commit, verified deployment revision (for hosted checks),
   environment, exact commands or test IDs, and status (`passed`, `failed`,
   `collected only`, `skipped`, or `pending` with reason). Keep screenshots,
   traces, and logs local when they expose instance details; link sanitized
   evidence in the issue or pull request ([issue tracker guide](issue-tracker.md)).
