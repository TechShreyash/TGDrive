# TGDrive test guide (`tests/`)

Reuse shared harnesses instead of building ad-hoc app/browser setups:

- HTTP tests (`tests/web/`): reuse [app fixtures](support/app_fixtures.py).
- Database without Docker: `new_store()` in [mongo fixtures](support/mongo_fixtures.py).
- Browser tests (`tests/browser/`): reuse [browser fixtures](support/browser_fixtures.py)
  and the [synthetic backend](support/browser_transfer_app.py).
- Timing-sensitive tests: synchronize on explicit state or response holds rather
  than wall-clock sleeps.

[conftest.py](conftest.py) changes every test: product code that asks the database on the
event loop fails it, and sizes come from an imaginary server with 2 cores and 4 GB.

## Running tests

- Focused unit/HTTP test: `uv run --frozen python -m pytest -q --tb=short <path>`
- MongoDB tests skip without this Docker harness:
  `bash scripts/with-test-mongo.sh uv run --frozen python -m pytest -q tests/storage/test_mongodb.py`
- WebDAV with the real `rclone`, skipped when it is not installed. The two large
  tests also need `with-test-mongo.sh`:
  `uv run --frozen python -m pytest -q -s tests/web/test_webdav_rclone.py`

## Browser tests

- Once: `uv run --frozen --group e2e playwright install --with-deps chromium`, and FFmpeg.
- Build first: `npm run build --prefix website`. An old build stops the tests.
- Run: `TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest -q <test-file>`
- Choose the tests for your changes, committed or not (`git add` new files first):
  `git diff --name-only -z origin/dev | bash scripts/browser-workflow-tests.sh | tr '\0' '\n' | sort -u`.
  CI uses the same script. Add a new source path or test file to it.
- Phone and dark mode: `page.set_viewport_size({"width": 390, "height": 844})` and
  `page.emulate_media(color_scheme="dark")`, as in
  [test_browser_mobile_shell.py](browser/test_browser_mobile_shell.py).
- The `desktop` fixture saves a trace of each test in `cache/browser-e2e/`
  (`TGDRIVE_E2E_ARTIFACTS` changes the folder). Open one with
  `uv run --frozen --group e2e playwright show-trace <file>.zip`.
