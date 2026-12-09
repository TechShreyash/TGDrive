# Verify a change

[Docs home](README.md) · [Development setup](development.md#install-the-development-environment) · [Release verification](release.md)

Run checks for the behavior your change affects, then record the results in
the pull request. Use a disposable drive or test fixture for product checks.

## Choose the checks

| Changed | Run |
| --- | --- |
| Backend or HTTP API | Choose the [focused Python checks](development.md#validation-commands). For persistence changes, include the [isolated MongoDB tests](development.md#opt-in-mongodb-replica-set-tests). |
| Website | Run [frontend checks and the build](development.md#validation-commands), then exercise the changed behavior in [Chromium](development.md#validation-commands). |
| Transfers, playback, or recovery | Exercise the changed success and failure paths. Use relevant [browser and backend tests](development.md#validation-commands) for retry, interruption, and confirmation. |
| Docs or media | Run the docs check below. Follow the changed steps and inspect the rendered pages and captures. |
| Release artifacts | Follow the [release verification checklist](release.md) for the exact candidate. |

## Run a batch

- Assign one agent to merge and push to `dev`. Implementation can run in
  parallel in separate worktrees.
- Run one heavy verification job at a time on the Azure test server. Queue
  Chromium, full backend suites, and container builds separately.
- Before hosted testing, confirm the test URL, deployed commit, and scope of
  disposable data with the maintainer. On the test host, check the running
  image tag with `docker ps --format '{{.Names}} {{.Image}}'`. Obtain credentials
  through the maintainer's private channel.
- Use a uniquely named folder for upload, download, Trash, and restore checks.
  Remove only the test catalog entries you created. Use an isolated deployment
  and disposable data for restart and Channel Backup recovery rehearsals.

## Before pushing a merged batch

If the batch changed Python code or Python tests, including fixtures, the agent
responsible for merging runs the CI typecheck from the merged candidate before
pushing it to `dev`.

~~~bash
uv run --frozen --all-groups --python 3.14.8 pyright
~~~

## Check docs and media

1. From the repository root, run the shipped-guide link check.

   ~~~bash
   uv run --frozen python -m pytest -q tests/core/test_release_guide_links.py
   ~~~

   The checks should pass for relative links, image references, and retained
   anchors. Run them again from a clean source extraction when verifying a release.
2. Follow each changed command or example against the revision it describes.
   Confirm the result the guide says to expect. Use a disposable deployment for
   examples that write data.
3. Review GitHub-rendered Markdown at narrow and wide widths. Follow the
   changed path from the reader's entry point and check the labels and captions
   against the current interface. Follow the [media capture guide](assets/README.md)
   when replacing screenshots.

Before release, walk four paths from the README: try the demo, install and
upload a file, upgrade or recover a drive, and verify a contribution. Review
final screenshots alongside the matching release interface.

## Report the results

In the pull request, list the commands and reader paths you checked. State the
revision and environment when they affect the result. Identify checks still
pending and who owns them. For v2.3, each release category records its live
product checks in its tracker. Keep private logs, file names, and credentials
out of public evidence.
