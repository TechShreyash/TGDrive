# TGDrive test guide (`tests/`)

Reuse shared harnesses instead of building ad-hoc app/browser setups:

- HTTP tests (`tests/web/`): reuse [app fixtures](support/app_fixtures.py).
- Browser tests (`tests/browser/`): reuse [browser fixtures](support/browser_fixtures.py)
  and the [synthetic backend](support/browser_transfer_app.py).
- Timing-sensitive tests: synchronize on explicit state or response holds rather
  than wall-clock sleeps.

## Running tests

- Focused unit/HTTP test: `uv run --frozen python -m pytest -q --tb=short <path>`
- Isolated MongoDB replica-set tests:
  `bash scripts/with-test-mongo.sh uv run --frozen python -m pytest -q tests/storage/test_mongodb.py`
- Chromium E2E tests (requires a fresh `npm run build --prefix website`):
  `TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest -q <test-file>`
- Map changed paths to focused Chromium tests:
  `git diff --name-only -z dev | bash scripts/browser-workflow-tests.sh | tr '\0' '\n' | sort -u`
