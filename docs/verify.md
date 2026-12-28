# Verify a change

[Docs home](README.md) · [Development setup](development.md#install-the-development-environment) · [Release verification](release.md)

Run checks for the behavior your change affects, then record the results in
the pull request. Use a disposable drive or test fixture for product checks.
For agent/hosted batch checks, see the [agent testing guide](agent/testing.md).

## Choose the checks

Start with the unified runner for fast feedback (`bash scripts/check.sh fast`)
or full offline parity (`bash scripts/check.sh full`), then add domain-specific
suites from the canonical matrix in
[validation commands](development.md#validation-commands). For docs or release
artifacts, follow [Check docs and media](#check-docs-and-media) or
[release verification](release.md).

## Check docs and media

1. From the repository root, run the checks for guide links, settings, routes and agent guides.

   ~~~bash
   uv run --frozen python -m pytest -q \
     tests/core/test_release_guide_links.py tests/core/test_reference_docs.py \
     tests/core/test_agent_setup_guards.py
   ~~~

   They fail for a broken relative link, image or retained anchor, for a link from the app
   to a missing guide, and for a setting or API route that the reference does not name.
   In a checkout they read only files that Git tracks. Local review notes are left out, and
   a guide cannot link to a file that you forgot to add.

   Before a release, run them again from a clean extraction of your commit:

   ~~~bash
   clean=$(mktemp -d)
   git archive HEAD | tar -x -C "$clean"
   (cd "$clean" && uv run --frozen python -m pytest -q \
     tests/core/test_release_guide_links.py tests/core/test_reference_docs.py)
   ~~~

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
