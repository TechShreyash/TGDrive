---
name: verify-tgdrive
description: Verify TGDrive web behavior through the actual browser on the approved hosted instance or through the repository's isolated Chromium harness. Use for acceptance checks that need a reproducible user journey and evidence.
---

# Verify TGDrive

Use the web UI as the primary test surface. Use supported HTTP endpoints to
confirm readiness or check an observable side effect, such as a downloaded
file's bytes. Choose the journey in the [feature map](../../../docs/agent/verification/README.md).
The [agent testing guide](../../../docs/agent/testing.md) covers test selection,
deployment provenance, and merged batches.

## Launch

For live checks, open the owner-approved hosted instance from the current task
or private handoff. Reuse it for read-only journeys. To exercise writes, use
the approved disposable fixture and a folder unique to this run.

When the task calls for a fresh install, start the candidate on the approved
isolated server. From a checkout at the candidate revision, provision a private
`.env` with the test owner password, empty MongoDB database, bot, private
Telegram channel, and a fresh encryption key. Choose a free `PORT` and its HTTPS proxy route. Use the
[new drive setup](../../../docs/setup.md#docker-compose-on-a-server) for the
configuration details. Choose a unique Compose project name and keep it for
teardown.

~~~bash
docker compose -p "$TGDRIVE_VERIFY_PROJECT" \
  -f compose.yaml -f compose.server.yaml -f compose.source.yaml up -d --build
~~~

The source overlay builds `tgdrive:local`. Queue source builds on the shared
host or use a confirmed exact-commit image if another run owns that tag.
Complete [first sign-in and protection checks](../../../docs/setup.md#5-open-your-drive)
for a fresh instance. For repeatable checks without live Telegram, build the
frontend with `npm --prefix website run build` after installing its locked
dependencies. Then run the mapped Playwright test from the checkout. The
fixture starts its own loopback process and cleans it up.

## Doctor

Match the hostname to the approved deployment and compare the image's exact
commit tag or revision label with the candidate. Use the deployment's build
record when the tag is mutable. On a Compose source build, record the checkout
commit and verify the running image ID came from that build. Confirm the port or
route belongs to the intended instance before supplying credentials.
Use the approved origin and observed full revision as `TGDRIVE_VERIFY_URL`
and `TGDRIVE_VERIFY_REVISION` below.

~~~bash
uv run --frozen --group e2e playwright install chromium
uv run --frozen --group e2e .agents/skills/verify-tgdrive/scripts/hosted-smoke.py \
  doctor --url "$TGDRIVE_VERIFY_URL" --revision "$TGDRIVE_VERIFY_REVISION"
~~~

The helper checks `/health/ready`, signs in once in a fresh Chromium context,
and waits for the owner Logs link. It prompts without echo or reads a single
line from an approved private credential source on stdin. A recovery-only
instance deliberately fails the normal readiness gate. Follow the scoped
recovery check in the [Logs journey](../../../docs/agent/verification/logs.md)
when recovery is the expected state.

## Drive and capture evidence

Open the matching feature file. Follow the user entry points with accessible
names or use its existing Playwright test for the isolated route. The hosted
`logs` subcommand uses the same arguments as `doctor` and then drives its
read-only journey. On hosted runs, use only the regular UI and supported HTTP
requests. The fixture's routes and injected failures are for synthetic runs.

Record the commit, environment, user action, visible outcome and any
durable result. The hosted helper writes cropped before and after screenshots
and `steps.txt` to a unique `cache/browser-e2e/hosted-logs-*/` directory.
Set `TGDRIVE_E2E_ARTIFACTS` to a unique ignored path for fixture runs.
Keep traces and private instance details out of public evidence. Report missing
preconditions as pending with the attempted entry point.

## Cleanup

The helper closes its Chromium session and leaves its evidence on disk.
Close any manual test context and remove only test entries you created. For a
fresh server run started by this task, use the same Compose project and flags
with `down` to remove its containers and network. Remove its disposable data
only when it was provisioned for this run and cleanup is authorized. Verify
the evidence directory still exists.

Update the feature map when user entry points or assertions change. Use
`$maintain-verification-skill` if the companion skill is installed.
