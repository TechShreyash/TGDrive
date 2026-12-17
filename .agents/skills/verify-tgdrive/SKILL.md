---
name: verify-tgdrive
description: Verify TGDrive browser behavior and capture evidence on the approved hosted instance or isolated Chromium harness. Use for acceptance checks, hosted smoke checks, and reproducible UI user journeys.
---

# Verify TGDrive

Use the web UI as the primary test surface, using supported HTTP endpoints to
confirm readiness or inspect observable side effects (such as downloaded bytes).
Choose a journey in the [feature map](../../../docs/agent/verification/README.md)
and follow [hosted product checks](../../../docs/agent/testing.md#hosted-product-checks)
for deployment provenance, disposable channel/folder scope, and cleanup rules.

## Launch

Select the launch branch matching the requested environment:

- **Hosted read-only:** open the owner-approved hosted instance from the task
  or private handoff; confirm deployed revision and `/health/ready` per
  [agent testing guide](../../../docs/agent/testing.md#hosted-product-checks).
- **Hosted disposable writes:** use only the approved disposable fixture and a
  unique test folder on the confirmed deployment.
- **Fresh isolated server:** from a clean candidate checkout on the approved
  server, provision a private `.env` (test owner password, empty MongoDB
  database, bot, private Telegram channel, fresh encryption key, free `PORT`
  and HTTPS proxy route per
  [new drive setup](../../../docs/setup.md#docker-compose-on-a-server)) and a
  unique Compose project name (`$TGDRIVE_VERIFY_PROJECT`):

  ~~~bash
  docker compose -p "$TGDRIVE_VERIFY_PROJECT" \
    -f compose.yaml -f compose.server.yaml -f compose.source.yaml up -d --build
  ~~~

  Queue source builds (`tgdrive:local`) on the shared host or pin an
  exact-commit image when another run owns that tag, then complete
  [first sign-in and protection checks](../../../docs/setup.md#5-open-your-drive).
- **Local synthetic Chromium:** install locked frontend dependencies, run
  `npm --prefix website run build`, and execute the mapped Playwright test;
  the fixture starts and stops its own loopback server.

## Doctor

Verify the deployment URL, observed full 40-character commit SHA
(`TGDRIVE_VERIFY_REVISION`), and approved origin (`TGDRIVE_VERIFY_URL`) before
entering credentials:

~~~bash
uv run --frozen --group e2e playwright install chromium
uv run --frozen --group e2e .agents/skills/verify-tgdrive/scripts/hosted-smoke.py \
  doctor --url "$TGDRIVE_VERIFY_URL" --revision "$TGDRIVE_VERIFY_REVISION"
~~~

The helper verifies `/health/ready`, signs in once in a fresh Chromium context
(reading the password without echo or from stdin), and waits for the owner
**Logs** link. When verifying an expected recovery-only instance (where normal
`/health/ready` deliberately fails), run the scoped recovery journey in
[Logs](../../../docs/agent/verification/logs.md) directly.

## Drive and capture evidence

Open the matching file in the [feature map](../../../docs/agent/verification/README.md)
and drive every listed entry point via accessible names (or run its mapped
Playwright test for isolated runs):

- **Hosted Logs smoke check:** `hosted-smoke.py logs` takes the same flags as
  `doctor`, verifies **Logs** and `GET /api/v1/logs` (HTTP 200), and writes
  cropped `before.png`, `after.png`, and `steps.txt` under a unique
  `cache/browser-e2e/hosted-logs-*/` directory.
- **Hosted constraints:** drive regular UI flows and supported HTTP endpoints
  only (fixture control routes and injected failures belong to synthetic runs).
- **Fixture artifacts:** set `TGDRIVE_E2E_ARTIFACTS` to a unique ignored path.

Record the commit, verified deployment revision, environment, user action,
visible outcome, and durable side effects. Sanitize shared evidence so traces,
screenshots, private instance URLs, filenames, share tokens, and credentials
stay local. Report missing preconditions as `pending` naming the affected entry
point.

## Cleanup

Leave captured evidence on disk (`cache/browser-e2e/...` or
`TGDRIVE_E2E_ARTIFACTS`) and verify it still exists after teardown:

1. Close manual browser contexts and delete only the test catalog entries you
   created.
2. For a fresh server run started by this task, tear down its containers and
   network with the same Compose project and flags (`down`), removing disposable
   data volumes only when provisioned for this run and explicitly authorized.
3. Update the matching journey file in `docs/agent/verification/` whenever user
   entry points or assertions change.

**Done when:** the candidate commit/revision is verified, every applicable
entry point is exercised or reported `pending` with its unmet precondition,
sanitized evidence survives on disk post-cleanup, and test state is torn down.
