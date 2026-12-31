# Develop TGDrive

[Docs home](README.md) · [Architecture](architecture.md) · [Verify a change](verify.md) · [Contributing](../CONTRIBUTING.md)

Set up the code, run it without a Telegram account, and choose the checks for your change. You
need Docker with Compose 2.24 or newer, [uv](https://docs.astral.sh/uv/getting-started/installation/)
(it installs Python) and Node 24.22 or newer, below 25. On Windows, use WSL Ubuntu and keep the
checkout in its Linux filesystem. Branch from `dev`.

**On this page**

- [Install the development environment](#install-the-development-environment)
- [Preview with sample content](#preview-with-sample-content)
- [Run while editing](#run-while-editing)
- [Validation commands](#validation-commands)
  - [Tests for risky areas](#tests-for-risky-areas)
  - [Live Telegram testing](#live-telegram-testing)
- [CI checks](#ci-checks)
  - [When GitHub checks run](#when-github-checks-run)
  - [Deployment images need passing CI](#deployment-images-need-passing-ci)
- [Version baseline and dependency policy](#version-baseline-and-dependency-policy)
- [Code conventions](#code-conventions)
- [Repository map and test map](#repository-map-and-test-map)
- [Frontend contracts](#frontend-contracts)
  - [Patched video and PDF packages](#patched-video-and-pdf-packages)
  - [UI Audit Contracts](#ui-audit-contracts)
- [Run your own build](#run-your-own-build)
- [Source releases](#source-releases)

## Install the development environment

```bash
uv sync --frozen --all-groups
npm ci --prefix website
npm run build --prefix website
```

- **`No interpreter found for Python 3.14…`** means that your uv is older than the
  [version used here](#version-baseline-and-dependency-policy). Update it with `uv self update`.
- Outside Docker, torrents need `aria2c`, and PDF passwords need `qpdf` and `prlimit`. Previews need
  FFmpeg and Poppler. On Ubuntu: `aria2 qpdf util-linux ffmpeg poppler-utils`.
- In VS Code, choose the interpreter `.venv/bin/python`. Pyright reads its settings from
  `pyproject.toml`.

## Preview with sample content

This is the quickest way to see a change. It needs no Telegram, no MongoDB and no `.env`:

```bash
npm run build --prefix website
TGDRIVE_UI_SHOWCASE=1 uv run --frozen --group e2e python -m uvicorn \
  tests.support.browser_transfer_app:app --host 127.0.0.1 --port 18767
```

Open [localhost:18767](http://localhost:18767/) and sign in with `offline browser test password`. A
restart resets all samples. **Never put this server on the internet:** its `/__test__` addresses are
open to everyone.

## Run while editing

> [!IMPORTANT]
> Use a test drive with its own database, channel and bot. Two programs can't open one drive, so stop
> the other TGDrive first. Don't add `--reload`: each saved file would interrupt uploads.

With a private `.env`:

```bash
COOKIE_SECURE=false uv run --frozen python -m uvicorn tgdrive.web.app:create_app --factory \
  --host 127.0.0.1 --port 8000 --workers 1 \
  --timeout-graceful-shutdown 10 --no-access-log
```

In a second terminal, `npm run dev --prefix website`. Open the address that Vite prints, usually port
5173. It sends API and media requests to port 8000.

## Validation commands

```bash
bash scripts/check.sh fast      # Ruff, Pyright on uncommitted files, oxlint, tsc, Prettier
bash scripts/check.sh backend   # Ruff, full Pyright, pytest
bash scripts/check.sh frontend  # Prettier, oxlint, tsc, viewer checks, Vitest, build
bash scripts/check.sh full      # Everything that runs offline
```

One test: `uv run --frozen python -m pytest -q --tb=short <path>`, or
`npx --prefix website vitest run <path>`.

Run `fast` while you edit and `full` once before the pull request. What is easy to miss:

- **`fast` ignores committed Python files.** Give it the names, or run
  `uv run --frozen --all-groups pyright <files>`.
- **Without Docker, `full` skips the MongoDB tests** and says so at the end. The other tests use a
  stand-in that does not show how the real database behaves.
- **`full` leaves out Chromium, `pip-audit`, `npm audit` and the media tests in the image.** CI runs
  them.
- **A full or shared `/tmp` makes recovery tests fail**, because they check for free space. On WSL,
  look with `findmnt -T /tmp`; if it is in memory, set `TMPDIR` to a folder on the Linux disk.
- **Backend coverage must stay at 80 % or more.**

| Your change | Also run |
| --- | --- |
| Saved data, queries, restore | The [MongoDB tests](#opt-in-mongodb-replica-set-tests), and [Change stored data](agent/README.md#change-stored-data) |
| Uploads, imports, playback, recovery | Success, retry, cancel, restart, and loss of the database ownership |
| Interface | The [Chromium tests](../tests/AGENTS.md#browser-tests) of that area |
| Video player or PDF reader package | `npm run test:viewers --prefix website` |
| Packages | The audits below |
| Release | The [release checks](release.md) |

<a id="opt-in-mongodb-replica-set-tests"></a>

**MongoDB tests.** The harness starts a MongoDB in Docker, sets `TGDRIVE_MONGO_TESTS=1` and
`TGDRIVE_TEST_MONGODB_URI`, and removes everything afterwards:

```bash
bash scripts/with-test-mongo.sh uv run --frozen --all-groups python -m pytest -q \
  tests/storage/test_mongodb.py
```

To use your own replica set, set both variables. The tests create and delete databases named
`tgdrive_test_…`. `tests/web/test_latency_budget.py` limits the database commands of each request:
lower a limit when you save a command.

**Coverage and audits**, as in CI:

```bash
bash scripts/with-test-mongo.sh uv run --frozen --all-groups python -m pytest \
  --cov=tgdrive --cov-report=term-missing
uv run --frozen --all-groups bandit -c pyproject.toml -r tgdrive
uv run --frozen --all-groups pip-audit --strict
npm audit --prefix website --audit-level=high
docker compose --env-file .env.example config --no-env-resolution --quiet
```

`pip-audit` checks all groups, also the development tools. For only what the container installs:

```bash
(
  audit_requirements=$(mktemp) || exit 1
  trap 'rm -f -- "$audit_requirements"' EXIT
  uv export --frozen --no-dev --no-emit-project --quiet -o "$audit_requirements" &&
    uv run --frozen --all-groups pip-audit --strict --disable-pip --require-hashes \
      --requirement "$audit_requirements"
)
```

**Chromium tests** run the real pages against a stand-in for Telegram and MongoDB.
[Setup and commands](../tests/AGENTS.md#browser-tests). Two profiles exist:

```bash
# Fast: every pull request and push to dev
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest -m 'e2e and browser_fast' tests/browser/
# Full: before a release
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest -m e2e tests/browser/
```

They do not prove real Telegram speed, Safari, a real phone, or hardware video decoding.

### Tests for risky areas

Python paths start in `tests/`. For the matching Chromium files, use
[`scripts/browser-workflow-tests.sh`](../scripts/browser-workflow-tests.sh), which CI uses too.

| Area | Tests |
| --- | --- |
| Uploads and their recovery | `transfers/test_upload_*.py`, `transfers/test_staging_admission.py`, `browser/test_browser_transfer_recovery.py` |
| URL imports | `transfers/test_remote*.py`, `transfers/test_transfers.py`, `observability/test_transfer_metrics.py` |
| Torrents | `transfers/test_torrent*.py`, `web/test_torrent_imports.py`, `transfers/test_transfer_history.py`, `browser/test_browser_torrent_import.py` |
| ZIP creation and extraction | `transfers/test_archives.py`, `transfers/test_archive_formats.py`, `web/test_archives.py`, `browser/test_browser_archives.py` |
| Open one file in an archive, hostile archives | `media/test_archive_entry.py`, `media/test_archive_headers.py`, `web/test_archive_entry.py`, `browser/test_browser_zip_preview.py` |
| Downloads, ranges and queues | `media/test_media_*.py`, `media/test_file_*.py`, `media/test_stream_delivery.py`, `media/test_multipart_streaming.py`, `web/test_app.py` |
| Thumbnails | `media/test_thumbnail*.py`, `media/test_generated_thumbnails.py`, `media/test_multipart_previews.py`, `browser/test_browser_thumbnail_rebuild.py` |
| Continue watching, listening and reading | `storage/test_reader_progress.py`, `web/test_reader_progress.py`, `browser/test_browser_player_resume.py`, `browser/test_browser_pdf_resume.py`, `ReaderProgress.test.ts` |
| Video player | `browser/test_browser_player_*.py`, `MoviPlayerAdapter.test.ts` |
| PDF reader | `browser/test_browser_pdf_*.py`, `website/src/features/previews/pdf/*.test.ts` |
| Browsing and polling | `browser/test_browser_navigation_requests.py`, `browser/test_browser_file_views.py`, `statusPolling.test.ts`, `jobPolling.test.ts` |
| Image zoom, next file, code colours | `browser/test_browser_viewer_navigation.py`, `website/src/features/previews/{imageZoom,previewSiblings,highlight}.test.*` |

**First load of the website.** Compare production builds on the same server and network, each run in a
fresh signed-in profile without cache. Record the decoded JavaScript bytes and the time until My Files
shows its list, and report the median.

### Live Telegram testing

Only with a test channel and test accounts, and with the owner's permission to send and delete
messages. Compare the checksum of a downloaded file with the original. Never commit credentials or
traces.

## CI checks

### When GitHub checks run

**A push that changes only Markdown, `docs/` or `LICENSE` runs no checks.** Run the
[docs checks](verify.md#check-docs-and-media) yourself. A pull request always runs them.

| Trigger | What runs ([CI workflow](../.github/workflows/ci.yml)) |
| --- | --- |
| Push to `main` | Core checks: `Quality and security`, `Frontend behavior`, `Backend tests` with MongoDB in four parts and their coverage together, `Native media tests` |
| Push to `dev`, pull request | Core checks, the fast Chromium profile, and the Chromium tests of the changed files |
| Pull request to `main`, or one that changes the container | Also `Container build (amd64)`: builds and starts the image, and writes to the MongoDB of `compose.mongodb.yaml` |
| Tag `v…` | Core checks, full Chromium, and a build and test of GitHub's source archive |
| **Actions → CI → Run workflow** | Core checks and the suite that you choose |
| Every Monday | The [weekly audit](#weekly-audit) |

| Suite | Adds |
| --- | --- |
| `core` | Nothing |
| `browser` | Full Chromium, in six parts |
| `container` | AMD64 and ARM64 images with a start check |
| `release`, `all` | Both, and the source archive |

- **GitHub blocks a merge into `main`** until the core checks, `Chromium end-to-end` and `Container build`
  passed. Rules name these jobs, so rename one only together with its rule. Nothing blocks `dev`.
- After a change in shared frontend code, choose `browser`: the focused selection can miss a page.
- `Native media tests` run in the `system` stage of the Dockerfile, with the FFmpeg that TGDrive ships.
- GitHub keeps screenshots and traces for 14 days.
  [Read a failure](agent/testing.md#read-a-ci-failure)

### Deployment images need passing CI

**Build deployment image** builds the current commit of `dev` for AMD64 and ARM64, and can redeploy
Coolify. It waits up to an hour for CI and stops if CI failed. After a push with only documentation,
start the CI workflow on `dev` first. In an emergency, an option skips the check, and the run summary
says so.

### Weekly audit

The [weekly audit](../.github/workflows/weekly-audit.yml) checks the locked packages of `dev` and of the
latest release, and missing Debian updates in the published images. It opens an issue, or comments on
the open one. For a Debian update, build a new image. GitHub runs scheduled workflows from
the default branch, which is `dev`.

### Debian updates in the image

Images from GitHub Actions contain Debian updates that are at most a week old. A local build reuses its
cached layer until you pass a new value:

```bash
docker compose -f compose.yaml -f compose.override.yaml -f compose.source.yaml \
  build --pull --build-arg APT_REFRESH="$(date +%s)" app
```

The image leaves out Mesa's graphics drivers (190 MB), which FFmpeg needs only to open a window.

## Version baseline and dependency policy

| Tool/runtime | Baseline |
| --- | --- |
| App Python | 3.14.11 |
| uv | 0.13.4 |
| Frontend Node | 24.24.0 LTS |
| Container targets | Linux AMD64/ARM64 |

Everything else is in the lockfiles. Always install with `--frozen` or `npm ci`.

| To change | Update together |
| --- | --- |
| Python | `.python-version`, the ignored `python` versions in `.github/dependabot.yml`, the table above. Then `uv lock`. Keep the range in `requires-python`: Dependabot runs a newer 3.14. For Python 3.15, also the range, and the image tag and library path in `Dockerfile` |
| Node | `.nvmrc`, `node-version` in the workflows, the table above. For Node 25, also the image tag in `Dockerfile`, `engines` and `@types/node` in `website/package.json`, and the limits in `dependabot.yml` |
| uv | `UV_VERSION` in the workflows, the table above. Dependabot does not see it |

The image is not pinned: each build takes the newest Node 24, Python 3.14 and uv, so it can be newer
than this table. `tests/core/test_release_version.py` compares the Python and Node places.

**Dependabot** opens pull requests to `dev` on Mondays, at most two for each of uv, npm, Docker and
GitHub Actions. Small updates come as one group. GitHub reads its settings from the default branch, which is
`dev`, and [security updates](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-options-reference#target-branch)
go there too.

## Code conventions

Ruff, Pyright, Oxlint and Prettier check the style: Python with 88 columns, TypeScript with 80, four
spaces everywhere. `npm run format --prefix website` formats the frontend.

- **Look for an existing helper first**, and read who calls it. A helper that is used once stays next to
  its caller.
- One module, one job, and a name that says it. Import from the module that owns the code: no
  forwarding modules, no barrel files.
- Put units into names: `timeout_seconds`, `limit_bytes`. Type what other modules use; no `Any` and no
  casts to silence the checker.
- Guard clauses instead of deep nesting. A comment gives the reason, not the steps.
- Catch only errors that you can handle. **Never swallow a cancellation, and never change the order in
  which a transfer or recovery saves its state** ([why](architecture.md#transfer-pipeline)).
- A component lives with its feature. `shared/` must not import from `app/`.

## Repository map and test map

| Location | What is there |
| --- | --- |
| `tgdrive/` | Backend, one package for each area: [backend map](architecture.md#components) |
| `tgdrive/web/app.py` | `create_app`, the start of the web application. `tgdrive/server.py` starts it in the container |
| `website/src/app/` | Frame of the website, sign-in, navigation |
| `website/src/features/` | Files, shares, transfers, previews, settings, performance, backup, logs |
| `website/src/shared/` | API client, types, common controls, theme |
| `website/public/`, `website/vendor/` | Fonts, brand files, licenses; [patched packages](../website/vendor/README.md) |
| `scripts/` | Check runner, test database, container and release checks, brand images |
| `scripts/benchmark/` | [Benchmark suite](benchmarks/README.md) |
| `docs/` | These pages. [Rules](../CONTRIBUTING.md#documentation) · [Pictures](assets/README.md) |
| `data/`, `cache/`, `output/` | Your local drive and captures, ignored by Git |

Styles and `*.test.ts` files stay beside their module. Keep a lazy import that breaks an import cycle.

| Area | Python tests |
| --- | --- |
| Start, configuration, sizes, packaging, docs | `tests/core/` |
| HTTP routes, sign-in, sharing, demo, WebDAV | `tests/web/` |
| Catalog and MongoDB | `tests/storage/` |
| Accounts, Main Bot, bot imports, Premium sign-in | `tests/telegram/` |
| Uploads, imports, archives, jobs | `tests/transfers/` |
| Streaming, cache, previews, thumbnails | `tests/media/` |
| Backups and restore | `tests/recovery/` |
| Backup channel and its activation | `tests/replication/` |
| Performance values, logs, history | `tests/observability/` |
| Speed check, benchmark | `tests/speedcheck/`, `tests/benchmark/` |
| Chromium | `tests/browser/` |
| Shared fixtures and samples | `tests/support/`, `tests/fixtures/` |

## Frontend contracts

| Concern | Where |
| --- | --- |
| Colours, type, layout | [style.css](../website/src/app/style.css) |
| Control styles | [design-system.css](../website/src/shared/design-system.css) |
| Mantine defaults | [DesignSystem.tsx](../website/src/shared/DesignSystem.tsx) |
| Light and dark | [theme.ts](../website/src/shared/theme.ts) |
| Logo | [SVG masters](../website/public/static/brand/) and `BrandLogo`. Make the PNGs with `uv run --frozen --group e2e scripts/brand-assets.py` |

**Look and words**

- Use the colour tokens, the bundled fonts and Lucide icons. The blue of the logo is not the blue of
  buttons. Numbers that change use tabular numerals.
- Contrast at least 4.5:1 for text and 3:1 for controls and charts. Touch targets of 44 px. Respect
  zoom and reduced motion: nothing may depend on the end of an animation.
- Title Case for buttons and labels, sentence case for explanations. Show file names exactly as they
  are. The top folder is **My Files**.
- Say that something is saved only after the server confirmed it. Background checks stay silent. Show
  missing measurements as missing.

**Shell and loading**

- Keep all styles in bundled CSS files: the Content Security Policy blocks inline scripts.
- Load pages, dialogs and players with `lazyPage`. Their stylesheets stay in `app/entryStyles.ts`,
  because a stylesheet that loads later changes the cascade. Add the stylesheet of a Mantine component
  there when you first use it; a test reports a missing one.
- Put a part that can fail alone into `shared/ErrorBoundary`.
- **Only an answer of the server signs the owner out.** If it can't be reached, show a message and a
  retry, and keep the files on screen.
- On phones, **New** appears only in My Files and not while a dialog is open. Selecting must not move
  the list. The drawer returns the focus to the button that opened it.

**Lists**

- A double-click opens with the mouse; a tap or Enter opens at once.
- Every control of a row stays in the Tab order. Arrow keys, Space, F2, Delete and typing a name are
  shortcuts in `useFileListKeys.ts`. When the focused row disappears, focus the row that took its place.
- A background refresh keeps rows, scroll position, page and selection. If it fails, the old list stays
  and an error appears. Skeletons are only for a list that was never shown.
- After a click on another folder, disable the old rows and actions at once. An animation must not leave
  them active.
- `listingCache.ts` holds recent lists. Clear it after every change, on sign-out and when a share is
  refused.

**Transfers**

- The small panel on the desktop shows only unfinished work that this browser started, and closes five
  seconds after the end. It never opens for history alone.
- Build the groups first, then the filters. A group keeps all its files and their states.
- While any file still has to leave the device, show the device progress of all. Then show the progress
  to Telegram ([rules](guides/transfers.md#what-upload-progress-means)). Never invent a remaining time.
- The store changes its items in place. `rowVersion` in `TransferRow.tsx` decides if a row is drawn
  again, so add what a row reads from elsewhere. The shell reads `transferSummary.ts`, so that progress
  does not draw the whole page again.
- The confirmation of a folder upload shows count, size and destination, and skipped files only if there
  are any.

**Shared links**

- The key of a link is its share ID: two links can lead to the same item. Expired links show no
  "Shared" mark. Pages for visitors never ask for the owner's share data.
- If an address can't be shown again, offer **New Link**. Never replace a link silently.
- The link of a file also works in an iframe. Only a folder needs its own **Embed Link**. Old `/file`
  addresses and explicit downloads must keep working.

### Patched video and PDF packages

`movi-player` and `pdfjs-dist` are changed packages. [Which files, and how to update
them](../website/vendor/README.md). **Never edit `node_modules`.** A new upstream version can't replace
them by itself. For PDF.js, also read [the PDF rules](architecture.md#pdf-and-zip-preview-internals).

**The build changes the player a second time**, in memory:
[`movi-player-build.ts`](../website/scripts/movi-player-build.ts) adds the duration, seek and clock
corrections, takes out Shaka Player, dash.js and the preview decoder (Storyboards replace it), and stops
if the package is not the expected one. So the installed package is not what the browser gets.
`movi-player-build.test.ts` and `movi-presentation-clock.test.ts` test the result.

When you change or update the player, check:

- [`MoviPlayerAdapter.ts`](../website/src/features/previews/video/MoviPlayerAdapter.ts) replaces the
  private method `addStyles` for our fonts and the security policy. Test a real file with subtitles,
  E-AC-3 sound, a change of the track, a seek and a close, and look for blocked requests, also from
  workers.
- **Closing must end everything:** listeners, timers, held reads and the second source that scans for
  the duration.
- Controls work while the video loads. Retry appears at once after an error, otherwise after 15 seconds
  without new bytes or pictures, or 60 seconds in one phase. A seek or a new source starts the count
  again.
- [`MovTextRenderer.ts`](../website/src/features/previews/video/MovTextRenderer.ts) shows subtitles in MP4
  as plain text. Limits: 128 KiB a packet, 16 Ki characters a cue, 4,096 cues and 2 Mi characters
  waiting, eight at once. Test English, Hindi, text that looks like HTML, a seek and Off.
- A browser that plays HEVC by itself does not prove that this player can. Test on the real device.
- Keep [all licenses](../website/public/third-party/README.txt) and the source archive of the decoder.

### UI Audit Contracts

Go through this list after a change to dialogs, navigation, selection or transfer controls:

- [ ] The open navigation keeps the focus inside, makes the page behind it inert, gives the focus back
  and closes when the window becomes wide.
- [ ] **Select all** shows a mixed state, and icons stay visible while selecting.
- [ ] Every icon button has a name. With reduced motion, loading shows text without a spinning icon.
- [ ] A new page of a list starts at the top. A link to one item focuses that item.
- [ ] **Move Here** is disabled for the current folder, and a long folder list scrolls inside the dialog.
- [ ] A failed load shows **Try Again** and not an empty list. An error of a revocation stays in its
  dialog. **Cancel All** asks first.
- [ ] Files can be dropped only on My Files. A dropped folder is never flattened silently.

## Run your own build

Follow [the installation](setup.md) in your checkout instead of the downloaded folder.
`docker compose up -d --build` builds the files as they are, with your changes, if `COMPOSE_FILE` in
`.env` contains `compose.source.yaml`.

**For a test drive next to your real one,** use another folder. Its `.env` needs another channel, bot,
`PORT` and database, and the line `COMPOSE_PROJECT_NAME=tgdrive-test`, so that Docker keeps the data of
the two drives apart. Check with `docker compose ls` before you delete anything.

### Build on one machine and run on another

Choose the platform of the server, `linux/amd64` or `linux/arm64`, and a new tag for each
build, so that you can go back:

~~~bash
docker login registry.example.com
docker buildx build --platform linux/amd64 \
  --tag registry.example.com/myteam/tgdrive:custom-1 --push .
~~~

On the server, set `TGDRIVE_IMAGE=registry.example.com/myteam/tgdrive:custom-1` and start it
like a [ready-made image](setup-server.md#use-a-ready-made-image). A private image also needs
`docker login` on the server. To go back, set the previous tag and start again.

### Build your own image with GitHub Actions

Use a separate test application in Coolify with its own database, channel and volumes.

1. Fork TGDrive. In GitHub, open **Actions → Build deployment image → Run workflow** and
   select **dev**. It waits for [passing CI](#deployment-images-need-passing-ci)
   on the same commit. It publishes the tag `:dev`, and records the exact commit tag and digest.
2. Set the package to **Public**, or sign in to the registry on the server.
3. Set `TGDRIVE_IMAGE=ghcr.io/<owner>/<repo>-deployment:dev` in Coolify, turn off
   **Auto Deploy**, and choose **Redeploy** after each build.

To deploy from the same run, create a GitHub environment `tgdrive-dev`, limited to the dev
branch. Save Coolify's deploy hook as `COOLIFY_DEV_DEPLOY_WEBHOOK` and a deploy-only API
token as `COOLIFY_DEV_API_TOKEN`. Then select **Redeploy the dev application in Coolify
after publishing**.
[Coolify deploy webhooks](https://coolify.io/docs/core/automation/deploy-webhooks)

## Source releases

GitHub makes the source archive from the tag. [Release steps](release.md)

To check an image yourself, from the extracted archive or a clean checkout of the tag:

```bash
docker buildx build --platform linux/amd64 --load -t tgdrive:release-candidate .
bash scripts/smoke-container.sh tgdrive:release-candidate linux/amd64
docker buildx build --platform linux/arm64 --load -t tgdrive:release-candidate-arm64 .
bash scripts/smoke-container.sh tgdrive:release-candidate-arm64 linux/arm64
```

ARM64 needs such a machine or QEMU. The check starts the image without a network and with made-up
settings: health, pages, player files, Python packages and tools. It does not test MongoDB or Telegram;
for these, use the [fresh-install checks](release.md#fresh-install-smoke-checks).

<a name="documentation-maintenance"></a>
<a name="agent-skills"></a>

Documentation: [rules](../CONTRIBUTING.md#documentation). Agents: [skills](agent/README.md#skills).
