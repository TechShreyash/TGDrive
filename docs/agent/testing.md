# Testing TGDrive changes as an agent

[Agent workflows](README.md) · [Contributor verification](../verify.md)

To drive a user journey and capture proof, use [verify-tgdrive](../../.agents/skills/verify-tgdrive/SKILL.md) and the [feature map](verification/README.md).

## Pick the checks

Start from the issue's acceptance checks. Find the owning code and tests in
the repository map, then pick a focused command from the development guide.
[Repository and test map](../development.md#repository-map-and-test-map) · [Validation commands](../development.md#validation-commands)

| What you need to prove | Where to look |
| --- | --- |
| Python logic or HTTP behavior | Use the test module in the owning backend domain. HTTP tests live in [`tests/web/`](../../tests/web/) and use shared [app fixtures](../../tests/support/app_fixtures.py). |
| MongoDB writes, queries, or recovery | Run the [MongoDB integration tests](../../tests/storage/test_mongodb.py) with the [isolated replica-set harness](../development.md#opt-in-mongodb-replica-set-tests). |
| UI state or interaction | Start with tests beside the frontend feature, then use the relevant [Chromium scenario](../../tests/browser/). Find browser setup and shared actions in [browser fixtures](../../tests/support/browser_fixtures.py) and test data and controls in the [synthetic backend](../../tests/support/browser_transfer_app.py). |
| Transfer, playback, or recovery | Read the [architecture contracts](../architecture.md), then exercise the affected success and failure paths. Use [hosted checks](#hosted-product-checks) for acceptance criteria that depend on real Telegram or deployed configuration. |
| Docs or release artifacts | Follow the [docs and media checks](../verify.md#check-docs-and-media) or [release verification](../release.md). |

Use an explicit state or response hold for timing-sensitive tests. Verify the
intermediate state, release the hold, then verify the final outcome. Run the
fast, focused, or full Chromium profile listed in the development guide.

Run static checks and isolated tests from the checkout. Run TGDrive for live
checks on the owner-approved hosted or isolated deployment. Keep credentials
and private configuration values out of commits and reports.

## Hosted product checks

1. At kickoff, use the current task or its approved private handoff to find
   the test URL, credentials, and the scope of the disposable database and
   Telegram channels. Ask for the missing private reference if the setup has
   expired or the allowed actions are unclear.
2. Match the deployed revision to the commit under test. With server access,
   list running containers with `docker ps --format '{{.Names}} {{.Image}}'`.
   For a mutable tag, confirm the source commit from the running image's
   revision label or match its digest to the build record. Check
   `/health/ready` before exercising the product. If the deployed revision or
   disposable setup cannot be confirmed, report the hosted check as pending
   and continue with the applicable isolated checks.
3. Use disposable Telegram channels and a unique test folder. Exercise the
   acceptance paths that apply. For a transfer, wait for the job to finish,
   compare the full download with the source, and check the exact bytes and
   `Content-Range` of a requested range. Include Trash and restore when the
   catalog lifecycle changes. Clean up only the test entries you created.
4. Run restart, interruption, and Channel Backup recovery checks on an
   isolated instance with disposable MongoDB and Telegram data. Use the
   contributor live-testing and release guides when the change calls for
   broader checks. [Live Telegram testing](../development.md#live-telegram-testing) · [Release verification](../release.md)

If a hosted check fails, use the timestamp and any request ID to find the
matching entry in owner Logs or the server logs. [Where to read logs](../operations.md#read-useful-logs)

## Verify a merged batch

1. Assign one agent to integrate the completed worktrees into the `dev`
   candidate and handle its push. Queue heavy Chromium runs, full backend
   suites, and container builds one at a time on the shared Azure test VM.
2. Run the affected acceptance checks on the merged revision, including any
   workflow that crosses changes in the batch. For instance, if one ticket
   changes upload recovery and another changes folder deletion, test both
   together when an interrupted upload shares the destination folder. If
   Python code or Python tests changed, including fixtures, the integrating
   agent runs the pinned CI Pyright command from the merged checkout before
   requesting push approval. [CI workflow](../../.github/workflows/ci.yml)

   ~~~bash
   uv run --frozen --all-groups --python 3.14.8 pyright
   ~~~

3. Record the tested commit, environment, commands or test IDs, and outcomes.
   For a hosted check, include the verified deployment revision. Mark each
   check as passed, failed, collected only, skipped, or pending, with the
   reason where applicable. Keep screenshots, traces, and logs private when
   they contain instance details. Link sanitized evidence in the issue or pull
   request. [Issue tracker guide](issue-tracker.md)
