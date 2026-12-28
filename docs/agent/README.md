# TGDrive agent workflows

[Repository instructions](../../AGENTS.md) · [Frontend guide](../../website/AGENTS.md) · [Test guide](../../tests/AGENTS.md)

## Change recipes

What the code does not tell you, by task. Each names the test that proves it.

### Add a setting

- **Owner setting:** `tgdrive/settings/performance_preferences.py` or
  `bot_settings.py`; screens in `website/src/features/settings/` and
  `features/performance/PerformanceSettings*.tsx`.
- The previous version refuses to start on an unknown field in a saved `document`. Save
  the new value beside `document` in the same row: performance settings as
  `max_concurrent_transfers` does, bot settings through `SETTINGS_BESIDE`
  (`managed_settings.py`) and `bots_row` (`tgdrive/replication/replica_settings.py`),
  which puts them into backups. Tests: `tests/replication/test_replica_settings.py`.
- **Environment variable:** add it to `Settings` in `tgdrive/core/config.py` and to
  [reference.md](../reference.md#configuration) (`tests/core/test_reference_docs.py`).
  `.env.example` lists only required values (`tests/core/test_deployment.py`).
- `compose.prebuilt.yaml` must equal `compose.yaml` except for comments (same test file).

### Add an API route

- File, share, transfer and system routes live in `tgdrive/web/api_v1_*.py`, others in
  the package they belong to, such as `tgdrive/settings/`. Name every route in [api.md](../api.md)
  (`tests/core/test_reference_docs.py`).
- `require_admin` lets demo visitors in. It refuses only their writes below
  `/api/v1/settings`, `/api/v1/replica` and `/api/v1/backup`, and a short list in
  `tgdrive/web/app.py`. Put an owner-only write there, or check `is_demo_restricted` and
  answer 403 with `DEMO_MODE_READ_ONLY`. A hidden button protects nothing. Tests:
  `tests/web/test_demo_mode.py`, `tests/web/test_demo_admin_auth.py`.
- A drive in recovery refuses every write that `tgdrive/web/admission.py` does not list.

### Change stored data

Three things must keep working without a manual step: the update of an existing drive,
the restore of every released backup, and going back to the previous version.

- Only add optional fields, and accept rows without them. Keep `SCHEMA_VERSION`.
- **File or folder field:** a restore rebuilds each item from the names listed in
  `_database_nodes` (`tgdrive/replication/replica_activation.py`). A field missing there
  is lost in every restore. Cached file reads return only `_FILE_FIELDS`
  (`tgdrive/storage/catalog_cache.py`).
- **Saved job:** put the field into its `lifecycle` (`tgdrive/transfers/lifecycle.py`), where older
  versions keep what they do not know. They refuse unknown fields in the job itself
  (`JOB_FIELDS` in `tests/transfers/test_version_change.py`).
- **New collection:** backups hold only `COLLECTIONS` in
  `tgdrive/recovery/mongo_backup.py`, and the previous version refuses a backup with a
  collection it does not know. Prefer a row in `settings`, as `BOTS_ROW` does.
- These files are frozen copies of older versions; never adapt them to new code:
  `tests/support/settings_v2_3.py`, `tests/support/previous_version_deletions.py`,
  `tests/fixtures/recovery/` and `tests/fixtures/unfinished_work_previous_version.json`.

~~~bash
bash scripts/with-test-mongo.sh uv run --frozen python -m pytest -q \
  tests/storage/test_mongodb.py tests/storage/test_startup_changes.py \
  tests/storage/test_upgrade_from_2_2.py tests/recovery/test_released_backups.py \
  tests/replication tests/transfers/test_version_change.py
~~~

### Speed up a query

- Listings and search: `tgdrive/storage/catalog_listings.py`; indexes:
  `catalog_schema.py`; what each query may read:
  [query table](../architecture.md#authoritative-data-and-identity).
- A drive can hold 1,000,000 items: no unbounded list, scan or cache.
- `tests/web/test_latency_budget.py` limits the database commands per request and needs
  [test MongoDB](../../tests/AGENTS.md#running-tests). Lower a limit when you save a command.
- Measure with a [very large test drive](../benchmarks/README.md#very-large-drives). For
  index design, open
  [mongodb-query-optimizer](../../.agents/skills/mongodb-query-optimizer/SKILL.md).

### Update a library

- `movi-player` and `pdfjs-dist` are patched packages with their own
  [update steps](../../website/vendor/README.md#update-deliberately).
- Python, Node and uv versions are repeated in several files:
  [version baseline](../development.md#version-baseline-and-dependency-policy).

### Change benchmark numbers

The Results part of [benchmarks](../benchmarks/README.md#results) is generated. Measure
again, then run `python3 -m scripts.benchmark report` (`tests/benchmark/test_report.py`).

## Guides

- [Choose checks, read a CI failure, check a hosted drive](testing.md)
- [User journeys for browser proof](verification/README.md)
- [Issue tracker](issue-tracker.md) and [triage labels](triage-labels.md)
- [Glossary and decisions](domain.md)

## Skills

Project skills live in [`.agents/skills/`](../../.agents/skills/). If your tool does not
load that folder, open the `SKILL.md` yourself. [`skills-lock.json`](../../skills-lock.json)
lists the third-party skills; some carry short TGDrive notes, so read the diff when you
update one.

- At most 10 skills may be model-invoked. Give workflow, review and release skills
  `disable-model-invocation: true`.
- Keep personal skills in your own global skills folder.
- After a change run `uv run --frozen python -m pytest -q tests/core/test_agent_setup_guards.py`.
