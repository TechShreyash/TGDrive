# Develop and release TGDrive

[Docs home](README.md) · [Architecture](architecture.md) · [Release verification](release.md)

Development needs Docker with Compose 2.24+, [uv](https://docs.astral.sh/uv/getting-started/installation/),
which also installs Python, and Node from the
[supported versions](#version-baseline-and-dependency-policy). Linux and macOS work
natively; on Windows, use WSL Ubuntu with the checkout in the Linux filesystem.
Develop on `dev`; normal installations use stable `main` or a published tag
through [Setup](setup.md). How to propose changes: [CONTRIBUTING.md](../CONTRIBUTING.md).

| Task | Start here |
| --- | --- |
| Edit the app | [Install](#install-the-development-environment) · [Run](#run-while-editing) · [Sample content](#preview-with-sample-content) |
| Deploy code you changed | [Build from your checkout](setup.md#build-from-the-repository-dev-or-local-edits) · [Deploy a custom image](setup.md#deploy-your-custom-image-to-another-machine) |
| Choose checks | [Validation commands](#validation-commands) · [Live Telegram](#live-telegram-testing) |
| Find the code | [Repository/test map](#repository-map-and-test-map) · [Code conventions](#code-conventions) |
| Preserve behavior | [Frontend](#frontend-contracts) · [Channel backups](architecture.md#independent-channel-backup-contracts) · [Readers](architecture.md#selective-pdf-resources) |
| Prepare a release | [CI](#when-github-checks-run) · [Source releases](#source-releases) · [Release procedure](release.md) |
| Update guides or captures | [Documentation policy](#documentation-maintenance) · [Media guide](assets/README.md) |

## Install the development environment

```bash
uv sync --frozen --all-groups
npm ci --prefix website
npm run build --prefix website
```

Keep lockfiles. Ordinary tests inject fake resources and need no live Telegram credentials.

In VS Code connected to the Ubuntu WSL workspace, use the workspace
`.venv/bin/python` interpreter for Pylance. The workspace default points there;
if another interpreter is selected, choose the workspace environment explicitly.
Keep diagnostics enabled and use the shared Pyright configuration in
`pyproject.toml`. The all-groups sync also installs the development-only
`e2e` group used by browser tests and the brand asset script. Node 24.22 or
newer (below 25) is required (`.nvmrc` pins `24.24.0`, matching CI).

Native development needs `aria2c` on `PATH` for torrent imports and `qpdf` and
`prlimit` for PDF password changes. Ubuntu packages are `aria2`, `qpdf`, and
`util-linux`. Docker includes these tools. Torrent unit tests use synthetic
metadata and engine responses.

## Run while editing

With your private `.env` and a test drive. For a new drive, put `TGDRIVE_AUTO_SECRETS=true`
in front of the command, or set `SESSION_SECRET`:

```bash
COOKIE_SECURE=false uv run --frozen python -m uvicorn tgdrive.web.app:create_app --factory \
  --host 127.0.0.1 --port 8000 --workers 1 \
  --timeout-graceful-shutdown 10 --no-access-log
```

In another terminal:

```bash
npm run dev --prefix website
```

Vite normally serves 5173 and proxies API/media to 8000; production builds use 8000.

> [!IMPORTANT]
> Run one owner per drive. Avoid reload during real uploads unless testing
> interruption recovery.

## Preview with sample content

```bash
npm run build --prefix website
TGDRIVE_UI_SHOWCASE=1 uv run --frozen --group e2e python -m uvicorn \
  tests.support.browser_transfer_app:app --host 0.0.0.0 --port 18767
```

Open [localhost:18767](http://localhost:18767/) with `offline browser test password`.
The fixture seeds files, transfers, shares, caches, performance and reading samples
without Telegram credentials. The sample Automatic tuning report uses the
production sizing rules with example disk, CPU and memory readings. Restart
resets the fixture. Showcase uses the production
16 GiB file cap; ordinary browser tests use 32 MiB. Never publicly deploy the
fixture or its `/__test__` endpoints.

## Validation commands

Choose what to run and report with [Verify a change](verify.md). For everyday
checks, use the unified runner from the repository root:

```bash
bash scripts/check.sh fast      # Ruff, changed-file Pyright, oxlint, tsc, Prettier
bash scripts/check.sh backend   # Ruff, full Pyright, pytest
bash scripts/check.sh frontend  # Prettier, oxlint, tsc, test:viewers, Vitest, build
bash scripts/check.sh full      # Offline CI-equivalent pass
```

`full` also runs the [MongoDB tests](#opt-in-mongodb-replica-set-tests) when Docker
is running. Without Docker it skips them and says so at the end.

Run relevant checks for a small change (use `uv run --frozen --all-groups pyright <files>`
for fast targeted Python typechecking while iterating). Before release, run full
validation and [artifact verification](release.md). Coverage requires opt-in isolated MongoDB;
offline tests alone do not sufficiently exercise the production database.
Commands below record no pass. Mocked requests and synthetic backends do not
measure live Telegram/MongoDB throughput or certify deployment.

| Change | Checks to include |
| --- | --- |
| Backend behavior | Focused Python tests + targeted `pyright <files>`; MongoDB tests for persistence changes |
| Interface | Formatting, `oxlint`, typecheck, Vitest (`npm run test:viewers` if viewer scripts changed), build, and relevant Chromium workflows |
| Transfer/recovery | Retry, cancellation, interruption and ownership-loss cases |
| Release | Full checks below, then a clean extracted archive |

| Focused area | Where to look |
| --- | --- |
| Upload recovery, folder moves, errors and cross-tab cancellation | [`test_browser_transfer_recovery.py`](../tests/browser/test_browser_transfer_recovery.py) and transfer journal/receipt tests; preserve acknowledged offsets and source files after history cleanup. |
| Video, audio and PDF resume and owner/share isolation | `tests/storage/test_reader_progress.py`, `tests/web/test_reader_progress.py`, `website/src/features/previews/ReaderProgress.test.ts`, `audioProgress.test.ts`, `tests/browser/test_browser_player_resume.py` and `tests/browser/test_browser_pdf_resume.py`; cover ordered writers, completion, failed saves and recovery. |
| Image zoom, next and previous file, and code colours | `website/src/features/previews/{imageZoom,previewSiblings,highlight}.test.*` and [`test_browser_viewer_navigation.py`](../tests/browser/test_browser_viewer_navigation.py). |
| Navigation reuse, stale requests and share indicators | [`test_browser_navigation_requests.py`](../tests/browser/test_browser_navigation_requests.py) and [`test_catalog_statistics.py`](../tests/storage/test_catalog_statistics.py). |
| Idle/hidden polling and thumbnail scroll reuse | `website/src/app/statusPolling.test.ts`, `website/src/features/transfers/jobPolling.test.ts`, `tests/browser/test_browser_file_views.py`; sending/retry correctness stays independent of polling. |
| PDF search, outline and pinch zoom | `pdfText.test.ts`, `pdfSearch.test.ts`, `pdfPageText.test.ts`, `pdfOutline.test.ts` and `pinchZoom.test.ts` in `website/src/features/previews/pdf/`; browser flows in `tests/browser/test_browser_pdf_search.py`. |
| Archive listings and single files from an archive | `tests/media/test_archive_entry.py` and `test_archive_headers.py` (also hostile archives), `tests/web/test_archive_entry.py`, `website/src/features/previews/archives/archiveEntry.test.ts` and `tests/browser/test_browser_zip_preview.py`. |
| Thumbnail regeneration and selective readers | `tests/media/test_thumbnail_rebuild.py`, `test_generated_thumbnails.py`, `test_thumbnails.py`, `test_zip_preview.py`, `test_multipart_previews.py`; synthetic browser flows in `test_browser_thumbnail_rebuild.py` and `test_browser_zip_preview.py`. |

<details>
<summary>Focused archive, URL, torrent and download commands</summary>

For archive work, run the service, format, API and UI checks.

```bash
uv run --frozen --all-groups python -m pytest -q \
  tests/transfers/test_archives.py tests/transfers/test_archive_formats.py tests/web/test_archives.py
npx --prefix website vitest run src/features/files/archiveApi.test.ts src/features/transfers/archiveJobs.test.ts
npm run build --prefix website
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest -q \
  tests/browser/test_browser_archives.py
```

For URL intake changes, the focused offline checks are:

```bash
uv run --frozen --all-groups python -m pytest -W error \
  tests/transfers/test_remote.py tests/transfers/test_remote_ranges.py tests/transfers/test_remote_retries.py \
  tests/transfers/test_remote_scheduler.py tests/transfers/test_remote_sources.py \
  tests/transfers/test_remote_storage.py tests/transfers/test_transfers.py \
  tests/observability/test_transfer_metrics.py tests/transfers/test_staging_admission.py -q
```

These cover fake HTTP responses, staging admission, progress versus durable state,
cancellation and handoff to fake Telegram.

For torrent imports, include engine, destination, staging and history recovery:

```bash
uv run --frozen python -m pytest -q tests/transfers/test_torrent.py \
  tests/transfers/test_torrent_imports.py tests/web/test_torrent_imports.py \
  tests/transfers/test_staging_admission.py tests/transfers/test_remote_job_recovery.py \
  tests/transfers/test_upload_destinations.py tests/transfers/test_transfer_history.py
npm run build --prefix website
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest -q tests/browser/test_browser_torrent_import.py \
  tests/browser/test_browser_shell_and_search.py::test_keyboard_dialog_focus_and_unicode_search
```

For Telegram download admission and request-status changes, the focused offline
regressions are:

```bash
uv run --frozen --all-groups python -m pytest -W error \
  tests/media/test_media_request_fairness.py tests/media/test_file_range_admission.py \
  tests/media/test_file_status.py tests/media/test_media_scheduler.py \
  tests/media/test_media_admission_priority.py tests/media/test_stream_delivery.py \
  tests/media/test_multipart_streaming.py tests/web/test_app.py -q
npx --prefix website vitest run src/features/previews/Preview.test.ts
npm run check --prefix website
```

These exercise cold-file sharing, priority/cancellation, thumbnail source reads,
exact delivery, authorized status and bounded retries. UI retry/close and video
status cases are in `tests/browser/test_browser_preview_player.py`.

</details>

<details>
<summary>Full lint, tests, security and build checks</summary>

The coverage command uses Docker to start and remove a
[disposable MongoDB replica set](#opt-in-mongodb-replica-set-tests).

On WSL, check the filesystem with `findmnt -T /tmp` before running full suites
alongside browser tests. If `/tmp` is a RAM filesystem, point `TMPDIR` at a
fresh directory on the Linux disk with enough free space for the fixtures.
Recovery tests use the normal free-space guard, so a shared, nearly full
temporary filesystem can fail replication and activation cases.

```bash
uv lock --check
npm run format:check --prefix website
npm run lint --prefix website
npm run typecheck --prefix website
npm run test:viewers --prefix website
npm test --prefix website
npm run build --prefix website
uv run --frozen --all-groups pyright
uv run --frozen --all-groups ruff check tgdrive tests scripts
uv run --frozen --all-groups ruff format --check tgdrive tests scripts
bash scripts/with-test-mongo.sh uv run --frozen --all-groups python -m pytest -W error \
  --cov=tgdrive --cov-report=term-missing
uv run --frozen --all-groups bandit -c pyproject.toml -r tgdrive
uv run --frozen --all-groups pip-audit --strict
npm audit --prefix website --audit-level=high
docker compose --env-file .env.example config --no-env-resolution --quiet
```

The locked Pyright 1.1.414 checks `tgdrive`, `scripts` and `tests` in standard
mode using the configured Python 3.14 environment. The CI Quality job runs
the same check after syncing all dependency groups. Static analysis does not
establish runtime behavior or replace the relevant tests. Keep the 80% coverage floor. Compose
validation checks syntax, not placeholder credential validity.

The CI `pip-audit` command checks the installed Python environment on Linux.
It covers runtime packages and all dependency groups (`dev` and `e2e`),
including transitive packages. The container installs runtime
dependencies with `uv sync --frozen --no-dev --no-install-project`.

To audit the container's locked Python dependencies separately, export that
scope and give its pinned, hashed requirements to the locked audit tool.

```bash
(
  audit_requirements=$(mktemp) || exit 1
  trap 'rm -f -- "$audit_requirements"' EXIT
  uv export --frozen --no-dev --no-emit-project --quiet -o "$audit_requirements" &&
    uv run --frozen --all-groups pip-audit --strict --disable-pip --require-hashes \
      --requirement "$audit_requirements"
)
```

</details>

<details>
<summary>Chromium with the synthetic backend</summary>

```bash
uv run --frozen --group e2e playwright install --with-deps chromium

# Fast Chromium profile used on every pull request and push to dev
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest \
  -m 'e2e and browser_fast' tests/browser/

# Full Chromium profile required for release verification
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest \
  -m e2e tests/browser/

# Focused explicit-refresh pending, failure and confirmation checks
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest \
  tests/browser/test_browser_refresh_feedback.py

# Local watch-position persistence, Continue, completion and browser isolation
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest \
  tests/browser/test_browser_player_resume.py
```

Add `--collect-only -q` to either profile command to list its tests. The fast
profile covers sign-in, uploads and browsing on mobile, Starred and Trash, public
shares, PDF and video previews, Channel Backup, storage recovery and owner Logs.
The full profile collects every `e2e` test under `tests/browser/`. Install
FFmpeg for generated video fixtures. For a focused run, pass a test file or pytest
node ID as in the examples above.

On Windows, install Chromium and its libraries inside WSL. Evidence stays in ignored `cache/browser-e2e`
and feature folders. These render real UI against a test backend, without proving
live Telegram transfers. The synthetic browser server and shared HTTP fixture
each use one in-memory MongoDB adapter per app for catalog and runtime data. Put reusable
scenario setup in `tests/support/` so a test can run directly by its pytest node
ID as well as with the rest of its module. Only dedicated tests generate
image-heavy PDF fixtures.

For player interaction changes, include `test_browser_player_gestures.py`,
`test_browser_player_mobile.py` and `test_browser_player_settings.py` under
`tests/browser/`. They use decoded media, a generated 65-second H.264/AAC gesture fixture,
320/390 px portrait and 720 px landscape layouts, keyboard and fullscreen checks.
Emulated touch is separate from physical-device/other-browser validation.

`test_browser_player_resume.py` covers local watch positions across preview close
and reload, explicit Continue versus normal Play, completion cleanup and separate
browser profiles. `website/src/features/previews/ReaderProgress.test.ts`
covers invalid positions and unavailable/full browser storage.

`test_browser_player_controls.py` covers measured loading feedback, held delivery
and decoded audio, frame stalls, retries, source-byte retention and buffered
forward seeks during simulated network loss. The pinned-player checks in
`website/scripts/check-movi-player.js` also exercise bitrate scaling, refill
hysteresis, allocation failure, shared/non-shared buffer growth and hardware EOF
drain. `website/src/features/previews/video/MoviPlayerAdapter.test.ts` covers device-hint ceilings and the
missing-hint fallback. Validate actual HEVC profiles on the
target browser/OS; browser-native support alone does not validate the custom
player. Thumbnail repair tests use cached sources and forbid origin payload reads;
thumbnail rendering tests require FFmpeg and Poppler.

</details>

<a id="opt-in-mongodb-replica-set-tests"></a>

<details>
<summary>Opt-in MongoDB replica-set tests</summary>

From the repository root, run the tests through the same Docker harness used in CI.

```bash
bash scripts/with-test-mongo.sh uv run --frozen --all-groups python -Werror -m pytest \
  tests/storage/test_mongodb.py -q
```

The harness starts a pinned MongoDB image on a dedicated Docker network with a
64,000 open-file limit and publishes a free loopback port. It waits for a writable
primary, then passes `TGDRIVE_MONGO_TESTS=1` and `TGDRIVE_TEST_MONGODB_URI` to the
command. It removes the container, volumes and network on exit. Startup failures
print the container state and recent MongoDB logs before cleanup.

`tests/web/test_latency_budget.py` limits how many database commands a page, a change
and a small upload may send. Each command costs one trip to the database. When you make
a request cheaper, lower its limit in the same change.

To use a replica set you manage separately, set both variables for the test
command. Use a dedicated test URI. Tests use only explicitly configured test
URIs and create randomly named `tgdrive_test_` databases for cleanup.

</details>

### Cold owner startup

Compare production builds on the same server with the same fixture, browser
settings and workload. Start each run in a fresh signed-in context with browser
cache disabled. Record decoded JavaScript response bytes and elapsed time through
the first visible My Files listing. Measure first open and verify direct entry
for each affected viewer or settings view. Record the network profile and report
the median across repeated runs.

### Live Telegram testing

Use disposable channels/test credentials and owner-authorized message mutations.
Record sizes, original-download checksums, rendered previews and confirmed remote
outcomes privately. Never commit credentials or traces.

## CI checks

### When GitHub checks run

The [CI workflow](../.github/workflows/ci.yml) keeps routine pushes focused:

| Trigger | Checks |
| --- | --- |
| Push to `main` | Quality/security, frontend, native media, and backend tests with isolated MongoDB and coverage |
| Push to `dev` | Core checks, fast Chromium, and focused Chromium for the pushed changes |
| Pull request | Core checks, fast Chromium, and focused Chromium for matched source changes or changed browser tests. Container-related changes also build and smoke-check the AMD64 container. |
| Manual CI run | Core checks, plus the selected additional suite |
| Manual Build deployment image on dev | Waits for [passing CI on that commit](#deployment-images-need-passing-ci), then builds native AMD64 and ARM64 test images, with optional Coolify redeploy |
| Every Monday | [Weekly audit](#weekly-audit) of locked packages and published images |
| Application version tag push | Core checks, full Chromium and GitHub source archive verification before release image publication |

All Python jobs use the version in `.python-version`, which matches the Docker
image. There is no older-version test matrix. The backend job uses Ubuntu 24.04 and
the [disposable MongoDB harness](#opt-in-mongodb-replica-set-tests).

The native media job builds the `system` stage of the Dockerfile. That stage holds
Python and the Debian tools TGDrive ships. The job runs the media and PDF password
tests in it, also when a backend test fails.

Pushes confined to Markdown, `docs/` or `LICENSE` skip automatic CI. Every pull
request runs CI, including documentation-only changes, so required merge checks
can finish. Check relative guide links when preparing a release.

Release pull requests should pass `Quality and security`, `Frontend behavior`,
`Backend tests`, `Native media tests` and `Chromium end-to-end` before merging into
`main`.
Repository branch protection is currently disabled; maintainers follow this
release process without GitHub enforcing a merge gate.
PRs that change `Dockerfile`, `.dockerignore`, a Compose file, `.python-version`, Python or
frontend manifests/locks, `website/vendor/`, `tgdrive/server.py`, the container
smoke scripts, or the CI and container image workflows also need a passing
`Container build (amd64)`.
That job also starts the MongoDB service from `compose.mongodb.yaml` and writes to it
with TGDrive's account.
The manual `container`, `release` and `all` suites run the same check on native
AMD64 and ARM64 runners. Application tag pushes verify the GitHub source
archive, then build and smoke-check the local AMD64 Compose image from that
extraction.

In **Actions → CI → Run workflow**, select the branch and additional suite:

| Suite | Additional work |
| --- | --- |
| `core` (default) | None |
| `browser` | Full Chromium against the synthetic backend, in six parallel parts |
| `container` | AMD64/ARM64 image builds and local container smoke checks |
| `release` | Full Chromium, container checks and extracted GitHub source archive verification |
| `all` | Same checks as `release` |

The [focused selection](../scripts/browser-workflow-tests.sh) maps changes in
Files, Shares, previews, Transfers, Settings, Backup, Logs and Performance to
relevant Chromium modules. PRs and `dev` pushes also run changed browser test
modules. For changes in shared code, run the relevant modules explicitly or
select `browser` for the full profile.

In a manual run, container checks wait for core checks and archive verification
waits for the container. Every selected check must pass before release. Use the
manual suites to check candidates before pushing the release tag. Actions keeps
browser evidence for 14 days.

This avoids rebuilding Docker images and extracted releases for every push
while keeping installation and packaging verification available before shipping.

### Deployment images need passing CI

**Build deployment image** reads the newest CI run on `dev` for the exact commit. It
waits up to an hour for a running one and stops unless CI succeeded. Pushes that
change only documentation have no CI run, so start the CI workflow on `dev` first.
In an emergency, select the option to build without passing CI. The run summary then
says that CI was not checked.

### Weekly audit

The [weekly audit](../.github/workflows/weekly-audit.yml) checks the locked Python and
frontend packages on `dev` and on the latest release. It also looks for Debian
security updates that the published images lack. When a check fails, it opens an issue
or comments on the open one. For a missing Debian update, build a new image.

GitHub runs scheduled workflows from `main`, so changes to it start after a release.
You can also start it by hand.

### Debian updates in the image

Each image build installs the current Debian security updates. Builds in GitHub Actions
reuse the package layer for at most a week. A local build reuses its cached layer until
you pass a new value:

```bash
docker compose -f compose.yaml -f compose.override.yaml -f compose.source.yaml \
  build --build-arg APT_REFRESH="$(date +%s)" app
```

The image does not unpack Mesa's graphics drivers (about 190 MB). FFmpeg needs them
only to open a window, which TGDrive never does.

## Version baseline and dependency policy

| Tool/runtime | Baseline |
| --- | --- |
| App Python | 3.14.11 |
| uv | 0.13.4 |
| Frontend Node | 24.24.0 LTS |
| Container targets | Linux AMD64/ARM64 |

Exact libraries live in [pyproject.toml](../pyproject.toml), [uv.lock](../uv.lock),
[package.json](../website/package.json), [package-lock.json](../website/package-lock.json)
and [Dockerfile](../Dockerfile). Do not replace locks with unconstrained installs.
Updates need affected integration checks; configuration alone is not executed
evidence.

`requires-python` in `pyproject.toml` accepts every 3.14 release from the baseline on.
Dependabot needs that range, because it resolves updates with a newer 3.14 release. The
app still runs on the exact version in the table. To change it, update these places
together, then run `uv lock`:

- `.python-version`
- the `python:` image tag and digest in `Dockerfile`
- the ignored `python` versions in `.github/dependabot.yml`
- the table above

A test checks that they agree.

### Dependabot updates

[Dependabot](../.github/dependabot.yml) schedules routine update checks against
`dev` on Mondays between 04:00 and 04:45 Asia/Kolkata. Minor and patch updates are
grouped per ecosystem; other major updates stay separate for review. Each of the
four ecosystems allows at most two open routine PRs targeting `dev`, eight in
total. Grouping reduces review work; it does not establish compatibility or
merge updates automatically.

Docker Python stays at the baseline above so its image matches `.python-version`;
same-version digest updates remain eligible. Docker Node and
`@types/node` stay below 25. Change these constraints together with the runtime
pins, locks and CI when deliberately upgrading the supported versions. Dependabot
does not track the uv image in `COPY --from`; update it manually alongside CI's
`UV_VERSION`.

GitHub reads the configuration from default `main`, so edits on `dev` take effect
after release to `main`. Routine updates follow the versioned release process.
[Security updates](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-options-reference#target-branch)
still target `main` and have separate limits; these `dev` rules do not configure
or enable security updates. Keep repository security updates enabled, review
their fixes promptly and carry merged fixes back to `dev`.

## Code conventions

Use the existing tool policies: Python follows the Ruff rules and 88-column limit
in `pyproject.toml`; frontend TypeScript uses strict checking (`website/tsconfig.json`),
Oxlint (`website/.oxlintrc.json`), and the 80-column Prettier configuration in
`website/.prettierrc.json`. Authored code uses four-space
indentation. `.editorconfig` keeps UTF-8, LF and final newlines consistent across
editors. Run `npm run check --prefix website` and `npm run format:check --prefix website`
to verify authored frontend source (CI runs the same checks). `npm run format --prefix website`
applies the formatter.

- Before adding a helper or abstraction, check the existing owner and its callers;
  reuse it when it covers the behavior. Keep a single-use change local unless a
  shared boundary removes real duplication without obscuring its error handling.
- Give each module a focused responsibility and name it after the behavior it owns.
  Import its concrete owner instead of adding forwarding modules or barrel exports.
- Use descriptive names and explicit units for time, byte counts and limits. Type
  service boundaries and structured results; avoid spreading `Any` or type casts.
- Keep components with their feature. Shared code serves multiple features and
  does not import the application shell. Extract independently useful helpers
  when they make policy or control flow clearer.
- Prefer guard clauses and named decisions to deeply nested branches. Comments
  explain intent, invariants and recovery limits; docstrings describe contracts.
- Catch the errors a boundary can handle. Preserve cancellation, request identity
  and durable-state ordering in transfer and recovery code; see the
  [architecture contracts](architecture.md).

## Repository map and test map

| Location | What belongs here |
| --- | --- |
| `tgdrive/` | Backend domain packages; see the [backend code map](architecture.md#components) |
| `website/src/app/` | Application shell, login, navigation and page composition |
| `website/src/features/` | Files, shares, transfers, previews, settings/storage, performance and backup UI |
| `website/src/shared/` | Common API client, types, controls, branding and theme |
| `tests/` | Python tests grouped into domain packages, plus `browser/` |
| `tests/support/` | Shared app fixtures, synthetic server and generated samples |
| `tests/fixtures/` | Committed media fixtures shared by tests |
| `scripts/` | Check runner, test database, container and release checks, viewer vendoring and brand assets |
| `scripts/benchmark/` | [Benchmark suite](benchmarks/README.md) for a private test instance |
| `docs/` | Public guides and their showcase assets |
| `website/public/` | Browser assets, fonts, player and third-party notices |

Keep new code in its owning domain. Frontend styles and `*.test.ts` / `*.test.tsx`
files stay beside the module they exercise. Backend imports use concrete modules,
for example `tgdrive.storage.store`; Python test helpers use qualified imports
such as `tests.support.app_fixtures`. Retain lazy imports where they break
dependency cycles; reusable fixtures belong in support modules, outside test cases.
Use feature folders for cohesive groups of code. Single-screen code belongs with
its existing owner: login in `app/`, and the storage/settings screen in `settings/`.

Use `tgdrive.web.app:create_app` as the ASGI factory and import settings from
`tgdrive.core.config`. `tgdrive/server.py` launches the container; startup handles
initialization and the website provides administration and recovery.
Keep Compose files, the Dockerfile, manifests and lockfiles at the root for tooling.
`website/src/main.tsx` remains the frontend entrypoint.

Runtime state belongs in `data/` and `cache/`; dependencies, bytecode and builds
belong in their ignored generated directories. VS Code hides these generated
folders through `.vscode/settings.json` without removing their contents. Existing
`output/` captures and design drafts are ignored local development evidence;
public showcase media belongs in `docs/assets/`.

<details>
<summary>Choose a focused test area</summary>

| Area | Python test directory |
| --- | --- |
| Lifecycle, configuration and packaging | `tests/core/` |
| HTTP, security, sharing, listing, connections and demo access | `tests/web/` |
| Catalog and MongoDB | `tests/storage/` |
| Telegram clients, Main Bot, Bot Imports and Premium login | `tests/telegram/` |
| Jobs, uploads, split files and URL imports | `tests/transfers/` |
| Streaming, cache, previews and thumbnails | `tests/media/` |
| Checkpoints and database recovery | `tests/recovery/` |
| Independent channel backups and activation | `tests/replication/` |
| Performance counters, logging, request IDs and history | `tests/observability/` |
| Speed check for owners | `tests/speedcheck/` |
| Benchmark suite | `tests/benchmark/` |
| Real Chromium with synthetic backend | `tests/browser/` |

The default pytest invocation still discovers `tests/` recursively. Browser tests
remain opt-in through `TGDRIVE_E2E=1`; MongoDB integration tests retain their own
opt-in configuration. For side-effect changes, cover retry, cancellation,
interruption and ownership loss against the [architecture contracts](architecture.md).

</details>

## Frontend contracts

Keep the file manager focused on browsing, transfers and maintenance. Use a
compact toolbar, independently scrolling workspace and restrained bordered
sections. The [checked-in captures](showcase.md) illustrate the interface.

| Concern | Canonical source |
| --- | --- |
| Palette, typography and workspace layout | [Application CSS](../website/src/app/style.css) |
| Shared control styles | [Design-system CSS](../website/src/shared/design-system.css) |
| Mantine provider and component defaults | [DesignSystem.tsx](../website/src/shared/DesignSystem.tsx) |
| Light, dark and system appearance | [theme.ts](../website/src/shared/theme.ts) |
| Brand artwork | [SVG masters](../website/public/static/brand/) |

- Reuse semantic tokens, bundled typefaces and Lucide icons. Keep logo cobalt
  separate from interface action colors. Use tabular numerals for measurements.
- Use `BrandLogo`; preserve the SVG masters' proportions, openings
  and clear space. Generate raster assets with
  `uv run --frozen --group e2e scripts/brand-assets.py`, using the Chromium
  installed for the [browser tests](#validation-commands).
- Retain native dialog and custom player behavior. Keep shared theme variables
  in bundled external CSS and preserve the content security policy.
- Preserve keyboard focus and saved appearance. Target 4.5:1 text contrast, 3:1
  meaningful control/chart contrast and 44px touch targets. Respect browser zoom.
- Keep menus and controls brief and responsive; avoid decorative entrance effects.
  Honor reduced motion, and keep correctness independent of animation completion.
- Show fresh-request progress and actionable errors. Announce successful saves or
  refreshes only after completion; background polling stays quiet. Keep performance
  measurements honest about missing data and uncertainty, and show preload coverage
  across the available workspace width.

Keep upload byte verification, stable operation IDs and atomic folder preparation
intact. The interaction and accessibility contracts below cover individual flows.

<details>
<summary>Media compatibility and redistribution</summary>

Movi and PDF.js install from modified npm archives published as pre-release
GitHub release assets; [`website/vendor/`](../website/vendor/README.md) keeps
their manifest and publishing steps. The lockfile records archive
integrity; normal installs, development and builds do not rewrite dependencies.
New upstream releases cannot silently replace these viewer packages. Upgrades
are deliberate: review the upstream source, update the recipes, regenerate with
`scripts/vendor_viewers.py` and run the focused checks. Other dependencies still
come from the locked npm installation; this is not a fully offline build.

[MovTextRenderer.ts](../website/src/features/previews/video/MovTextRenderer.ts) renders MP4 mov_text/tx3g
through the public subtitle extension as inert text: strict UTF-8/BOM UTF-16,
no style/link boxes. Bounds are 128 KiB packets, 16 Ki-character cues, 4096 cues /
2 Mi characters queued, eight visible overlaps. Seeking/track changes clear cues;
Off/source cleanup removes owned DOM/styles. Test visible English/Hindi,
HTML-looking text, seeking/Off and original bytes; MKV/SRT is a separate regression.

[MoviPlayerAdapter.ts](../website/src/features/previews/video/MoviPlayerAdapter.ts) adapts Movi 0.4.1 private
`addStyles` for local fonts and CSP. Upgrades must recheck APIs/styles using the
real WASM fixture, EAC3 output/track changes, subtitles, seek/close and external-
request/CSP checks. Inspect worker diagnostics as well as document CSP events.
Keep controls reachable during startup/buffering; source coverage does not prove
decoder readiness. Clean listeners/timers and test delayed media/reduced motion.
Wait copy follows actual engine phases. Retry is immediate for an explicit error,
or offered after 15 seconds without byte/playback progress or a 60-second
unresolved phase wait. Source and seek changes reset the wait tracking. Preserve
the fallback for decode-bound waits even while bytes arrive.

Preserve full [third-party notices](../website/public/third-party/README.txt),
including React/Scheduler/Lucide/Feather attribution and viewer/codec/font licenses.
The source/relink archive, a release asset beside the Movi package, includes
FFmpeg/dav1d, application C/C++ and published
static archives. Notices record upstream's stale version label, binary/header
recipe evidence and reproduction limits; TGDrive has not independently rebuilt
the published decoder WASM.

Movi revision `0.4.1-tgdrive.3` composes the source-window recipe with
`movi-player-hardening.js`, `movi-player-decoding.js` and
`movi-player-preview-cache.js`; the vendor manifest
records every recipe file's hash. Its focused Node checks exercise actual
patched methods, including hostile track metadata, listener/observer ownership,
cancelled thumbnail waits, audio-only readiness, software EOF/backward seeks and
decoded/paused-packet memory admission. EOF draining uses the existing WASM ABI;
it does not establish an independent decoder rebuild.

The build takes the player's preview decoder out again
(`website/scripts/movi-player-storyboards.ts`), together with the byte cache of
`movi-player-preview-cache.js`: TGDrive shows stored Storyboards instead. The
recipe file stays because it describes the installed package.

The duration-rescan correction is an additional single-pass in-memory Vite
transform of the pinned ESM slim entry (`website/scripts/movi-player-build.ts`),
shared by development and production builds. It applies `patchDurationRescan`,
`patchMoviSeeking`, and `patchPresentationClock` directly with exact
version/source guards instead of a `patchMoviSource` round-trip. The same step
leaves the unused Shaka Player and dash.js code out (`dropStreamLibraries`). Normal
commands do not rewrite `node_modules` or change the published viewer archive.
`movi-player-build.test.ts` runs the build transform on the pinned entry, verifies
that changed inputs are rejected, and exercises seek and decoded-picture
behavior from the resulting code. It also runs `videoOpening.ts`, which hands the
early first range to the player, on that code. The same build overlay gives the foreground
renderer a timer when browser animation callbacks stall.
`movi-presentation-clock.test.ts` covers the timer, native callback recovery,
and cancellation without rewriting the installed package.
HTTP(S), including loopback, uses network duration-scan limits; active secondary
scan sources belong to preview teardown. Keep callback lifetime/generation checks
and held-read cleanup when changing the recipe. The installed `tgdrive.3`
manifest identifies the input artifact, not a newly published patched package.

`test_browser_player_hardening.py` covers real AAC-only MP4 playback/seeking,
malicious MKV metadata and repeated playing-close cleanup. The preview tests in
`test_browser_player_previews.py` check the stored pictures on the seek bar and
chapter cards, videos without a sheet, one request per opening, and that no video
is read or decoded for a picture. Keep the existing keyboard/mobile/fullscreen
chapter regression.

</details>

### Shared-links interface

<details>
<summary>Link identity, exposure indicators and URL recovery</summary>

Key per-link state by share ID, even when links target one item. Expired links
never produce sharing indicators; public browsers never fetch owner share data.
Keep indicators visible beside truncated names. Unreconstructable URLs offer
**New Link**, never silent rotation. Refresh indicators after the share dialog closes.
Ordinary file shares use the token-authorized `/embed` viewer and the same URL
for an iframe; only folders need a separate embed control. Preserve older raw
`/file` URLs and explicit attachment downloads in both share constructors.

</details>

### UI Capitalization

Title-case fixed labels/actions; sentence-case explanatory text. Display user
filenames verbatim, without text transforms. Use **My Files** for TGDrive's root
navigation label.

### Quiet Overlays and Touch Controls

<details>
<summary>Shell, listing and transfer behavior</summary>

- Desktop transfer popups show unfinished browser-initiated work, disappear five
  seconds after completion and never open from history alone. Management pages
  omit them. Phones use a reserved bottom status row opening Transfers.
- Mobile has a top navigation/brand/New/appearance bar and independently scrolling
  workspace. The full-height drawer has one scroller. Hide New outside My Files
  and during dialogs; selection must not shift the list vertically.
- Mouse opens by double-click; touch/Enter opens once. Select explicitly enables
  selection and retains file icons. Small-screen actions have 44 px hit areas.
- File rows keep every control in the Tab order. Arrow keys, Space, F2, Delete
  and typing a name are shortcuts in `useFileListKeys.ts`. After a focused row
  leaves the list, focus moves to the row that took its place.
- Keep recent listings in `listingCache.ts` and clear them on every change,
  sign-out and refused share. Show only the destination's own remembered rows,
  then check them. A prefetch reads owner folders and Recent, one at a time.
- Only the server's own answer signs the owner out. An unreachable server shows
  a message and a retry, and one `connection-lost` line while files are open.
- Load pages, dialogs and players with `lazyPage` and fetch the usual ones in
  idle time. Their stylesheets stay in `app/entryStyles.ts`, because loading
  them later changes the cascade. Add a Mantine component's stylesheet there
  when you first use it; a test reports a missing one.
- Wrap a part of the page that can fail on its own in `shared/ErrorBoundary`.
- Components that show transfer progress subscribe to `transfers` themselves.
  The shell reads `transferSummary.ts`, so progress does not re-render the page.
- Background listing refresh preserves rows, scroll, pagination and selections.
  Failures retain the last listing and show errors. Placeholders belong to new
  listings. After a change to Starred or Trash, keep the existing rows visible
  while requesting a fresh first page.
- Gate rows, actions, errors and counts by listing identity immediately when
  navigating; animation delays must not leave stale actions enabled. Recent uses
  100 rows initially and on continuation, canonical Files preview URLs and Back
  to Recent. Failed pages retain Try Again and Previous Page controls.
- Restore drawer focus to its actual opener, or to the main region after
  navigation. Keep the unavailable reset entry disabled without
  collecting a password/confirmation or expecting a successful reload.
- Build batches before assigning sections/filters; retain every child and its
  status. Running precedes queued; terminal outcomes share Finished with All,
  Successful, Failed and Cancelled filters and server-authoritative pagination.
- Batch disclosure is one stable button without navigation; Show Folder is a
  separate completed action. Expanded children omit repeated locations/dates.
  Retain disclosure state across category changes. Show device progress while any
  local upload still needs the browser, then switch to Telegram progress after
  every remaining file has an accepted server job. Follow the
  [upload display rules](guides/transfers.md#what-upload-progress-means); never invent queued timers/ETAs.
  The transfer store changes its items in place, so `rowVersion` in
  `TransferRow.tsx` decides whether a row is drawn again; add anything new that
  a row reads from outside its item.
- Folder confirmation shows selection/count/size/destination/actions. Show skipped
  files only when present. Move conflicts use explicit themed choices.

</details>

### UI Audit Contracts

Use this checklist when changing dialogs, navigation, selection or transfer controls.

- [ ] Navigation traps focus, makes covered content inert, restores focus on close
  and closes on desktop resize. Selection exposes mixed state and visible icons.
- [ ] Icons have accessible names; filters meet contrast. Reduced motion retains
  loading text without spinner rotation.
- [ ] Pagination returns to the top; reveal navigation still focuses the item.
  Move dialogs have bounded scrolling; disable Move Here for unchanged destinations.
- [ ] Failed loads offer Try Again instead of empty states; revocation errors stay
  inside confirmation. Cancel All requires confirmation.
- [ ] Drops require a visible My Files destination. Folder drops request Upload Folder,
  never silently flatten. Use isolated browser fixtures for destructive checks.

## Source releases

Follow [release verification](release.md) to download, extract and verify
GitHub's source archive for the release tag. GitHub creates the archive from
the committed tree. Keep credentials, runtime state and private fixtures out of
Git. CI checks the locked install, build, tests and relative guide links in a
clean extraction.

<details>
<summary>Container checks</summary>

Run these commands from the extracted archive or a clean checkout of the same
tag.

```bash
docker buildx build --platform linux/amd64 --load -t tgdrive:release-candidate .
bash scripts/smoke-container.sh tgdrive:release-candidate linux/amd64
docker buildx build --platform linux/arm64 --load -t tgdrive:release-candidate-arm64 .
bash scripts/smoke-container.sh tgdrive:release-candidate-arm64 linux/arm64
```

ARM64 execution needs compatible hardware or QEMU/binfmt. The smoke check runs
the image's default command with synthetic configuration and a fake service
runtime in a container with networking disabled. It checks Docker health,
requests the bundled app and player assets over loopback, imports runtime
dependencies, and runs the required executables. CI also verifies that the
same check rejects an image with an empty frontend entry point. Test full
startup with MongoDB and Telegram using the
[fresh-install smoke checks](release.md#fresh-install-smoke-checks).

</details>

## Documentation maintenance

Follow the [documentation rules](../CONTRIBUTING.md#documentation). Update each
guide's **Contents** links when adding, renaming or moving sections.

<a name="agent-skills"></a>

[Agent skill setup](agent/README.md#skills)
