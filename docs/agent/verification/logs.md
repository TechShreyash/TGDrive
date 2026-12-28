# Read owner Logs

The owner can see recent events, narrow them with search and filters, and
reach Logs even in the recovery shell.

## Sub-features

- `logs-open` opens Logs from owner navigation.
- `logs-filter` narrows recent events and verifies the result after refresh.
- `logs-recovery` opens Logs from the recovery shell.

## How to get to it (user POV)

- Sign in and choose **Logs** in the sidebar. On mobile open **Toggle Navigation** first.
- Use **Search logs**, **Problems**, and **Refresh** on the Logs page.
- Choose a row (its button is named **Details**) for technical data and **Copy Support Details**.
- In recovery, choose **Logs** from owner navigation or open `/?view=logs` as the owner.

## Driving it with Playwright

On the ready hosted instance, use the approved owner credentials and the
revision confirmed in [Doctor](../../../.agents/skills/verify-tgdrive/SKILL.md#doctor).

~~~bash
uv run --frozen --group e2e .agents/skills/verify-tgdrive/scripts/hosted-smoke.py \
  logs --url "$TGDRIVE_VERIFY_URL" --revision "$TGDRIVE_VERIFY_REVISION"
~~~

The command clicks the **Logs** link, checks its heading and **Search logs**,
and confirms that the browser's `GET /api/v1/logs` returns HTTP 200. Verify
the evidence named in the command output. Run the fixture to filter known
recent events and cover the recovery-specific route.

~~~bash
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest -q \
  tests/browser/test_browser_owner_logs.py::test_owner_filters_recent_transfer_logs \
  tests/browser/test_browser_owner_logs.py::test_signed_in_owner_can_open_logs_in_the_recovery_shell
~~~

## Gotchas

- Filters require a known matching event. Use a fixture before assuming a hosted instance contains the right event.
- A normal hosted navigation pass does not cover the recovery route. Use a disposable recovery instance for live recovery proof.
- Crop or sanitize captures to avoid exposing file names and event details.
