# Verify a change

[Docs home](README.md) · [Development setup](development.md#install-the-development-environment) · [Release verification](release.md)

Which checks to run before you open a pull request, and what to write in it. Try changes
on a test drive, never on the drive that holds your files. Agents also read the
[agent testing guide](agent/testing.md).

## Choose the checks

While you work, run `bash scripts/check.sh fast`. Before you open the pull request, run
`bash scripts/check.sh full`. It needs Docker for the database tests and skips them
without it. GitHub also runs the browser tests and checks the packages for known
security problems.

[Validation commands](development.md#validation-commands) lists more tests for risky
areas, such as uploads and recovery.

## Check docs and media

1. Run these from the repository root. GitHub does not run them for a push to `dev` that
   changes only Markdown or `docs/`.

   ~~~bash
   uv run --frozen python -m pytest -q \
     tests/core/test_release_guide_links.py tests/core/test_reference_docs.py \
     tests/core/test_agent_setup_guards.py tests/benchmark/test_report.py
   ~~~

   They fail for a broken relative link, image or retained anchor, for a link from the app
   to a missing guide, for a long page whose **On this page** list does not match its
   sections, for a setting or API route that the reference does not name, and for
   benchmark tables that were edited by hand.
   They read only files that Git tracks, so `git add` a new page or picture first.

   Before a release, run them again from a clean extraction of your commit:

   ~~~bash
   clean=$(mktemp -d)
   git archive HEAD | tar -x -C "$clean"
   (cd "$clean" && uv run --frozen python -m pytest -q \
     tests/core/test_release_guide_links.py tests/core/test_reference_docs.py)
   ~~~

2. Try each command or example that you changed, and compare the result with the text.
3. Read the page on GitHub, on a wide and a narrow screen. Compare button names and
   captions with the app. New screenshots follow the
   [media capture guide](assets/README.md).

Before release, walk four paths from the README: try the demo, install and
upload a file, upgrade or recover a drive, and verify a contribution. Review
final screenshots alongside the matching release interface.

## Report the results

In the pull request, list what you ran and what you could not run. Name the system or
browser when it matters. Leave out private logs, file names and passwords.
