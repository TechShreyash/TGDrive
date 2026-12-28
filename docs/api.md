# HTTP API reference

[Docs home](README.md) · [Configuration reference](reference.md) · [Architecture](architecture.md)

## List files from your own software

This example signs in as the owner of your TGDrive installation and prints the
first page of **My Files**. You need Python 3 and the same password you use in
the website. For a remote installation, use its HTTPS address.

Save this as `list_files.py` and run `python list_files.py`. The password prompt
keeps the password out of the command and the script keeps the session cookie
in memory.

```python
import getpass
import json
from http.cookiejar import CookieJar
from urllib.request import HTTPCookieProcessor, Request, build_opener

base_url = input("TGDrive URL [http://127.0.0.1:8000]: ").strip().rstrip("/")
base_url = base_url or "http://127.0.0.1:8000"
password = getpass.getpass("Owner password: ")
client = build_opener(HTTPCookieProcessor(CookieJar()))

login = Request(
    f"{base_url}/api/checkPassword",
    data=json.dumps({"pass": password}).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
with client.open(login, timeout=15):
    pass

try:
    with client.open(f"{base_url}/api/v1/nodes?parent_id=%2F", timeout=15) as response:
        page = json.load(response)
    for item in page["items"]:
        print(item["name"])
    print("More items are available." if page["next_cursor"] else "End of listing.")
finally:
    logout = Request(f"{base_url}/api/logout", method="POST")
    with client.open(logout, timeout=15):
        pass
```

On a drive with one file named `sample.txt`, expect this output.

```text
sample.txt
End of listing.
```

On an empty drive it prints only `End of listing.` Pass the response's
`next_cursor` as `cursor` to read another page. See
[listing and pagination](#listing-and-metadata),
[authentication](#conventions-and-authentication), or
[errors](#errors-and-retry-discipline) for the corresponding contracts.

## Endpoint reference

The **Access** column identifies who can call each endpoint. **Public** needs no
credentials, **Owner** needs the login cookie, and **Share** accepts a scoped
share token in `auth`. TGDrive uses a single owner role. Write clients to tolerate
additional response fields. See [Architecture](architecture.md) and
[Performance](performance.md) for behavior and recovery guarantees.

**Contents**

- [Conventions and authentication](#conventions-and-authentication)
- [Session, configuration, health, and assets](#session-configuration-health-and-assets)
- [Independent channel backup and recovery](#independent-channel-backup-and-recovery)
- [Owner connection management](#owner-connection-management)
- [Listing and metadata](#listing-and-metadata)
- [Atomic folder preparation](#atomic-folder-preparation)
- [Move and bulk actions](#move-and-bulk-actions)
- [Performance, cache inventory and preparation](#performance-cache-inventory-and-preparation)
- [Archive jobs](#archive-jobs)
- [Resumable browser receipts](#resumable-browser-receipts)
- [Previews and media](#previews-and-media)
- [Jobs](#jobs)
- [Transfer history](#transfer-history)
- [Recent files](#recent-files)
- [Starred items](#starred-items)
- [Shares, downloads, and ranges](#shares-downloads-and-ranges)
- [URL imports and transfer routes](#url-imports-and-transfer-routes)
- [Torrent imports](#torrent-imports)
- [WebDAV](#webdav)
- [Errors and retry discipline](#errors-and-retry-discipline)

## Conventions and authentication

- Routes are relative to your TGDrive address. Bodies are JSON unless a route
  says raw bytes or multipart. Both `/api/v1/...` and older `/api/...` routes are
  current.
- Paths contain **IDs**, not names: root is `/`, a nested item is
  `/<folder-id>/<item-id>`. A listed node's `path` is its **parent**; append `id`
  to address it. `parent_id` in listing and upload requests takes a full folder path.
- Owner routes need the `tgdrive_session` cookie (HttpOnly, SameSite=Strict).
  Mutations reject a foreign `Origin`, or `Sec-Fetch-Site: cross-site` without
  one. There is no cross-origin integration mode.
- Dates are ISO strings, except upload `expires_at`, job timestamps and saved-progress `updated_at`,
  which are Unix seconds.
- JSON control bodies are capped at **64 KiB**, including signed-in/demo
  requests. Folder-tree, bulk/move and ZIP-creation requests allow **4 MiB**;
  numbered transfer-history requests allow **256 KiB**. Oversize bodies return
  `413`, including streamed bodies without `Content-Length`. Multipart uploads,
  receipt chunks and binary recovery imports use their own admission paths.

## Session, configuration, health, and assets

| Method and route | Access | Purpose | Notes and errors |
| --- | --- | --- | --- |
| `GET /api/config` | Public | `status`, `max_file_size`, `timezone`, `recovery_only`, `demo_mode`, `demo_read_only`, `demo_admin`, `demo_open` | `no-store` |
| `POST /api/checkPassword` | Public | `{"pass": "..."}` signs in and sets the cookie | `401` wrong password; `429` after five failures per IP (IPv6: per /64) in five minutes, or `LOGIN_BUSY` when other sign-ins take too long |
| `POST /api/logout` | Cookie | Revokes the session and clears the cookie | |
| `POST /api/demo/session` | Public | Starts or extends a visit to an open demo and sets the cookie. `renew_after` is when to call again, in seconds | `404` unless `DEMO_MODE` and `DEMO_OPEN` are on; `429 DEMO_BUSY` after 60 visits per IP (IPv6: per /64) in five minutes. Keeps an existing session. Browsers must send it from the same origin |
| `GET /api/v1/session` | Public | `{"authenticated": bool}` plus demo permission fields | `no-store` |
| `GET /api/v1/status` | Owner | Connections, capacity, catalog revision, latest backup, client health, `telegram_issues`, `temporary_data` | `temporary_data` is `true` when the data directory is not on a mounted volume, so an update of the container deletes it. Does not query Telegram backup history |
| `POST /api/v1/backup` | Owner | Requests an immediate backup or retries pending publication | `200` with `saved`: `main_channel` is `true`; `backup_channel` is `true`, `false` when it is paused, waits or fails and gets the backup later, or `null` when it is not enabled. `202` with `saved: null` when it still runs after 25 seconds, and `recovery` in the status shows the result; another request follows the same backup. `409` during recovery; `503` with the reasons if no channel could confirm it |
| `GET /health/live` | Public | `200` when HTTP answers | Used by the Docker health check, so an outage of Telegram or MongoDB does not hide the app |
| `GET /health/ready` | Public | `200` when MongoDB, drive admission and Telegram are ready | `503` when unavailable or recovery is required. Use this one for monitoring |
| `GET /healthz` | Public | `200` when the server can show its pages. It does not check MongoDB or Telegram, so an outage never hides the pages that explain it | `status` is `starting` while the drive opens and `recovery` while it needs recovery. While it is `starting`, API routes and `/file` answer `503` with code `STARTING` and `Retry-After` |
| `GET /`, `GET /stream`, `GET /embed` | Public | App, standalone player and embed shells | Data requests still check access |
| `GET /assets/…`, `/static/…`, `/third-party/…` | Public | Frontend and player assets | |

**Demo mode.** Restricted visitors get `403 DEMO_MODE_READ_ONLY` for writes under
`/api/v1/settings`, `/api/v1/replica`, `POST /api/v1/backup` and
`GET /api/v1/replica/file`, and `403 DEMO_FILES_READ_ONLY` for changes that touch
Demo Files (ID `tgdrive-demo-files`). A script needs `POST /api/demo/session` first; no
other route starts a visit. See
[demo access boundaries](architecture.md#demo-access-boundaries).

## Independent channel backup and recovery

All routes are **Owner**. Credentials go in request bodies or headers, never URLs.
The workflow is in [Backup & recovery](backup-recovery.md); pacing and
verification are in [architecture](architecture.md#independent-backup-pacing-and-verification).

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `GET /api/v1/replica` | Configuration, phase, revisions, progress, retry guidance and any recovery candidate | In recovery mode, the backup_discovery_unconfirmed flag means the startup channel check could establish neither a clean setup nor a recovery candidate. See error.detail for the reason. `missing_files` lists files whose Telegram messages are gone, `uncopied_files` those the newest restore point has no copy of: `count` is exact, `files` has the first 20 (`id`, `name`, `reason`). `restore_test` is the weekly test of the pinned backup. `work_seconds` is the processor time of the last backup, which sets the time until the next. `data_directory_warning` is set when an update would delete `DATA_DIR`. Never returns tokens or the key |
| `POST /api/v1/replica/configure` | `channel_id`, `bot_token`, `independent_accounts: true`: set up a backup channel | Needs a separate private channel and bot |
| `POST /api/v1/replica/action` | `action`: `sync`, `pause`, `resume`, `retry` or `disable` | |
| `GET /api/v1/replica/file` | Download a locally retained confirmed or unverified `tgdrive-backup.tgdb` | `404` if no local archive is eligible or it disappears before opening; `409` for symlinks, unsafe permissions/file types, other unsafe opens or selected-file hash mismatch; denied in demo mode |
| `GET /api/v1/replica/report` | Secret-free status report with up to 1,000 names of missing files | May still contain private names and IDs |
| `POST /api/v1/replica/import` | Raw `application/octet-stream` recovery bytes; optional `X-TGDrive-Source-Channel`, `X-TGDrive-Bot-Token`, and `X-TGDrive-Recovery-Key` (64 hex characters) for a backup from 2.0, 2.1 or 2.2 | Returns a candidate; does not activate. `413` above 2000 MiB encrypted; `415` wrong content type; `422 RECOVERY_FILE_INVALID` for malformed metadata; `507` HTTP staging failure. Resource, recognized legacy and authentication failures use structured `409` codes. Disabled in demo mode |
| `POST /api/v1/replica/restore` | Restore the backup found in the storage channel at startup | Restart when asked. Disabled in demo mode |
| `POST /api/v1/replica/recover` | Three steps: `source_channel` + `bot_token` to inspect; `target_channel` + `target_bot_token` + `confirm_channel` (optional `catalog_only`) to copy; `activate: true` + `confirm_channel` to switch | Wrong confirmation or an incomplete candidate can't activate |
| `POST /api/v1/start-new` | `confirm: "START NEW"` and `password`; in-place reset is unavailable | A valid request returns `409 START_NEW_UNAVAILABLE` without erasing the drive; `403` wrong password or demo mode; `422` invalid confirmation. [Fresh-drive procedure](backup-recovery.md#start-a-new-drive) |

Status `recovery.state: "protected"` describes MongoDB ownership/durability, not
Telegram confirmation. `recovery.independent_backup` reports `enabled`, `phase`,
`protected_revision`, `last_success_at` and `error` from independent protection;
when disabled, its evidence fields are null. Current confirmation requires a
protected phase, valid confirmation date, no error and a protected revision at
least as new as the metadata revision. Pending/error states remain significant.

`recovery.summary` answers what could be restored if MongoDB were lost now. It
covers both kinds of backup:

| Field | Meaning |
| --- | --- |
| `restore_point_at`, `restore_point_revision` | The newest confirmed backup in Telegram, or `null` and `0` |
| `unprotected_changes` | Catalog changes since then |
| `late` | Changes have waited for more than twice the backup interval |
| `restore_test` | The last weekly test: `checked_at`, `ok`, `revision`, `files`, `error` |
| `error`, `needs_attention` | The current problem, and whether the owner should look. A backup channel that only waits is no problem while the main channel has every change, unless it stays behind for twice the backup interval |

`recovery.last_success_at` is the time of the newest confirmed backup in either
channel. `recovery.independent_backup.last_success_at` covers the backup channel
alone, and `error.retry_at` there says until when it waits.

The status endpoint's `backup` list is latest-first and may be empty.
With independent protection enabled, retained main-channel history is separate
from that current summary; an old unverified row is not proof the current
independent protection failed.
`pin_verified_at` records a pin check at that time; `unverified` discovery does
not establish archive corruption. Local download availability is reported
separately by `backup_file_available` from the replica endpoint; do not infer it
from discovery status alone. Availability and download use the same selection:
a newer pending point or missing local file does not hide an older eligible
archive. The selected archive is hashed against its own stored digest before
delivery; it need not correspond to the first history row.

Saved activation/journal resource rejection uses `ACTIVATION_RESOURCE_LIMIT`.
The replica status keeps its normal snapshot with `phase: "error"`, an error
code/detail/action and preserved input; it does not initialize a fresh catalog
over that state. The effective legacy whole-value limit and separate recovery
prerequisites are in [recovery guidance](backup-recovery.md#restore-after-losing-mongodb).

`BACKUP_KEY_MISMATCH` means the supplied key could not authenticate the file;
altered ciphertext or an invalid authentication tag can also cause it.
`RECOVERY_FILE_INVALID` (`422`) covers malformed recovery data, including
structural truncation and authenticated invalid metadata. These categories do
not distinguish every possible damaged ciphertext from a wrong key.

Database outages report `REPLICA_MONGODB_UNAVAILABLE` with a `retry_at`;
configuration or ownership problems report `REPLICA_MONGODB_FAILED`. Neither
discards the pending backup.

## Owner connection management

All routes are **Owner**. Secrets are write-only body fields; these routes cannot
change the storage channel or the owner password. How saving applies live is
covered in [connection management](architecture.md#connection-management).

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `GET /api/v1/settings` | Redacted configuration, running clients, job/catalog `stats` and recovery state | Never calls Telegram |
| `PATCH /api/v1/settings` | `expected_revision`, optional `api_id`, `api_hash`, `clients` (the full desired list), `main_bot` | `409 SETTINGS_CONFLICT`, `409 SETTINGS_BUSY`, `409 MAIN_BOT_IMPORTS_PENDING`, `409 REPLICA_SAME_BOT`, `422 SETTINGS_INVALID`, `422 CHANNEL_RIGHTS`, `503 SETTINGS_PREFLIGHT_FAILED` |
| `POST /api/v1/settings/refresh` | Re-check saved accounts and channel access in the background | `202` |
| `GET`, `PATCH /api/v1/settings/bot-mode` | Bot import `folder_path`, `site_url`, `encrypt` and `avoid_temporary_copies` | `no-store`. `PATCH` changes only the fields sent. `main_bot` has its `state`, `error` and names. `allowed_users` is `null` for public demo visitors |
| `PUT /api/v1/settings/bot-mode/allowed-users/{user_id}` | Add an Allowed User: optional `name`, up to 64 characters | Returns the settings. The first change saves the list, which then replaces `TELEGRAM_ADMIN_IDS` |
| `PATCH /api/v1/settings/bot-mode/allowed-users/{user_id}` | Change an Allowed User's nickname: optional `name` | Returns the settings. `404` if they are no longer allowed; it never adds anyone |
| `DELETE /api/v1/settings/bot-mode/allowed-users/{user_id}` | Remove an Allowed User and stop their queued imports | Returns the settings; repeating it is harmless |
| `GET`, `PATCH /api/v1/settings/webdav` | Whether [WebDAV](#webdav) is `enabled`, and its app `passwords` | `no-store`. Never returns a password. `available` is `false` in demo mode, where changes get `409 WEBDAV_UNAVAILABLE` |
| `POST /api/v1/settings/webdav/passwords` | Create an app password: `name` up to 64 characters, optional `read_only` | `201` with the settings, its ID as `created` and the `password`, only this once. `409 WEBDAV_PASSWORD_LIMIT` above 20 |
| `DELETE /api/v1/settings/webdav/passwords/{password_id}` | Revoke an app password at once, also for running requests | Returns the settings. `404 WEBDAV_PASSWORD_NOT_FOUND` |
| `POST /api/v1/settings/premium-login/start` | `expected_revision`, `phone`, `label` | Returns `challenge_id`; FloodWait sets `Retry-After` |
| `POST /api/v1/settings/premium-login/verify` | `challenge_id` plus `code` or `password` | `410 TELEGRAM_LOGIN_EXPIRED` |
| `DELETE /api/v1/settings/premium-login/{challenge_id}` | Cancel an unfinished login | |

In `clients`, keep an existing row's `id` and omit `credential` to keep its secret;
omit a row to remove it. Limits: 50 rows, at least one enabled bot, labels 1–80
characters. Account errors include `TELEGRAM_CREDENTIALS_REVOKED`,
`TELEGRAM_CHANNEL_ACCESS` and `TELEGRAM_ACCOUNT_REMOVED`.

`main_bot` describes the Main Bot: `state` (`connected`, `reconnecting`,
`credentials_revoked`, `missing_permissions`, `unavailable`, `off` or
`not_configured`),
`error` with what to fix, `display_name`, `username`, `saved` (false while
`MAIN_BOT_TOKEN` applies), `checking`, and `storage_client_id` when it is also a
row in `clients`. To change it, send `credential` to replace its token, `enabled`
to turn it on or off, or both; omitted fields stay as they are. A token for the
same bot also updates that row, and the reverse. Turning it off or switching to a
different bot cancels its `pending_imports`: `409 MAIN_BOT_IMPORTS_PENDING` changes
nothing until `cancel_imports` is at least that number. The token is never
returned.

`revision` identifies the saved configuration and `applied_revision` identifies
the configuration the pool exposes in `active_clients`, including accounts
still connecting. The saved rows report their live health when these revisions
match. Match connection rows by `id`.

## Listing and metadata

| Method and route | Access | Purpose | Notes and errors |
| --- | --- | --- | --- |
| `POST /api/getDirectory` | Owner, Share | `{"path", "auth", "cursor"}`: folder contents keyed by child ID | Special paths: `/trash`, `/search_<q>` (max 500 results), `/share_<folder-id>`. The owner gets a whole folder. A share gets up to 1,000 items with `total` and `next_cursor`; send that value back as `cursor` until it is `null`. Shared folders use the same scope and visibility as the paged route below |
| `GET /api/v1/nodes` | Owner | `parent_id` (default `/`), `limit` (1–500; default 100), `sort` (`name`, `size`, `type`, `date`; default `name`), `order` (`asc`, `desc`; default `asc`), optional `type` filter, then one of `cursor` (up to 16,384 characters), `offset` or `around` (an item ID, up to 64 characters) | `{items, total, offset, next_cursor}`, plus `folder` on pages that don't continue a cursor and `index` with `around`. `next_cursor` is `null` on the last page. `422` for an invalid cursor or mixed paging parameters; `404` if the `around` item isn't in the folder |
| `GET /api/v1/shared/nodes` | Share | `auth` (1–512 characters) plus the same parameters as `/api/v1/nodes` | `{items, total, offset, next_cursor, share_home}` plus `folder` and `index` as above, without `starred`; breadcrumbs start at the shared folder; `private, no-store`. `403` invalid share, folder outside it or `around` item not in the folder; `409` during recovery; `422` bad paging |
| `GET /api/v1/search` | Owner | `q` (1–255), `offset`, `limit` (`25`, `50` or `100`; default 50), `sort` (`name`, `date`, `size`), `order` | Word-start match, excludes Trash; ranks at most 1,000 candidates, not all global matches. `{items, total, capped, has_more, next_offset}`; `422` for other limits |
| `GET /api/v1/shared/search` | Share | `auth` plus the same parameters as `/api/v1/search` | Searches the link's whole folder, wherever the visitor is. Same response plus `share_home`, without `starred`; `total`, `capped` and the 1,000-match limit count only that folder, and `parent_names` starts at it; `private, no-store`. `403` invalid share or a link to one file; `409` during recovery; `422` as for `/api/v1/search`; `429` with `Retry-After` when search is busy or this visitor [searched too often](reference.md#security-and-privacy); `503` `SEARCH_TOO_SLOW` after 10 seconds |
| `GET /api/v1/trash` | Owner | Top-level Trash items, optional `q` | Pending deletions are hidden. See [Starred and Trash pagination](#starred-and-trash-pagination) |
| `POST /api/v1/folders` | Owner | `{"path", "name"}` | Creates a folder under `path` |
| `POST /api/v1/nodes/rename` | Owner | `{"path", "name"}` | Renames a file (preserving extension) or folder |
| `POST /api/createNewFolder` | Owner | `{"path", "name"}` | Compatibility adapter for `POST /api/v1/folders` |
| `POST /api/renameFileFolder` | Owner | `{"path", "name"}` | Compatibility adapter for `POST /api/v1/nodes/rename` |
| `POST /api/trashFileFolder` | Owner | `{"path", "trash": bool}` | No exposure check; prefer the bulk route |
| `POST /api/deleteFileFolder` | Owner | `{"path"}` of a top-level Trash item | `202` with a deletion job ID |

`type` is `folder`, `media`, `docs`, `audio` or `other`, matching the My Files
filter chips. `folder` is the folder's own record with `breadcrumbs`, as from
`getDirectory`. `around` starts the page at that item, for links that open a file
in a large folder, and `index` is its position under the current sort and filter.
Pass `next_cursor` back as `cursor` to page large folders without a deep offset
scan. `total` is counted for the first page and repeated on the pages that follow it.
Folders sort first. File rows include `part_count` but never message IDs or
checksums. A file with a stored thumbnail also has `thumbnail_version`, an opaque
value that changes with it.

In the folder, search, Recent and Starred listings for the owner, an item that an
active link covers has `shared: {"by", "expires_at"}`. `by` is `link` when the item
has its own link and `folder` when only a folder above it has one. `expires_at` is
when the last of these links ends, or `null` for never. Other items have no `shared`.

Search ranks up to 1,000 visible matches. If more names match, `capped` is true and
names that start with the query are always among the ranked ones. Items in Trash or
inside a trashed folder do not count towards this limit.

## Atomic folder preparation

`POST /api/v1/folders/tree` (**Owner**) creates a new upload root and all its
subfolders in one step, before any file is sent:

```json
{
  "destination": "/<destination-id>",
  "root_name": "Project",
  "folders": [["alpha"], ["beta"], ["beta", "deep"]],
  "client_request_id": "<16-128 safe characters>"
}
```

`201` returns the `root` item and a `folders` map from relative path to full ID
path. The root uses keep-both naming and never merges with an existing folder.
Repeating the same ID and payload returns the same folders, even after a
restart. Their paths follow the selected destination if it or an ancestor
moves. A changed payload or a prepared folder that was moved, renamed, trashed
or removed returns `409 FOLDER_TREE_CONFLICT`. Persist the request ID before
sending and reuse it after an uncertain response.

## Move and bulk actions

| Method and route | Access | Body | Notes and errors |
| --- | --- | --- | --- |
| `POST /api/v1/nodes/move` | Owner | `paths`, `destination`, `conflict` (`keep_both` or `skip`), `allow_public_exposure` | Cycles rejected; no overwrite |
| `POST /api/v1/nodes/bulk` | Owner | `paths`, `action` (`trash`, `restore`, `delete`), `allow_public_exposure` | Delete returns `202` with job IDs; poll them |
| `POST /api/v1/nodes/active-links` | Owner | `paths` | `{"active_links": 2}`: active links to these items and everything inside them. Trash revokes them without asking |

One request accepts up to **1,000** `paths`; more return `422`. Split a larger
selection into several requests. Moving, trashing and restoring a selection takes the
same number of database requests for one item as for 1,000.

Move, trash and restore succeed or roll back together per request. A move that
puts an item under an active link that did not cover it before returns
`409 PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED`, and so does any restore into a shared
folder. Repeat with `allow_public_exposure: true` after the owner confirms.

Permanent deletion checks and records the full selection before starting jobs. The
`202` response lists accepted job IDs and returns `status: "error"` for every item
whose job did not start. Those items stay in Trash. Permanent deletion removes
catalog records only and can't be cancelled. See
[why Telegram files are kept](guides/files.md#why-permanent-deletion-keeps-the-telegram-files).

## Performance, cache inventory and preparation

All routes are **Owner**. Field meanings and limits are in
[Performance](performance.md) and [reading the Performance page](performance-tuning.md#read-the-performance-page).

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `GET /api/v1/settings/performance` | Owner preferences, revision, defaults, `auto_resource_limits` and `auto_free_space_reserve`; excludes managed live resource values | Live managed values are under `/api/v1/performance` → `tuning` |
| `PATCH /api/v1/settings/performance` | `timezone`, `auto_preload`, `max_concurrent_transfers` (`1–64`, or `null` for automatic), `upload_split_mib`, `cache_ttl_seconds` and nullable `cache_disk_limit_bytes`, `cache_memory_limit_bytes`, `staging_limit_bytes`, `stream_memory_limit_bytes`, `protected_free_bytes`, `upload_limit_bytes_per_second`, `download_limit_bytes_per_second` ([bounds](reference.md#performance-and-cache-settings)) | Optional revision in `If-Match`; stale edits return `409`. Managed keys (including `max_file_size`, `staging_budget_bytes`, `min_free_bytes`) and unknown fields return `422` |
| `GET /api/v1/performance` | Live accounts, queues, `traffic`, `server`, `drive`/`database` readings, `management_stats`, `tuning`, `diagnosis` and [`timings`](performance.md#find-out-what-is-slow) | Optional `include` returns only the named sections (`bandwidth`, `cache`, `database`, `diagnosis`, `drive`, `management_stats`, `server`, `telegram`, `timings`, `traffic`, `tuning`; comma-separated, `422` for others). `cache_usage` is `cache` without its list of files. Optional `history_since` (Unix seconds) returns only newer live samples. `database` is up to a minute old. Live samples reset on restart; includes staging reservation and disk capacity statistics (`management_stats`); recorded history/totals use the history route. `tuning` also holds the measured `server`, the chosen `sizes`, memory for `helpers` and `torrents`, and `limited_by`: what holds work back now (`cpu`, `memory`, `helpers`, `stream_memory`, `telegram`, `transfers`, `speed_limit`) |
| `GET /api/v1/performance/history` | `start`, `end` (Unix seconds, within 31 days): up to 360 bins plus lifetime `totals` | `422` bad range; `503` storage unavailable. Don't add the totals together |
| `GET /api/v1/preloads` | Cached files, coverage as `[start, end)` intervals and jobs | |
| `POST /api/v1/preloads` | `{"path"}`: preload a file | Rejected if it can't fit RAM or disk cache |
| `POST /api/v1/preloads/clear` | `{"file_id"}` evicts one file, by its ID in the list of `GET /api/v1/preloads`; `{}` clears all cached bytes | Originals stay in Telegram |
| `POST /api/v1/preloads/{job_id}/cancel` | Cancel a preload | Keeps work other readers still need |

The [speed check](performance-tuning.md#run-a-speed-check) has its own routes. Visitors
of a public demo get `403` on all of them.

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `GET /api/v1/speedcheck` | `phase` (`idle`, `running`, `finished`, `failed`, `cancelled`), the current `step`, `steps_done`, `steps`, `detail` and the last `report` | The report is kept until the next check or restart |
| `POST /api/v1/speedcheck` | Start a check. Optional: `{"telegram": true, "small": false, "browser": {"answer_ms", "download_mbps", "upload_mbps"}}` | `202`; `409` with `SPEED_CHECK_RUNNING` or `SPEED_CHECK_PAUSED` (a restore, recovery or restart) |
| `POST /api/v1/speedcheck/cancel` | Stop the check and remove its test files | Answers when they are removed |
| `GET /api/v1/speedcheck/report` | The last report as a file; `format=markdown` or `format=json` | `404` before the first result |
| `GET`, `POST /api/v1/speedcheck/browser` | Test bytes for the connection between browser and server: `size` up to 16 MiB down, a body up to 4 MiB up | Nothing is stored |
| `GET`, `POST /api/v1/speedcheck/local` | Used by `python -m tgdrive.speedcheck` on the server | Only from the same machine and not through a proxy, with a short-lived token from a private file in `DATA_DIR`; otherwise `403` |

Live samples include Unix-second timestamps. Compare `server.sampled_at`,
`resource_summary.sampled_at`, `drive_sampled_at`,
`management_stats.staging_sampled_at`, and `management_stats.disk_sampled_at`
with `reported_at` to determine the age of server counters, system resources,
drive inventory, staging reservations, and upload-disk capacity.
`management_stats.staging_reserved_bytes` is null when staging reservations
cannot be measured.

The optional `diagnosis` describes recent aggregate observations, not a throughput
controller or a complete bottleneck analysis. It reports `unavailable` when
samples are absent or older than 15 seconds, `observing` until six seconds of
samples have accumulated, then `active` or `idle` for the observed window.
The sampler retains up to 11 samples over 30 seconds. Rates and cache counts
can be null when their inputs are missing or reset. Its observed constraints
cover Telegram queues, queued-account cooldowns and scratch admission waits;
they can coexist and do not establish network capacity or a unique cause.

<a id="zip-archive-jobs"></a>

## Archive jobs

| Method and route | Access | Body | Result |
| --- | --- | --- | --- |
| `POST /api/v1/archives` | Owner | `paths`, `destination`, `name` | `{id, job}` for a ZIP job |
| `POST /api/v1/archives/extract` | Owner | `path`, `destination`, `folder_name` (`null` extracts in place) | `{id, job}` for an extract job |
| `POST /api/v1/pdfs/password` | Owner | `path`, `destination`, `operation` (`add`, `change`, or `remove`), `password` (current), `new_password`, `allow_public_exposure` | `{id, job}` for a separate PDF copy |

Both accept `allow_public_exposure` and an optional `password` for ZIP.
The retry endpoint accepts `password` when the job reports
`archive_password_required`. Follow and control the job with the
[job routes](#jobs). See the [archive format reference](formats.md#archive-extraction).

An extract job has `archive_files` once TGDrive has checked the archive. It stays in
the [transfer history](#transfer-history), also after a restart or a cancellation:

- `total`: files that the job saves to the drive
- `saved`: files saved so far
- `skipped`: entries left out, by reason (`empty`, `link` or `special`). It is `{}` when
  nothing was skipped

PDF jobs require the current password for change and remove, and a new
password for add and change. A retry may also need `new_password`. The server
does not save these values. Input is limited to 256 MiB and output to the
smaller of the upload limit and the original size plus 4 MiB.

| Limit | Value |
| --- | --- |
| ZIP creation | Stored entries, no recompression. Password-protected files use AES-256 |
| Disk space | Shares `STAGING_BUDGET_BYTES` and `MIN_FREE_BYTES` with uploads; extraction needs the archive and its output together |
| Entries | At most 1,000 files/folders, including implicit parent folders; applies to ZIP creation and extraction |
| Paths | At most 64 components and 4,096 characters. [Name conversion](formats.md#archive-extraction) |
| Early check | A ZIP of 8 MiB or more is refused from its directory alone, before the archive is downloaded from Telegram. This covers names, limits, unsupported compression and a missing password |
| Metadata | 4 MiB manifest/job-plan bound; ZIP central directory at most 8 MiB, checked before allocating entry objects |
| Concurrency | One archive or PDF job for each CPU core, at most 16 and at most **Concurrent transfers**; separate from upload limits. A job waits while the server has too little free memory |
| Skipped entries | Empty files, symbolic links, hard links and special files, such as pipes, are left out and counted. They still count toward the entry limit. The job fails if no file is left to save |
| Failed files | Other extracted files continue. The job then reports how many were saved; **Retry** uploads the rest and sends no file twice. Five failures in a row stop the job |
| Worker | Separate process; 512 MiB virtual address-space (less memory on a small server) and 600-second CPU-time limits where supported. Expensive valid archives may be rejected; originals remain downloadable |

While TGDrive keeps running, failed jobs keep their staged bytes for **Retry**.
Cancel to release the space. After a restart, ZIP creation, extraction, and PDF
password jobs that did not finish require a new operation. TGDrive reclaims the
local workspace and keeps files already saved in My Files; `archive_files.saved` counts
them. See the
[archive pipeline](architecture.md#archive-jobs).

## Resumable browser receipts

All routes are **Owner**. This is TGDrive's own chunk protocol, not tus. Durability
and reconciliation are in [the transfer pipeline](architecture.md#from-a-browser-to-one-drive-file).

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `POST /api/v1/uploads` | `name`, `parent_id`, `total_size`, optional `folder_upload`, `client_request_id` and `replaces_upload_id`: create a receipt | `201`; `409 UPLOAD_REQUEST_CONFLICT`; `413` too large; `429 TRANSFER_LIMIT_REACHED` too many unfinished transfers; `507` no staging space |
| `GET /api/v1/uploads/{upload_id}` | Current receipt with chunk checksums | `410` for an expired or interrupted receipt |
| `HEAD /api/v1/uploads/{upload_id}` | `Upload-Offset`, `Upload-Length` headers | An interrupted receipt returns `410` with `Upload-Error: UPLOAD_INTERRUPTED` |
| `PATCH /api/v1/uploads/{upload_id}` | Raw `application/octet-stream` chunk with `Upload-Offset` | `204`; `409 UPLOAD_OFFSET_CHANGED`; `413` chunk above 8 MiB; `415` wrong content type; `422` invalid offset/chunk; empty `499` on a disconnected chunk body |
| `POST /api/v1/uploads/{upload_id}/complete` | Hand the file to a server job | `202 {id, job}`; repeats return the same job. `409` if the folder is unavailable; `429 TRANSFER_LIMIT_REACHED` keeps the received bytes |
| `POST /api/v1/uploads/{upload_id}/cancel` | Cancel the receipt | |

When a creation gets no reply, send it again with the same `client_request_id`
(16–128 letters, digits, `-` or `_`). TGDrive then returns the receipt that the
first request opened, with its current offset. This works for the same sign-in, as
long as TGDrive remembers the receipt. A cancelled, expired or interrupted receipt is
replaced by a new one. The same ID with another name, size or destination returns
`409 UPLOAD_REQUEST_CONFLICT`.

`replaces_upload_id` names the upload of the same file that a restart ended. Once the
new upload has all its bytes and is a job, the failed job becomes `cancelled` with
the phase `replaced` and the new ID in `replaced_by`. In a folder upload the old job
is hidden instead. A failed job with another name, size or destination does not change.

For a prepared folder upload, use the preparation's `client_request_id` as
`folder_upload.id` and its root and child paths for `folder_upload.root_path`
and `parent_id`. Receipt creation resolves both paths by their final folder
IDs, so a moved upload root or ancestor keeps the same destinations. When
available, the saved preparation supplies the allowed folder IDs, group name
and creation time. The response returns the accepted paths and group metadata.

Send exactly `chunk_size` bytes (8 MiB) per request, except a smaller last chunk,
and wait for each acknowledgment. The next chunk may be sent early, once every
byte of the previous one is sent. If it overtakes that chunk, it returns
`409 UPLOAD_OFFSET_CHANGED`; send it again. After a lost response, read the offset with
`GET` or `HEAD` before resending. Call `complete` only when the offset equals
`total_size`, then poll the job. Receipts expire after
`UPLOAD_SESSION_TTL_SECONDS` without new chunks (default 24 hours). Simultaneous
chunk receivers wait for the receive-work bound. TGDrive tracks at most 1,000
unfinished transfers, counting open receipts. Above that, a new receipt and every
other new transfer return `429` with `Retry-After`. Failed transfers do not count.
Staging admission can still reject new work.

A disconnect while receiving a chunk leaves its offset unchanged. The
`499` response may not reach the disconnected client; reconnect and query the
offset before resending, following the lost-response procedure above.
An unfinished receipt continues after a server restart. Its offset can then be lower
than the last one you received, so read it before you send the next chunk. A chunk with
another offset returns `409 UPLOAD_OFFSET_CHANGED`. After a restart the first request
for a large receipt can take longer, because TGDrive checks the bytes it kept. If they
are lost or damaged, the receipt is interrupted: reading, writing or completing it
returns 410 with the `UPLOAD_INTERRUPTED` error code in responses with a body. Start a
new receipt for a missing file.

## Previews and media

Access is **Owner** or **Share**. Pass `path` and optional `auth` as for `/file`.
An explicit share uses the link's permissions even in an owner session. Buffered
previews and archive listings recheck access after preparing the response. A stored
file that is missing from Telegram returns `404 TELEGRAM_FILE_MISSING`; `detail`
tells the owner how to restore it, and tells a visitor only that the file is
unavailable. Cached archive
listings, thumbnails and posters also require current access, including on
conditional `304` responses. Revoked or expired links are denied. A changed share
password requires a new unlock.

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `GET /api/v1/preview` | `kind`: `text`, `pdf`, `video`, `archive` or `unsupported` | [Text preview limits](formats.md#file-previews) |
| `GET /api/v1/books` | Contents of a ZIP, TAR, 7z or RAR | Returns `kind: archive` and entries with `name`, `directory`, uncompressed `size` and `encrypted`. A file that cannot be opened on its own also has `problem`, a sentence that says why, and `packed: true` if extracting the archive helps. `incomplete: true` means that only the start of a long TAR or RAR is listed. `415` and `422` say why an archive has no list. [Formats](formats.md#tar-7z-and-rar-without-extraction) and [preview limits](architecture.md#pdf-and-zip-preview-internals) |
| `GET /api/v1/archive-entry` | One file out of an archive, without extracting the rest | `entry` is the exact `name` from the listing. [Details](#one-file-from-an-archive) |
| `GET /api/v1/media` | Original metadata and stored image variants | `/file?quality=<id>` selects an image variant. Unsupported IDs return `404` |
| `GET /api/v1/thumbnail` | Cover JPEG up to 128 KiB | `204` none; `304` unchanged; `503 THUMBNAIL_BUSY` with `Retry-After: 5` |
| `GET /api/v1/poster` | Stored video poster up to 1 MiB | `204` none; `304`; `503 POSTER_BUSY` with `Retry-After: 5` |
| `GET /api/v1/storyboard` | One JPEG up to 1 MiB with up to 100 pictures from the whole video, for the seek bar and chapters | `X-Storyboard-*` headers give columns, rows, count, seconds between pictures and tile size (240 × 150). `204` none, also for a sheet in an older shape; `304`; `503 STORYBOARD_BUSY` with `Retry-After: 5` |
| `GET /api/v1/file-status` | `request_id`: queue estimate, size, `phase`, `retry_after`, and `started` once TGDrive had bytes to send | `code` is `TELEGRAM_QUEUE_FULL` after a `503` from `/file`, or `TELEGRAM_FILE_MISSING` with `detail` after its `404` |
| `GET /api/v1/settings/thumbnails/rebuild` | Owner: latest rebuild run | |
| `POST /api/v1/settings/thumbnails/rebuild` | Owner: `{"confirmed": true}` starts a rebuild; optional `mode` is `missing_or_failed` (default) or `force` | `202`; reuses a running one |
| `POST /api/v1/settings/thumbnails/rebuild/pause`, `POST /api/v1/settings/thumbnails/rebuild/resume` | Owner: pause the rebuild, or continue it | `503` when the media tools are unavailable |
| `POST /api/v1/settings/thumbnails/rebuild/cancel` | Owner: stop the rebuild | |

### One file from an archive

`GET /api/v1/archive-entry?path=<archive>&entry=<name>` follows the access, bandwidth and
cache rules of `/file`. It works for files in a ZIP that are stored or use Deflate, and
for stored files in a plain TAR, 7z or RAR.

- The answer is always a download (`Content-Disposition: attachment`) with `nosniff` and
  a sandbox policy. Its type is `application/octet-stream`, except for PNG, JPEG, GIF,
  WebP and AVIF pictures. HTML and SVG are never sent as such.
- `Content-Length` is the size that the archive states. Byte ranges are not supported.
- `preview=1` gives the read the priority of a preview. The answer stays the same.
- `415` means the file is encrypted, a link, uses another compression, or is larger than 64 MiB
  and would grow to more than 200 times its stored size.
- `422` means the archive or this file is damaged, or there is no file with this name in
  the part that TGDrive can list.
- `503` with `Retry-After` means the server is busy.
- TGDrive holds back the last piece until the checksum matches. A TAR has no
  checksums, so there only the length is checked. If a large file turns out
  to be damaged on the way, the connection closes before `Content-Length` is reached.

### Saved progress

Owner or independently authenticated demo-admin cookies can use video, audio and PDF progress;
a share token or public-demo access alone does not authorize these routes. The
response uses `Cache-Control: no-store` and progress is not included in ordinary
file or share responses.

| Method and route | Body | Result |
| --- | --- | --- |
| `GET /api/v1/files/{file_id}/progress?kind=video\|pdf` | — | `progress` is null or contains `position_seconds`, `duration_seconds` and `updated_at` (`video`, also for audio files) or `page_number`, `page_count` and `updated_at` (`pdf`) |
| `GET /api/v1/files/{file_id}/progress/session?kind=video\|pdf` | — | `generation` is opaque or null |
| `POST /api/v1/files/{file_id}/progress/session?kind=video\|pdf` | `expected_generation` (including null) | Starts a writer and returns `session_id`, `generation`, current `progress` and `save_interval_seconds` |
| `PUT /api/v1/files/{file_id}/progress?kind=video\|pdf` | `session_id`, increasing `sequence`, video (`position_seconds`, `duration_seconds`) or PDF (`page_number`, `page_count`), optional `final` | Saves progress; a final save closes the writer |
| `POST /api/v1/progress/summaries` | `{"kind": "video" \| "pdf", "file_ids": [...]}` (`kind` defaults to `"video"`; 0–128 entries before deduplication) | `progress` maps eligible file IDs to saved progress; unsaved, missing, trashed or non-matching items are omitted, and so are audio files |

Read the writer generation before starting playback or navigating a PDF. A successful start
supersedes the previous writer and keeps the saved bookmark until the new writer
saves. If the generation changed between the read and start, the start returns
`409`. Older clients that omit the generation get `409` with a notice to reopen
the file. Identical save retries are read-only. Stale sequences and superseded or
closed writers return `409`, including on a final save. Regular saves are paced at five seconds. A rate rejection returns
`429` with `Retry-After`. Positions must be finite and within a positive
duration. The final save is not subject to the regular save interval. Owner
progress is stored with the file and can be included in later V2 snapshots;
progress saves do not advance the catalog revision or independently force a
backup. Activation restores positions and invalidates writer sessions.

PDF values are strict integers with `1 <= page_number <= page_count <= 10000`;
the page count is client-provided metadata, not a server decode result. Progress
routes use `VIDEO_PROGRESS_*` or `PDF_PROGRESS_*` error codes matching `kind`:
`*_OWNER_ONLY` (`403`), `*_REOPEN_REQUIRED`, `*_SESSION_CHANGED` and
`*_SEQUENCE_STALE` (`409`), and `*_RATE_LIMITED` (`429`).
`POST /api/v1/progress/summaries` grants no share access, returns no writer
details and does not fetch media. Public/share clients must use their scoped
local history rather than owner summaries, even when owner cookies are present.

Thumbnails and posters recheck access on every request, including cache hits
and `304`, and use `Cache-Control: private, no-cache`. They never download an
original video. Cover and poster rules: [Thumbnails](thumbnails.md).

`GET /api/v1/thumbnail` accepts an optional `version`, the `thumbnail_version`
of a file row. When it is current and the request uses the owner's session
instead of `auth`, the response is `private, max-age=31536000, immutable`.

## Jobs

All routes are **Owner**.

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `GET /api/v1/jobs` | All retained jobs, including finished ones and `history_cleared` markers | Optional `since`; see below |
| `GET /api/v1/jobs/{job_id}` | One job | `404` |
| `POST /api/v1/jobs/{job_id}/cancel` | Cancel | May stay `cancelling` while Telegram work settles |
| `POST /api/v1/jobs/cancel` | `{"ids": [...]}`: cancel up to 1,000 jobs, or receipts without a job | One result per ID; see below. `422` for an empty or longer list |
| `POST /api/v1/jobs/{job_id}/retry` | Retry with the same operation identity | `409` for invalid transitions, for jobs that a restart ended with `interrupted_upload_recovery: "start_again"`, and for bot imports that must be sent again |
| `POST /api/v1/jobs/{job_id}/review-bot-intake` | Owner confirms review of an uncertain temporary copy | Offered as `bot_intake_review_required` on the job. Jobs awaiting cleanup expose `bot_intake_cleanup_pending`. A saved import keeps its completed status and phase. Repeating confirmation is safe. `409` if the copy is known or dispatch is still active |
| `POST /api/v1/jobs/{job_id}/torrent-files` | `{"files": [indexes]}`: choose torrent files | `422` for empty, duplicate or out-of-range indexes |

`POST /api/v1/jobs/cancel` returns `200` with `{results}`. An accepted item is
`{id, status: 200, job}`, where `job` is `null` for a receipt that had no job. A refused
item is `{id, status, code, error}` with the HTTP status that its own request would have,
such as `404 TRANSFER_NOT_FOUND`, `409 BACKUP_PENDING` or `503 DATABASE_UNAVAILABLE`.
`503 CANCELLATION_PENDING` means that the item is still busy; send it again. One refused
item does not stop the others.

`GET /api/v1/jobs` returns `{jobs, revision, removed, complete}`. Pass `revision` back
as `since` to get only the jobs that are unfinished or changed after it. Then
`complete` is `false`, `jobs` replaces the jobs with the same IDs, and `removed` lists
IDs that moved to history. When `complete` is `true`, `jobs` is the whole list. This
is also the answer to an unknown or old `since` value, for example after a restart.

A job has `id`, `kind` (`upload`, `remote`, `delete`, `archive`, `extract`, …),
`status` (`queued`, `running`, `cancelling`, `completed`, `error`, `cancelled`),
`phase`, `current`/`total`, timestamps, nullable `speed_bytes_per_second` and
`eta_seconds`, `queue` and `telegram_parts`. A running `delete` job of a large folder
counts items in `current`/`total` and adds `percentage`. Job snapshots also emit explicit
structural stage fields so clients do not need to match display prose:

- `stage_kind`: `upload`, `workspace`, `url_import`, `bot_intake`, or `delete`
- `stage_state`: `queued`, `waiting`, `active`, `finalizing`, `cleanup_pending`, `completed`, `failed`, `interrupted`, or `cancelled`
- `stage_phase`: the normalized machine phase identifier matching `phase`
- `wait_reason`: nullable reason when waiting (`telegram_reconnect`, `staging_space`, `server_memory`, `source_queue`, `retry_backoff`, `file_selection`, `backup_check`, `active_uploads`, `password_required`, `intake_review`, or `intake_cleanup`)
- `workspace_kind`: nullable workspace type (`archive`, `extract`, `pdf_password`, or `torrent`)
- `is_waiting`, `is_byte_transfer`, `is_terminal`, `is_retryable`: booleans derived from lifecycle state
- `retry_help`: what to do when a failed bot import cannot be retried and `error` does not already say so

Treat unknown phases as normal; rates
and ETAs cover only the current phase. An upload whose `complete` request returned a
job continues after a restart, and a receipt that is still receiving bytes stays open.
An upload whose received bytes were lost, or an import, that a restart ended has
`status: "error"`, `phase: "interrupted"` and
`interrupted_upload_recovery: "start_again"`. Submit a new job to start again.
Use [transfer history](#transfer-history) for older work and see
[the transfer pipeline](architecture.md#transfer-pipeline) for the lifecycle.

## Owner Logs

`GET /api/v1/logs` returns `events` newest first and `oldest_at` in Unix
seconds, or `null` when the timeline is empty. Each event includes an
`event_id`, `at`, `area`, a `summary` in plain words, and an `outcome`: `Completed`,
`Failed`, `Warning` or `Cancelled`. It can include a `filename`, a diagnostic
`code`, and a `next_step`. Connection checks can include `connection_position`, the
account's position in the saved list.

`details` is `null` or holds the facts that are known for the event. Clients must
accept a missing field.

| Fields in `details` | Meaning |
| --- | --- |
| `size`, `seconds`, `items`, `destination` | Bytes, duration, files in a torrent or an extracted archive, name of the target folder |
| `count`, `first_at`, `examples` | Several events were joined into one: how many, when the first one started, and up to three file names of failures |
| `job`, `account`, `attempt`, `error` | Transfer ID, Telegram account, number of the try, and the internal error type |
| `wait` | Seconds that Telegram asked an account to pause |
| `version`, `uploads`, `downloads`, `disk_cache`, `memory_cache`, `staging` | Version, and the limits that automatic tuning chose at the start |

Repeated events share one row and keep its `event_id`: the files of a folder upload,
the failed files of a torrent or archive, permanent deletions, backups of a day,
refused sign-ins, and connections that fail again and again.

The `support_text` field is assembled from fixed descriptions and suggested
actions, plus the timestamp, area, outcome, error code, size, duration, and version.
It omits filenames, folder names, paths, URLs, accounts, identifiers, and credentials.
Logs require a signed-in owner. Public-demo sessions receive `403`. The owner
can read retained events during a MongoDB or Telegram outage.

## Transfer history

All routes are **Owner** and `no-store`. Storage: [finished history](architecture.md#finished-history).

| Method and route | Purpose | Notes |
| --- | --- | --- |
| `POST /api/v1/transfers/history/tasks` | `status`, `page`, `limit` (1–200), `q`, optional `offset` and `exclude_folders`: numbered task pages | Folder uploads group into one task |
| `GET /api/v1/transfers/history` | `page` for numbered pages, or `before` + `before_id` cursors; `status`, `limit`, `q` | Returns the complete members of each selected task. Combining page and cursor returns `400` |
| `DELETE /api/v1/transfers/history` | `{"exclude_folders": []}` clears finished display history | `{"cleared": N}` counts hidden live jobs and removed archived summaries. Active work and stored files remain available |
| `POST /api/v1/transfers/location` | `transfer_id`, `destination`, `completed`: find a transfer's folder and item | `available: false` if moved to Trash or missing |

History entries expire 90 days after their last change. With more than 20,000
entries, the oldest ones expire after 7 days. Jobs that can still run or be retried do
not expire.

Statuses: `all`, `queued`, `running`, `finished`, `completed`, `error`,
`cancelled`. `finished` covers the last three.

Both paging styles group by folder upload before applying status, search, and
the page size. Search matches literal substrings of file and folder names after
Unicode NFC normalization and case folding. A matching task includes every
member. Newer tasks come first, with task identity breaking timestamp ties.

Start a cursor traversal without either cursor field. When `has_more` is true,
pass the returned `next_before` and `next_before_id` as `before` and `before_id`
with the same filter and limit. Use the returned ID as written, including its
`job:` or `folder:` prefix. Cursors saved before grouped paging have no prefix
and continue in the original job order until the end of that traversal. Start
again without a cursor to see the current grouped history.

## Recent files

| Method and route | Access | Purpose | Notes and errors |
| --- | --- | --- | --- |
| `GET /api/v1/recent` | Owner | `limit` (`25`, `50` or `100`; default 50), `cursor` (up to 256 characters), optional `type`: files by last upload or owner open | `{items, next_cursor}`; items add `path`, `parent_names`, `active_at`. `422` for other limits |

## Starred items

| Method and route | Access | Purpose |
| --- | --- | --- |
| `GET /api/v1/starred` | Owner | Starred items, optional `q` filter |
| `PATCH /api/v1/starred` | Owner | `{"path", "starred": bool}`; repeating is harmless |

Stars follow moves and renames, hide while in Trash and return on restore. The
root can't be starred.

### Starred and Trash pagination

Requests without paging, ordering, type, or count parameters return the full
listing in the existing response shape. Starred and Trash accept an optional
`limit` from 1 through 500. Paging with `limit` or `cursor` alone keeps the
usual response shape and adds `next_cursor`, which is null on the last page.
These pages are ordered by case-folded name and item ID. Pass the opaque
`next_cursor` as `cursor` with the same search and page size to continue. Restart after a mutation to see the
current order.

For Starred and Trash, opt into an ordered page with `sort` (`name`, `date`, or
`size`), `order` (`asc` or `desc`), or a file `type` (`folder`, `media`,
`docs`, `audio`, or `other`). This returns `{items, next_cursor, revision}`.
The default is 100 rows, ascending by name. Folders precede files in either
direction.
Names use case- and accent-insensitive natural ordering, so `file2` precedes
`file10` in ascending order. Date and size ties use ascending natural name,
then ascending item ID. Name ties use ascending item ID. Continue with the
same endpoint, search, sort, direction, type, and page size. If a change since
page one can affect a listing, the continuation returns `409 MARKED_CURSOR_STALE`:
for example a star, a rename, a move or a trashed item, but not an upload. Restart
from page one without a cursor. These cursors are separate from the case-folded name
cursors described above.

Request `counts=true` separately for `{total, type_counts}`. The total matches
the search and selected type. The type counts match the search across all
types. Both use the same visibility rules as the listing. Pass the page's
`revision` to count the same state. After a change that can affect a listing, the
count returns `409 MARKED_CURSOR_STALE`.

## Shares, downloads, and ranges

| Method and route | Access | Purpose | Notes and errors |
| --- | --- | --- | --- |
| `GET /api/v1/shares` | Owner | All links, active and expired | Reports `kind` (`share` or `download`), `password_required`, `open_count`, and `opens_since`. Omits tokens and password hashes |
| `POST /api/v1/shares` | Owner | `path`, optional `label`, `password`, `expires_in_days` (1–3650, default 7; `null` = never) or explicit `expires_at` | `201` with `auth` |
| `POST /api/v1/shares/link` | Owner | Copy an existing link by `share_id` or `path` | `409` unrecoverable or ambiguous; `410` expired |
| `PATCH /api/v1/shares` | Owner | `share_id` and any of `label`, `expires_at` (`null` = never), or `password` (`null` removes protection) | Update one link. A Download Link cannot have a password (`400`) |
| `DELETE /api/v1/shares` | Owner | Revoke one link by `share_id`, or all direct links by `path` | |
| `GET /api/v1/download-links` | Owner | `path`: what to show before copying a file's Download Link | `{link, password_link}`. `link` is the active Download Link that lasts longest, or `null`. `password_link` is `true` when an active Share Link with a password covers the file |
| `POST /api/v1/download-links` | Owner | Get a Download Link. `path`, optional `expires_in_days` (1–3650, default 1; `null` = never) or explicit `expires_at`, and `new` (default `false`) | `{id, url, expires_at, path}`. Files only. Reuses the Download Link that lasts longest if it stays valid for at least 12 hours, and then ignores the expiry you sent. Otherwise, and always with `new: true`, it creates one |
| `POST /api/getFileShareAuth`, `/api/getFolderShareAuth` | Owner | Older Share Link creation routes | |
| `GET /api/v1/embed` | Share | File metadata for the embed viewer | Token required even with an owner cookie |
| `POST /api/v1/shared/unlock` | Share | `auth`, `password`, optional `embedded` (defaults to false) | Sets an HTTP-only unlock cookie for up to eight hours. `403` invalid link or `SHARE_PASSWORD_INCORRECT`, `429` retry later |
| `POST /api/v1/shared/opens` | Share | Records a displayed visit using `auth`, the displayed item `path` and a random 32-character lowercase hex `event_id` | `204` for a counted or previously seen event. Standard share scope and password checks apply. Counts are saved about every 10 seconds, so a crash can lose the newest ones. `429` after 30 visits per visitor or 600 per link in one minute. Retry IDs are retained for up to one day and excluded from backups |
| `GET`, `HEAD /file` | Owner, Share | File bytes; `Range`, `quality`, `preview=1`, `download=1` | `206`, `304`, `416`, `503` with `Retry-After` |

Top-level unlock cookies use SameSite=Lax. An HTTPS iframe can request a
partitioned cookie with `embedded: true`. If the browser blocks iframe
cookies, open the link in a new tab and enter the password there. An upgrade
from an older cookie format prompts viewers to unlock again. Shared URLs
and passwords stay the same.

Shares accepts a `limit` from 1 through 500 and an opaque `cursor`.
Paged responses add `next_cursor`, which is null on the last page.
Continue with the same page size. Pages are ordered by creation time and share
ID. Requests without either parameter return the full listing. Restart after a
mutation to see the current order.

URL formats:

| Use | URL |
| --- | --- |
| Shared file viewer | `/embed?path=%2F<file-id>&auth=<token>` |
| Shared folder | `/?path=%2Fshare_<folder-id>&auth=<token>` |
| Embed | `/embed?path=%2F<file-id>&auth=<token>` or `/embed?path=%2Fshare_<folder-id>&auth=<token>` |
| Raw file bytes / older direct file links | `/file?path=<id-path>&auth=<token>` |
| Attachment download | `/file?path=<id-path>&auth=<token>&download=1` |

- `/file` supports one range per request (`bytes=0-1023`, `bytes=1024-`,
  `bytes=-1024`). Multi-range or malformed headers get the full file with `200`.
- `If-Range` needs the strong ETag from a `GET`; otherwise the full file is sent.
- Responses are `private, no-store`. Photos opened with `preview=1` are `private,
  no-cache`: the browser may keep one, but asks again before showing it.
- A supplied `auth` must be valid even with an owner cookie. Revocation and expiry
  apply to cached bytes too, but can't recall bytes already sent.
- Share tokens are HMACs of the share ID under `SESSION_SECRET`; only their hash is
  stored. Keep `SESSION_SECRET` to copy links again on a new installation.
- Protected shares return `403` and `SHARE_PASSWORD_REQUIRED` until unlocked.
  Continue to send `auth` and retain the cookie from the unlock response for
  listings, previews, embeds, and file reads.

Embedding steps: [the user guide](guides/share.md#embed-a-file-or-folder-in-a-website).
Caching and read-ahead: [Performance](performance.md#shared-download-load-and-queues).

## URL imports and transfer routes

All routes are **Owner** `POST`.

| Route | Body | Result |
| --- | --- | --- |
| `/api/getFileInfoFromUrl` | `{"url"}` | Name, size (`-1` unknown), content type |
| `/api/v1/transfers/url` | `url`, `path`, `filename`, `singleThreaded`, `client_request_id` | Job `id` |
| `/api/v1/transfers/links` | `kind`, `path`, `links`, `singleThreaded`, `select_files` | [One result for each link](#import-several-links-at-once) |
| `/api/v1/transfers/requests/lookup` | `{"client_request_id"}` | Job snapshot |
| `/api/v1/transfers/cancel` | `id` or `client_request_id`, not both | Cancellation snapshot |
| `/api/startFileDownloadFromUrl` | `url`, `path`, `filename`, `singleThreaded`, `client_request_id` | Compatibility adapter for `/api/v1/transfers/url` |
| `/api/getTransferByRequest` | `{"client_request_id"}` | Compatibility adapter for `/api/v1/transfers/requests/lookup` |
| `/api/getTransferProgress` | `{"id"}` | Job snapshot |
| `/api/cancelUpload` | `id` or `client_request_id`, not both | Compatibility adapter for `/api/v1/transfers/cancel` |
| `/api/upload` | Multipart `file`, `path`, optional `client_request_id` | One-shot upload without resume. The file arrives directly in the staging area, so it needs its size in free space once |

Without a `filename`, the job's `name` starts as the last part of the link. It
changes to the real name as soon as the source answers, before the first byte,
and stays after a failure or a cancellation.

Source, size and storage checks run inside the job, so they show as job errors,
not HTTP errors. Reusing a `client_request_id` with different values returns
`409`. That ID mapping lives in memory and is lost on restart; keep the job ID.
Retry phases and bounds: [URL import intake](performance.md#url-import-intake).

To cancel a URL start whose response is lost or still pending, use the same
`client_request_id` with `/api/v1/transfers/cancel` (or `/api/cancelUpload`) rather than starting another
request. Cancellation can record an intent before the job ID is bound; a
cancelled start cannot be retried with that same request ID. These intents are
process-local, not durable across restarts. Once you have a job ID, retain it
and inspect the job after interruption; cancellation cannot undo an already
committed upload.

A start that failed before a job was made, such as during a database outage, can
be sent again with the same request ID.

### Import several links at once

`POST /api/v1/transfers/links` (**Owner**) starts 1 to 100 imports for one
folder with a single database write. Each link becomes its own job.

```json
{
  "kind": "url",
  "path": "/",
  "singleThreaded": false,
  "links": [
    {"url": "https://example.com/a.zip", "client_request_id": "import-0001-000001"},
    {"url": "http://192.168.1.10/b.zip", "client_request_id": "import-0001-000002"}
  ]
}
```

- `kind` is `url` or `torrent`. `singleThreaded` applies to every `url` link and
  `select_files` to every `torrent` link. File names cannot be chosen here.
- Every link needs its own `client_request_id`. The routes for one link know the
  same IDs, so a request whose answer was lost can be sent again without a
  second import.
- The body can have up to 2 MiB. A link can have up to 16,384 characters.

`results` has one entry for each link, in the same order:

```json
{
  "status": "ok",
  "results": [
    {"client_request_id": "import-0001-000001", "status": 200, "id": "…", "data": {}},
    {"client_request_id": "import-0001-000002", "status": 422, "code": "INVALID_LINK",
     "error": "Remote URL uses a non-public IP address"}
  ]
}
```

| `status` | `code` | Meaning |
| --- | --- | --- |
| `200` | | The job `id` and its snapshot in `data` |
| `409` | `REQUEST_CONFLICT`, `REQUEST_IN_PROGRESS` | The ID was cancelled, belongs to another import, or is still being accepted |
| `422` | `INVALID_LINK` | The link can never work. Host names are checked later, in the job |
| `429` | `TRANSFER_LIMIT_REACHED` | Too many unfinished transfers. Links at the end are left out first |
| `503` | `REQUEST_LIMIT_REACHED` | Too many recent import requests |

Problems that concern the whole request, such as a missing folder or a paused
drive, return the usual HTTP error and start nothing.

## Torrent imports

`POST /api/v1/transfers/torrent` (**Owner**, with compatibility adapter `POST /api/startTorrentDownload`) takes
`{"url", "path", "select_files", "client_request_id"}` and returns a job
`id`. Accepts a magnet link or a public .torrent URL. `select_files` defaults
to `false`. Reusing a request ID with a different `select_files` value
returns HTTP 409. Use the [job routes](#jobs) for progress, file choice,
cancel and retry. Job snapshots omit the source link.

| Policy | Value |
| --- | --- |
| Engine | `aria2c` on `PATH`; included in Docker |
| Concurrency | Live **Concurrent transfers** setting (`max_concurrent_transfers`, automatic or `1–64`, seeded from `MAX_CONCURRENT_TRANSFERS`). When automatic, a server with less than 2 GB runs one torrent at a time |
| Sources | [Torrent and magnet compatibility](formats.md#torrents-and-magnet-links) |
| Metadata | `.torrent` up to 256 MiB input; decoded complexity and parser-worker limits also apply. Magnet lookup times out after 5 minutes and is tried twice. Known DHT peers are kept for later torrents |
| File choice | With `select_files: true`, the job waits in `torrent_select` with `torrent_choice`; send indexes to `/torrent-files`. Padding (`attr` containing `p`) and 0-byte files are omitted; piece-count validation still checks the full declared torrent length, true 1-based `select-file` indexes are preserved, empty subfolders for omitted entries are not created, and torrents with zero non-empty, non-pad files fail clearly |
| Peers | HTTP/HTTPS trackers and web seeds (`url-list` and magnet `ws=`) route through TGDrive's loopback validating HTTP/`CONNECT` proxy (post-DNS and redirect-safe private-IP blocking); IP-pinned UDP trackers and IPv4 DHT stay direct. Mixed tracker lists skip unsafe or unreachable entries and proceed. See [peer discovery support](formats.md#torrents-and-magnet-links). |
| Stall | After five minutes without progress the job waits 5, 15 and then every 60 minutes and tries again. `source_stalled` is true and `retry_at` holds the next time. Waiting releases the download slot and all staging except pieces on disk. New data starts the waits over; 24 hours without new data fails the job |
| Peer connections | Peers receive at most 2 MiB/s while downloading unless an upload limit is set. Optional fixed port: [`TORRENT_PORT`](reference.md#remote-https-uploads) |
| Automatic retry | Typed timeout/network interruptions only; four total attempts with 15/30/60-second waits. Waiting releases the download slot while retaining staging and file selection |
| Terminal failures / manual retry | Permanent peer, disk or input errors need owner action. Verified pieces and already uploaded files are kept. Manual retry starts a fresh attempt budget. |
| Server restart | Unfinished imports and their unfinished files become Failed. Start a new import to continue. Already saved files remain available. |

<details>
<summary>Torrent metadata processing limits</summary>

Metadata decoding runs in an owned child with a 30-second parent deadline,
512 MiB address-space limit and 10 CPU seconds. Decoding also bounds tokens
(100,000), containers and entries per container (10,000 each), and total decoded
value bytes (16 MiB). Accepted output is at most 10,000 files, 12 MiB sanitized
metadata and a 4 MiB manifest. A file below the serialized input limit can still
be rejected for complexity. Cancellation drains the child; these are admission
limits, not a promise that a swarm has peers or that payload downloads will fit.

</details>

Phases run `torrent_metadata`, `downloading`, then `torrent_uploading`, with
`torrent_files: {total, completed}`. Cancelling keeps files already saved, so a
folder import can be partly filled. User steps:
[the user guide](guides/import.md#import-a-torrent-or-magnet-link).

## WebDAV

`/dav/` speaks WebDAV with names instead of IDs. It answers `404` until the owner
[turns it on](guides/webdav.md). It uses HTTP Basic with an app password and any user
name. Session cookies do not work here, and app passwords do not work on other routes.
Five wrong passwords from one address in five minutes give `429`, counted apart from
the website sign-in. A password that already worked from that address keeps working.
Without HTTPS it answers `403`, unless `COOKIE_SECURE=false`.

| Method | Behavior |
| --- | --- |
| `OPTIONS` | Class `1, 2`; `1` for read-only passwords |
| `PROPFIND` | `Depth: 0` or `1`. Without `Depth`, or with `infinity`, `403 propfind-finite-depth`. Large folders are sent in pages while they are read |
| `GET`, `HEAD` | Same ranges and `ETag` rules as [downloads](#shares-downloads-and-ranges). Always an attachment |
| `PUT` | Needs `Content-Length`, or `X-Expected-Entity-Length` from macOS; else `411`. `201` for a new file and `204` for a replaced one, when this server has the whole file. Supports `If-Match` and `If-None-Match`. No partial uploads |
| `MKCOL` | `405` if the name exists, `409` without the parent folder |
| `DELETE` | Moves to Trash |
| `MOVE` | `Overwrite: F` gives `412`; else the replaced item moves to Trash |
| `COPY` | `501` |
| `PROPPATCH` | Accepts the Windows file properties without keeping them; others get `403` |
| `LOCK`, `UNLOCK` | Accepted, not enforced |

XML bodies are limited to 64 KiB. Document types and entities are refused. The `ETag`
is the item's ID, because the content of a stored file never changes. It is the same
before and after Telegram has the file.

## Errors and retry discipline

Errors usually carry `detail` and sometimes a stable `code`, such as
`PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED`, `FOLDER_TREE_CONFLICT`,
`UPLOAD_OFFSET_CHANGED`, `TRANSFER_LIMIT_REACHED`, `BACKUP_PENDING` or
`RECOVERY_REQUIRED`. Match on codes,
not on message text.

Settings failures use `{detail, code}` with their stated HTTP status, including
`START_NEW_UNAVAILABLE`. Error envelopes vary across older routes.

| Status | Meaning | What to do |
| --- | --- | --- |
| 400 | Bad path, range, action or blocked URL | Fix the request |
| 401 | Not signed in or wrong password | Sign in |
| 403 | Share out of scope, foreign origin or demo restriction | Check access |
| 404 | Missing item, job, receipt or Telegram data | Refresh state |
| 409 | Conflict or confirmation needed | Read current state, then decide |
| 410 | Receipt or history expired | Start again |
| 413 | Too large | Use a smaller file or chunk |
| 415 | Wrong chunk content type | Send `application/octet-stream` |
| 422 | Invalid fields or empty file | Fix the request |
| 429 | Login throttle, too many password checks or visitor searches at once, too many counted visits or searches by one visitor, or too many unfinished transfers | Wait for `Retry-After` |
| 502 | Remote source failed | Retry later |
| 503 | Not ready or queue full | Wait for `Retry-After` |
| 507 | Not enough staging space | Free space or wait |

A client timeout does not mean server work stopped. After a timeout, read state
before replaying: the receipt offset for uploads, the job for completions and
deletions, the listing for bulk actions. Never log cookies, share tokens or
signed URLs.

Source of truth: [app.py](../tgdrive/web/app.py), [api_v1.py](../tgdrive/web/api_v1.py),
[request schemas](../tgdrive/web/schemas.py) and the
[frontend client](../website/src/shared/api.ts). Change them, this page and their
tests together.
