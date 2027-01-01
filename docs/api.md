# HTTP API reference

[Docs home](README.md) · [Configuration reference](reference.md) · [Architecture](architecture.md)

Use your drive from your own software: start with the example, then look up a route. For copying and
mounting with ready-made programs, [WebDAV](guides/webdav.md) is easier.

**What programs get wrong:**

- **Paths contain IDs, not names.** The top folder is `/`, an item is `/<folder-id>/<item-id>`. The
  `path` of a listed item is its **parent**: add `id` to address the item itself. An item with `path` `/` and
  `id` `abc` is `/abc`; with `path` `/abc` and `id` `def`, it is `/abc/def`.
- **A timeout does not mean that nothing happened.** Read the state before you send a request again, or
  give each start its own `client_request_id`, which makes a repeat safe until the server restarts.
- **`202` means accepted, not done.** Follow the [job](#jobs).
- **Compare `code`, never the text of `detail`.** Ignore fields that you do not know.
- **Trash ends the links to an item without asking,** and the old `/api/…` routes do not warn when an item gets
  into a shared folder. Use the `/api/v1/…` routes, and [ask first](#move-and-bulk-actions).

**On this page**

- [List files from your own software](#list-files-from-your-own-software)
- [Endpoint reference](#endpoint-reference)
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
  - [One file from an archive](#one-file-from-an-archive)
  - [Saved progress](#saved-progress)
- [Jobs](#jobs)
- [Owner Logs](#owner-logs)
- [Transfer history](#transfer-history)
- [Recent files](#recent-files)
- [Starred items](#starred-items)
- [Shares, downloads, and ranges](#shares-downloads-and-ranges)
- [URL imports and transfer routes](#url-imports-and-transfer-routes)
  - [Import several links at once](#import-several-links-at-once)
- [Torrent imports](#torrent-imports)
- [WebDAV](#webdav)
- [Errors and retry discipline](#errors-and-retry-discipline)

## List files from your own software

This prints the first page of **My Files**. You need Python 3 and your owner password. For a server, enter
its HTTPS address.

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

With one file in the drive, it prints:

```text
sample.txt
End of listing.
```

**More than 100 items?** Add `&limit=500`, and repeat the request with `next_cursor` as `cursor` (URL-encoded) until
it is `null`. Keep the other parameters the same. If the folder changes meanwhile, an item can be missing or appear
twice.

[More about lists](#listing-and-metadata) · [What an error means](#errors-and-retry-discipline)

## Endpoint reference

| Access | What the request needs |
| --- | --- |
| Public | Nothing |
| Owner | The `tgdrive_session` cookie from [signing in](#session-configuration-health-and-assets) |
| Share | The token of a link in `auth`, and after a password also the cookie of the unlock |

## Conventions and authentication

- Bodies are JSON unless a route says raw bytes or multipart. The older `/api/...` routes keep working.
- **Only your own origin may change something.** Browsers on other websites get `403`: a foreign `Origin`,
  or `Sec-Fetch-Site: cross-site` without one. There is no CORS mode. Programs without these headers work.
- Dates are ISO strings. Unix seconds are used for `expires_at` of an upload, times of jobs, and
  `updated_at` of saved progress.
- A `client_request_id` has 16–128 letters, digits, `-` or `_`.
- Bodies have a size limit. Above it, you get `413`:

| Request | Limit |
| --- | --- |
| JSON | 64 KiB |
| Folder tree, move, copy, bulk, active links, ZIP creation | 4 MiB |
| [Several links](#import-several-links-at-once) | 2 MiB |
| Numbered transfer history, cancelling several jobs | 256 KiB |
| One upload chunk | 8 MiB |

## Session, configuration, health, and assets

| Method and route | Access | Purpose | Notes and errors |
| --- | --- | --- | --- |
| `GET /api/config` | Public | `status`, `max_file_size`, `timezone`, `recovery_only`, `demo_mode`, `demo_read_only`, `demo_admin`, `demo_open` | `no-store` |
| `POST /api/checkPassword` | Public | `{"pass": "..."}` signs in and sets the cookie | `401` wrong password; `429` after five failures per IP (IPv6: per /64) in five minutes, or `LOGIN_BUSY` when other sign-ins take too long |
| `POST /api/logout` | Cookie | Revokes the session and clears the cookie | |
| `POST /api/demo/session` | Public | Starts or extends a visit to an open demo and sets the cookie. `renew_after` is when to call again, in seconds | `404` unless the demo is open; `429 DEMO_BUSY` after 60 visits per IP (IPv6: per /64) in five minutes. Keeps an existing session |
| `GET /api/v1/session` | Public | `{"authenticated": bool}` plus demo permission fields | `no-store` |
| `GET /api/v1/status` | Owner | Connections, capacity, catalog revision, latest backup, client health, `telegram_issues`, `temporary_data` | `temporary_data: true` means that an update of the container would delete `DATA_DIR`. Does not ask Telegram |
| `POST /api/v1/backup` | Owner | Requests an immediate backup or retries pending publication | `200` with `saved`: `main_channel: true`, and `backup_channel` as `true`, `false` (paused, waits or failed; it gets the backup later) or `null` (not set up). `202` with `saved: null` if it runs longer than 25 seconds: it is done when `recovery.last_success_at` in the status is newer, or ask again. `409` during recovery; `503` with the reasons if no channel confirmed it |
| `POST /api/v1/backup/use-this-drive` | Owner | `{"message_ids": [...]}` accepts the pinned backups of another installation that `recovery.pin_conflicts` in the status names. TGDrive then makes a new backup and pins it above them. Deletes nothing | `409` if something else is pinned meanwhile: read the status again |
| `GET /health/live` | Public | `200` when HTTP answers | For the Docker health check. Stays `200` when Telegram or MongoDB is away |
| `GET /health/ready` | Public | `200` when MongoDB, drive admission and Telegram are ready | `503` otherwise. **Use this one for monitoring** |
| `GET /healthz` | Public | `200` when the server can show its pages. Does not check MongoDB or Telegram | `status`: `ok`, `starting` or `recovery`. While `starting`, API routes and `/file` answer `503 STARTING` with `Retry-After` |
| `GET /`, `GET /stream`, `GET /embed` | Public | App, standalone player and embed shells | Data requests still check access |
| `GET /assets/…`, `/static/…`, `/third-party/…` | Public | Frontend and player assets | |

**Demo mode** (only for a [public showcase](configuration.md#public-demo-mode), never for your own drive). A script needs `POST /api/demo/session` first; no other route starts a visit. Visitors get:

- `403 DEMO_MODE_READ_ONLY` for writes under `/api/v1/settings`, `/api/v1/replica`,
  `POST /api/v1/backup` and `/use-this-drive` below it, `POST /api/v1/preloads/clear` and `GET /api/v1/replica/file`
- `403 DEMO_FILES_READ_ONLY` for changes to Demo Files (ID `tgdrive-demo-files`)

They can start a [speed check](#speed-check), but not stop one.
[Who may do what](architecture.md#demo-access-boundaries)

## Independent channel backup and recovery

All routes are **Owner**. Send keys and tokens in the body or a header, never in the address.
[Steps for people](backup-recovery.md) · [How it
works](architecture.md#independent-backup-pacing-and-verification)

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `GET /api/v1/replica` | Configuration, phase, revisions, progress, retry guidance and any recovery candidate | `missing_files`: files whose Telegram messages are gone. `uncopied_files`: files that the newest restore point has no copy of. Both have an exact `count` and the first 20 `files` (`id`, `name`, `reason`). `restore_test`: the weekly test of the pinned backup. `work_seconds`: processor time of the last backup, which sets the time until the next. `backup_discovery_unconfirmed`: the check of the channel at the start found neither a clean setup nor a backup; `error.detail` has the reason. `data_directory_warning`: an update would delete `DATA_DIR`. Never returns tokens or the key |
| `POST /api/v1/replica/configure` | `channel_id`, `bot_token`, `independent_accounts: true`: set up a backup channel | Needs a separate private channel and bot |
| `POST /api/v1/replica/action` | `action`: `sync`, `pause`, `resume`, `retry` or `disable` | |
| `GET /api/v1/replica/file` | Download the newest usable backup on this server as `tgdrive-backup.tgdb`, confirmed or not | `404` if there is none; `409` if the file is unsafe (link, permissions, type) or does not match its checksum. Not for demo visitors |
| `GET /api/v1/replica/report` | Status report with up to 1,000 names of missing files | No secrets, but **private names and IDs** |
| `POST /api/v1/replica/import` | Raw `application/octet-stream` recovery bytes; optional `X-TGDrive-Source-Channel`, `X-TGDrive-Bot-Token`, and `X-TGDrive-Recovery-Key` (64 hex characters) for a backup from 2.0, 2.1 or 2.2 | Returns a candidate and does not activate it. `413` above 2000 MiB; `415` wrong content type; `422 RECOVERY_FILE_INVALID` damaged; `507` no disk space; `409` with a code for a wrong key, an old format or too few resources. Not for demo visitors |
| `POST /api/v1/replica/restore` | Restore the backup found in the storage channel at startup | Restart when asked. Refused for demo visitors |
| `POST /api/v1/replica/recover` | Three steps: `source_channel` + `bot_token` to inspect; `target_channel` + `target_bot_token` + `confirm_channel` (optional `catalog_only`) to copy; `activate: true` + `confirm_channel` to switch | Wrong confirmation or an incomplete candidate can't activate |
| `POST /api/v1/start-new` | **Does nothing:** a drive can't be emptied in place | Always refused, for a correct request with `409 START_NEW_UNAVAILABLE`. [Start a new drive](backup-recovery.md#start-a-new-drive) |

**Is the drive protected?** Read `recovery.summary` in `GET /api/v1/status`. `recovery.state: "protected"`
only says that MongoDB works and belongs to this TGDrive, not that a backup is in Telegram.

`recovery.summary` says what could be restored if MongoDB were lost now, from either kind of backup:

| Field | Meaning |
| --- | --- |
| `restore_point_at`, `restore_point_revision` | The newest confirmed backup in Telegram, or `null` and `0` |
| `unprotected_changes` | Catalog changes since then |
| `late` | Changes have waited for more than twice the backup interval |
| `restore_test` | The last weekly test: `checked_at`, `ok`, `revision`, `files`, `error` |
| `error`, `needs_attention` | The current problem, and if the owner should look. A backup channel that only waits is no problem while the main channel has every change, unless it is late by twice the backup interval |

- `recovery.last_success_at` is the newest confirmed backup in either channel.
  `recovery.independent_backup` is the backup channel alone: `enabled`, `phase`, `protected_revision`,
  `last_success_at`, `error` (with `retry_at` while it waits), or null fields when it is off. It is up to date
  only with a protected phase, a date, no error, and a `protected_revision` not older than the drive's.
- `backup` lists the main channel's history, newest first, and can be empty. An old `unverified` row does not
  mean that a file is damaged or that the backup channel failed. `pin_verified_at` is the time of a check, not
  a promise for now.
- `backup_file_available` says if `GET /api/v1/replica/file` has something to send.

| Code | Meaning |
| --- | --- |
| `BACKUP_KEY_MISMATCH` | The key does not fit, or the encrypted file was changed. Both look the same |
| `RECOVERY_FILE_INVALID` (`422`) | Cut off or damaged content |
| `ACTIVATION_RESOURCE_LIMIT` | A saved activation is too large for this server. The input is kept, and TGDrive does not start an empty drive over it. [Limits](backup-recovery.md#restore-after-losing-mongodb) |
| `REPLICA_MONGODB_UNAVAILABLE` | MongoDB is away. TGDrive tries again at `retry_at` and keeps the waiting backup |
| `REPLICA_MONGODB_FAILED` | A problem of the configuration or the ownership. The waiting backup is kept |

## Owner connection management

All routes are **Owner**. Tokens can be written, never read. These routes can't change the storage channel or
the owner password. [What happens to running work](architecture.md#connection-management)

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `GET /api/v1/settings` | Redacted configuration, running clients, job/catalog `stats` and recovery state | Never calls Telegram |
| `PATCH /api/v1/settings` | `expected_revision`, optional `api_id`, `api_hash`, `clients` (the full desired list), `main_bot` (`credential`, `enabled`, `cancel_imports`) | `409 SETTINGS_CONFLICT`, `409 SETTINGS_BUSY`, `409 MAIN_BOT_IMPORTS_PENDING`, `409 REPLICA_SAME_BOT`, `422 SETTINGS_INVALID`, `422 CHANNEL_RIGHTS`, `503 SETTINGS_PREFLIGHT_FAILED` |
| `POST /api/v1/settings/refresh` | Re-check saved accounts and channel access in the background | `202` |
| `GET`, `PATCH /api/v1/settings/bot-mode` | Bot import `folder_path`, `site_url`, `encrypt` and `avoid_temporary_copies` | `no-store`. `PATCH` changes only the fields sent. `main_bot` has its `state`, `error` and names. `allowed_users` is `null` for public demo visitors |
| `PUT /api/v1/settings/bot-mode/allowed-users/{user_id}` | Add an Allowed User: optional `name`, up to 64 characters | Returns the settings. The first change saves the list, which then replaces `TELEGRAM_ADMIN_IDS` |
| `PATCH /api/v1/settings/bot-mode/allowed-users/{user_id}` | Change an Allowed User's nickname: optional `name` | Returns the settings. `404` if they are no longer allowed; it never adds anyone |
| `DELETE /api/v1/settings/bot-mode/allowed-users/{user_id}` | Remove an Allowed User and stop their queued imports | Returns the settings; repeating it is harmless |
| `GET`, `PATCH /api/v1/settings/webdav` | Whether [WebDAV](#webdav) is `enabled`, and its app `passwords` | `no-store`. Never returns a password. Demo visitors get `available: false` and no passwords |
| `POST /api/v1/settings/webdav/passwords` | Create an app password: `name` up to 64 characters, optional `read_only` and `folder_id` | `201` with the settings, its ID as `created` and the `password`, only this once. `400 WEBDAV_FOLDER_INVALID` for missing/trashed folder. `409 WEBDAV_PASSWORD_LIMIT` above 20 |
| `DELETE /api/v1/settings/webdav/passwords/{password_id}` | Revoke an app password at once, also for running requests | Returns the settings. `404 WEBDAV_PASSWORD_NOT_FOUND` |
| `POST /api/v1/settings/premium-login/start` | `expected_revision`, `phone`, `label` | Returns `challenge_id`; FloodWait sets `Retry-After` |
| `POST /api/v1/settings/premium-login/verify` | `challenge_id` plus `code` or `password` | `410 TELEGRAM_LOGIN_EXPIRED` |
| `DELETE /api/v1/settings/premium-login/{challenge_id}` | Cancel an unfinished login | |

**`clients` is the full list.** A row that you leave out is removed. Keep the `id` of an existing row, and leave
out `credential` to keep its token. At most 50 rows, at least one enabled bot, `label` 1–80 characters. Errors of
an account: `TELEGRAM_CREDENTIALS_REVOKED`, `TELEGRAM_CHANNEL_ACCESS`, `TELEGRAM_ACCOUNT_REMOVED`.

**`main_bot`** has `state` (`connected`, `reconnecting`, `credentials_revoked`, `missing_permissions`,
`unavailable`, `off`, `not_configured`), `error` with what to fix, `display_name`, `username`, `checking`, `saved`
(false while `MAIN_BOT_TOKEN` counts) and `storage_client_id` if it is also a row in `clients`.

- To change it, send `credential`, `enabled` or both. What you leave out stays. A token for the same bot also
  updates its row, and the other way round.
- **Turning it off or changing to another bot cancels its `pending_imports`.** You get
  `409 MAIN_BOT_IMPORTS_PENDING`, and nothing changes, until `cancel_imports` is at least that number.

`revision` is the saved configuration, `applied_revision` the running one in `active_clients`. The saved rows
show live health only when both are equal. Match rows by `id`.

## Listing and metadata

| Method and route | Access | Purpose | Notes and errors |
| --- | --- | --- | --- |
| `POST /api/getDirectory` | Owner, Share | `{"path", "auth", "cursor"}`: folder contents keyed by child ID | Special paths: `/trash`, `/search_<q>` (at most 500 results), `/share_<folder-id>`. The owner gets the whole folder at once, so prefer the next route. A share gets up to 1,000 items with `total` and `next_cursor` |
| `GET /api/v1/nodes` | Owner | `parent_id` (default `/`), `limit` (1–500; default 100), `sort` (`name`, `size`, `type`, `date`; default `name`), `order` (`asc`, `desc`; default `asc`), optional `type` filter, then one of `cursor` (up to 16,384 characters), `offset` or `around` (an item ID, up to 64 characters) | `{items, total, offset, next_cursor}`, `folder` on pages without a cursor, and `index` with `around`. `next_cursor` is `null` on the last page. `422` for a wrong cursor or mixed paging; `404` if the `around` item isn't there |
| `GET /api/v1/shared/nodes` | Share | `auth` (1–512 characters) plus the same parameters as `/api/v1/nodes` | As above, with `share_home` and without `starred`; breadcrumbs start at the shared folder. `403` invalid link, a folder outside it, or an `around` item that isn't there; `409` during recovery; `422` wrong paging |
| `GET /api/v1/search` | Owner | `q` (1–255), `offset`, `limit` (`25`, `50` or `100`; default 50), `sort` (`name`, `date`, `size`), `order` | Finds the start of words, not in Trash. `{items, total, capped, has_more, next_offset}`; `422` for other limits |
| `GET /api/v1/shared/search` | Share | `auth` plus the same parameters as `/api/v1/search` | Searches the whole folder of the link and counts only that. As above, with `share_home`, without `starred`. `403` invalid link or a link to one file; `409` during recovery; `429` with `Retry-After` when busy or [too many searches](reference.md#security-and-privacy); `503 SEARCH_TOO_SLOW` after 10 seconds |
| `GET /api/v1/trash` | Owner | Top-level Trash items, optional `q` | Pending deletions are hidden. See [Starred and Trash pagination](#starred-and-trash-pagination) |
| `POST /api/v1/folders` | Owner | `{"path", "name"}` | Creates a folder under `path` |
| `POST /api/v1/nodes/rename` | Owner | `{"path", "name"}` | Renames a file (preserving extension) or folder |
| `POST /api/createNewFolder` | Owner | `{"path", "name"}` | Older name of `POST /api/v1/folders` |
| `POST /api/renameFileFolder` | Owner | `{"path", "name"}` | Older name of `POST /api/v1/nodes/rename` |
| `POST /api/trashFileFolder` | Owner | `{"path", "trash": bool}` | **Does not warn about a shared folder.** Use the bulk route |
| `POST /api/deleteFileFolder` | Owner | `{"path"}` of a top-level Trash item | `202` with a deletion job ID |

**A row** has `id`, `name`, `path` (its parent), `size`, `type` (`folder` or `file`) and `upload_date`, and if it
applies `starred`, `part_count` (Telegram parts of a file), `thumbnail_version` and `shared`.

- The `type` filter is `folder`, `media`, `docs`, `audio` or `other`, as in My Files. Folders come first.
- `cursor` is faster than `offset` in a large folder. `total` is counted for the first page only.
- `around` starts the page at one item, to open a link to a file in a large folder. `index` is its position.
- `folder` is the record of the folder with its `breadcrumbs`.

Rows never contain message IDs or
checksums. A file with a stored thumbnail also has `thumbnail_version`, an opaque
value that changes with it. For the owner, `modified_at` is the file's own date, if
the program or browser that uploaded it sent one. Sorting by date uses `upload_date`.

For the owner, an item that an active link covers has `shared: {"by", "expires_at"}` in folders, search, Recent
and Starred. `by` is `link` for its own link, or `folder` if only a folder above has one. `expires_at` is the end
of the last of these links, or `null` for never.

**Search looks at no more than 1,000 matches.** With more, `capped` is true. Names that start with the search text
are always among them.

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

`201` returns the `root` item and `folders`, a map from relative path to full ID path. If the name exists, the new
folder gets a number; nothing is merged.

**Save the request ID before you send it.** The same ID and content return the same folders, also after a restart
and after a move of the destination. With other content, or when a prepared folder was moved, renamed or trashed,
you get `409 FOLDER_TREE_CONFLICT`.

## Move and bulk actions

| Method and route | Access | Body | Notes and errors |
| --- | --- | --- | --- |
| `POST /api/v1/nodes/move` | Owner | `paths`, `destination`, `conflict` (`keep_both` or `skip`), `allow_public_exposure` | Cycles rejected; no overwrite |
| `POST /api/v1/nodes/copy` | Owner | `paths`, `destination`, `allow_public_exposure`, `client_request_id` (optional, 16–128 characters) | `{items, job}`. `200` with the new items, or `202` with a job for more than 1,000 files and folders. A taken name gets a number |
| `POST /api/v1/nodes/bulk` | Owner | `paths`, `action` (`trash`, `restore`, `delete`), `allow_public_exposure` | Delete returns `202` with job IDs; poll them |
| `POST /api/v1/nodes/active-links` | Owner | `paths` | `{"active_links": 2}`: active links to these items and everything inside them. Trash revokes them without asking |

At most **1,000** `paths` in one request, else `422`.

- **All or nothing:** move, copy, trash and restore change every item of a request or none. Only a copy job works in
  steps: if it stops, what it copied stays, and a retry adds the rest. The same `client_request_id` does not copy
  twice. A copy sends nothing to Telegram ([why](adr/0008-copies-share-telegram-messages.md)).
- **`409 PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED`:** a move or copy would put an item under an active link that did not
  cover it before, or a restore goes into a shared folder. Ask the owner, then repeat with
  `allow_public_exposure: true`.
- **Permanent deletion can't be cancelled.** The `202` answer has a job ID for each accepted item, and
  `status: "error"` for each item whose job did not start and that stays in Trash.
  [Its Telegram messages stay](guides/files.md#why-permanent-deletion-keeps-the-telegram-files).

## Performance, cache inventory and preparation

All routes are **Owner**. [Meaning of the timings](performance.md#find-out-what-is-slow) · [The rules behind the
values](performance.md)

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `GET /api/v1/settings/performance` | The owner's settings, their defaults, `auto_resource_limits` and `auto_free_space_reserve` | The values that TGDrive chose are in `tuning` of `/api/v1/performance` |
| `PATCH /api/v1/settings/performance` | `timezone`, `auto_preload`, `max_concurrent_transfers` (`1–64`, or `null` for automatic), `upload_split_mib`, `cache_ttl_seconds` and nullable `cache_disk_limit_bytes`, `cache_memory_limit_bytes`, `staging_limit_bytes`, `stream_memory_limit_bytes`, `protected_free_bytes`, `upload_limit_bytes_per_second`, `download_limit_bytes_per_second` ([bounds](reference.md#performance-and-cache-settings)) | Send the `ETag` as `If-Match`, and an old one gets `409`. Unknown and [managed](reference.md#performance-and-cache-settings) names get `422` |
| `GET /api/v1/performance` | Live accounts, queues, `traffic`, `server`, `drive`/`database` readings, `management_stats`, `tuning`, `diagnosis` and [`timings`](performance.md#find-out-what-is-slow) | `include` returns only the named sections, with commas (`bandwidth`, `cache`, `database`, `diagnosis`, `drive`, `management_stats`, `server`, `telegram`, `timings`, `traffic`, `tuning`; `422` for others). `cache_usage` is `cache` without its list of files. `history_since` (Unix seconds) returns only newer samples; they are lost with a restart. `database` is up to a minute old. `tuning` has the measured `server`, the chosen `sizes`, memory for `helpers` and `torrents`, and `limited_by`: what holds work back now (`cpu`, `memory`, `helpers`, `stream_memory`, `telegram`, `transfers`, `speed_limit`) |
| `GET /api/v1/performance/history` | `start`, `end` (Unix seconds, within 31 days): up to 360 bins plus lifetime `totals` | `422` bad range; `503` storage unavailable. Don't add the totals together |
| `GET /api/v1/preloads` | Cached files, coverage as `[start, end)` intervals and jobs | |
| `POST /api/v1/preloads` | `{"path"}`: preload a file | Refused if the whole file does not fit into the memory or disk cache |
| `POST /api/v1/preloads/clear` | **`{}` clears the whole cache.** `{"file_id"}`, from the list of `GET /api/v1/preloads`, clears one file | Originals stay in Telegram |
| `POST /api/v1/preloads/{job_id}/cancel` | Cancel a preload | Keeps work other readers still need |

<a name="speed-check"></a>

The [speed check](performance-tuning.md#run-a-speed-check) has its own routes.

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `GET /api/v1/speedcheck` | `phase` (`idle`, `running`, `finished`, `failed`, `cancelled`), the current `step`, `steps_done`, `steps`, `progress` (0 to 1, only while it runs), `limits` of a `normal` and a `small` check on this drive (`seconds` for each account, `most` data each way in total, and how long it `takes`, as text), `detail`, the last `report` and its `report_age_seconds` | After a restart, the report comes from a file and has no browser readings |
| `POST /api/v1/speedcheck` | Start a check. Optional: `{"telegram": true, "small": false, "browser": {"answer_ms", "download_mbps", "upload_mbps"}}` | `202`; `409` with `SPEED_CHECK_RUNNING` or `SPEED_CHECK_PAUSED` (a restore, recovery or restart) |
| `POST /api/v1/speedcheck/cancel` | Stop the check and remove its test files | Answers when they are removed |
| `GET /api/v1/speedcheck/report` | The last report as a file; `format=markdown` or `format=json` | `404` before the first result |
| `GET`, `POST /api/v1/speedcheck/browser` | Test bytes for the connection between browser and server: `size` up to 16 MiB down, a body up to 4 MiB up | Nothing is stored |
| `GET`, `POST /api/v1/speedcheck/local` | Used by `python -m tgdrive.speedcheck` on the server | Only from the same machine and not through a proxy, with a short-lived token from a private file in `DATA_DIR`; otherwise `403` |

A `report` has a `summary`, the `slowest` part, `notes`, and:

- `stages`: one entry for each part, with `value`, `unit`, `result` (the value as text),
  `verdict` (`good`, `slow`, `problem`, `skipped`), `target`, `detail`, `advice` and `link`.
  - `file`, only for `telegram_upload` and `telegram_download`: the `value` in Mbps of a test
    that works like a file of 1 GB, how many `accounts` shared it, and how many are
    `connected`. The `value` of the part itself is the average of single accounts.
  - `accounts`, for the same parts: `label`, `value`, `result`, `problem` and `note` (much
    slower than the others, or slowed down by Telegram) of each account.
  - `previous`, only after a clear change since the last check of the same size: `value`,
    `result` and `better`.
- `answers`: what the readings mean, each with `id` (`upload`, `download`, `video`,
  `viewers`, `start`), `label`, `result` and `reason`. An answer without its readings is
  missing.

Visitors of a public demo share one check of the server:

- `POST /api/v1/speedcheck` always answers `202`. It joins a running check, returns the last one for 15 minutes, and
  starts a new one only after that, always the small one with Telegram.
- Their own connection, sent as `browser` in that request or as `answer_ms`, `download_mbps` and `upload_mbps` to
  `GET /api/v1/speedcheck` and `/report`, appears only in that answer. It is not stored.
- The report leaves out the connection of others, `readings`, `previous`, the `problem` of an account, and the
  versions of Python and MongoDB. `detail` of the state is empty.
- `/speedcheck/browser` allows 8 MiB down and 2 MiB up (`413`), 10 seconds, two
  requests at a time for all visitors (`429 SPEED_CHECK_BUSY`) and 30 per IP (IPv6: per
  /64) in five minutes (`429 SPEED_CHECK_LIMIT`). Both have `Retry-After`.
- `POST /api/v1/speedcheck/cancel` answers `403 DEMO_MODE_READ_ONLY`.

**How old is a value?** Compare `reported_at` with `server.sampled_at`, `resource_summary.sampled_at`,
`drive_sampled_at`, `management_stats.staging_sampled_at` and `management_stats.disk_sampled_at`.
`management_stats.staging_reserved_bytes` is null if it can't be measured.

**`diagnosis`** looks at the last 30 seconds: `unavailable` without a sample from the last 15 seconds, `observing`
until there are six seconds of them, then `active` or `idle`. It sees queues at Telegram, accounts that must wait, and
full stream memory. Several can be true at once, and none is a full analysis: for that, use the speed check.

<a id="zip-archive-jobs"></a>

## Archive jobs

| Method and route | Access | Body | Result |
| --- | --- | --- | --- |
| `POST /api/v1/archives` | Owner | `paths`, `destination`, `name` | `{id, job}` for a ZIP job |
| `POST /api/v1/archives/extract` | Owner | `path`, `destination`, `folder_name` (`null` extracts in place) | `{id, job}` for an extract job |
| `POST /api/v1/pdfs/password` | Owner | `path`, `destination`, `operation` (`add`, `change`, or `remove`), `password` (current), `new_password` | `{id, job}` for a separate PDF copy |

All three accept `allow_public_exposure`, the first two an optional `password`. If a job reports
`archive_password_required`, send the `password` with the [retry](#jobs).
[Formats](formats.md#archive-extraction)

After the check of the archive, an extract job has `archive_files`, also later in the
[history](#transfer-history):

- `total`: files that the job saves to the drive
- `saved`: files saved so far
- `skipped`: entries left out, by reason (`empty`, `link` or `special`). It is `{}` when
  nothing was skipped

**PDF passwords:** `change` and `remove` need the current one, `add` and `change` a new one. TGDrive does not save
them, so send them again with a retry. The PDF can have 256 MiB, and the result 4 MiB more than the original.

| Limit | Value |
| --- | --- |
| ZIP creation | No compression. With a password: AES-256 |
| Disk space | From the same space as uploads. Extraction needs room for the archive and its files together |
| Entries | At most 1,000 files and folders, for creating and extracting. Folders that only appear in a path count too |
| Paths | At most 64 components and 4,096 characters. [Name conversion](formats.md#archive-extraction) |
| Early check | For a ZIP from 8 MiB, names, limits, compression and a missing password are checked before the download from Telegram |
| Metadata | 4 MiB for the plan of the job, 8 MiB for the directory of a ZIP |
| Concurrency | One job for each CPU core, at most 16 and at most **Concurrent transfers**. They do not take places from uploads, and wait while memory is low |
| Left out | Empty files, links and special files. They still count as entries. The job fails if no file is left |
| Failed files | The others go on, and **Retry** uploads only the rest. Five failures in a row stop the job |
| Memory and time | 512 MiB (less on a small server) and 600 seconds of processor time, in a process of its own. This also refuses some valid archives |

A failed job keeps its files on the server for **Retry**: cancel it to free the space. **After a restart, start
unfinished archive and PDF jobs again.** What they had saved stays in My Files, and `archive_files.saved` counts it.
[How they work](architecture.md#archive-jobs)

## Resumable browser receipts

All routes are **Owner**. This is TGDrive's own protocol, not tus.

1. Create a receipt. The answer has `id`, `chunk_size`, `offset`, `total_size`, `state` and `expires_at`.
2. Send chunks of exactly `chunk_size` (8 MiB), only the last one smaller, one after another, each with its
   `Upload-Offset`. An offset is always the start of a chunk; a wrong one gets `409 UPLOAD_OFFSET_CHANGED`.
   To save time, you may start the next chunk when all bytes of the last one are sent. If it overtakes that one, it
   gets this `409` too, and you send it again.
3. When the offset equals `total_size`, call `complete` and follow the [job](#jobs). Keep your file until the job is
   `completed`.

**No answer? Read the offset** with `GET` (`offset`) or `HEAD` (`Upload-Offset`), then go on from there. After a
restart of the server it can be lower than the last one that you saw, and the first answer can take longer, because
TGDrive checks what it has.

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `POST /api/v1/uploads` | `name`, `parent_id`, `total_size`, optional `folder_upload`, `client_request_id`, `replaces_upload_id` and `modified_at` (the file's own date; ignored if it cannot be true): create a receipt | `201`; `409 UPLOAD_REQUEST_CONFLICT`; `413` too large; `429 TRANSFER_LIMIT_REACHED` too many unfinished transfers; `507` no staging space |
| `GET /api/v1/uploads/{upload_id}` | Current receipt with chunk checksums | `410` for an expired or interrupted receipt |
| `HEAD /api/v1/uploads/{upload_id}` | `Upload-Offset`, `Upload-Length` headers | An interrupted receipt returns `410` with `Upload-Error: UPLOAD_INTERRUPTED` |
| `PATCH /api/v1/uploads/{upload_id}` | Raw `application/octet-stream` chunk with `Upload-Offset` | `204`; `409 UPLOAD_OFFSET_CHANGED`; `413` chunk above 8 MiB; `415` wrong content type; `422` invalid offset/chunk; empty `499` on a disconnected chunk body |
| `POST /api/v1/uploads/{upload_id}/complete` | Hand the file to a server job | `202 {id, job}`; repeats return the same job. `409` if the folder is unavailable; `429 TRANSFER_LIMIT_REACHED` keeps the received bytes |
| `POST /api/v1/uploads/{upload_id}/cancel` | Cancel the receipt | |

- **Creating twice:** send `client_request_id`. A repeat from the same sign-in returns the open receipt. With
  another name, size or destination it gets `409 UPLOAD_REQUEST_CONFLICT`. A cancelled, expired or interrupted
  receipt is replaced.
- **Expiry:** `UPLOAD_SESSION_TTL_SECONDS` without a new chunk, 24 hours by default.
- **Too many:** 1,000 unfinished transfers, with open receipts. Then every new transfer gets `429` and
  `Retry-After`. Failed ones do not count.
- **Interrupted:** if the server lost the received bytes, all requests get `410 UPLOAD_INTERRUPTED`. Create a new
  receipt, with the old ID in `replaces_upload_id`. When the new upload is a job, the failed one becomes
  `cancelled` with the phase `replaced` and `replaced_by`; in a folder upload it is hidden. This needs the same
  name, size and destination.
- **Folders:** [prepare the folders](#atomic-folder-preparation) first. Use the same `client_request_id` as
  `folder_upload.id`, and the returned paths as `folder_upload.root_path` and `parent_id`. The upload follows if
  the folder is moved meanwhile.

[What is saved when](architecture.md#from-a-browser-to-one-drive-file)

## Previews and media

Access is **Owner** or **Share**: send `path` and, for a link, `auth`, as for `/file`. With `auth`, the rights of
the link count, also for a signed-in owner. Access is checked for every answer, also for cached ones and `304`. If
the messages are gone from Telegram, you get `404 TELEGRAM_FILE_MISSING`.

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `GET /api/v1/preview` | `kind`: `text`, `pdf`, `video`, `archive` or `unsupported` | [Text preview limits](formats.md#file-previews) |
| `GET /api/v1/books` | Contents of a ZIP, TAR, 7z or RAR | Entries have `name`, `directory`, uncompressed `size` and `encrypted`. One that can't be opened alone has `problem`, a sentence, and `packed: true` if extracting helps. `incomplete: true`: only the start of a long TAR or RAR is listed. `415` or `422`: no list. [Formats](formats.md#tar-7z-and-rar-without-extraction) · [Limits](architecture.md#pdf-and-zip-preview-internals) |
| `GET /api/v1/archive-entry` | One file out of an archive, without extracting the rest | `entry` is the exact `name` from the listing. [Details](#one-file-from-an-archive) |
| `GET /api/v1/media` | Original metadata and stored image variants | `/file?quality=<id>` selects an image variant. Unsupported IDs return `404` |
| `GET /api/v1/thumbnail` | Cover JPEG up to 128 KiB | `204` none; `304` unchanged; `503 THUMBNAIL_BUSY` with `Retry-After: 5` |
| `GET /api/v1/poster` | Stored video poster up to 1 MiB | `204` none; `304`; `503 POSTER_BUSY` with `Retry-After: 5` |
| `GET /api/v1/storyboard` | One JPEG up to 1 MiB with up to 100 pictures from the whole video, for the seek bar and chapters | `X-Storyboard-*` headers: columns, rows, count, seconds between pictures, tile size (240 × 150). `204` none or an old shape; `304`; `503 STORYBOARD_BUSY` with `Retry-After: 5` |
| `GET /api/v1/file-status` | `request_id`: queue estimate, size, `phase`, `retry_after`, and `started` once TGDrive had bytes to send | `code` is `TELEGRAM_QUEUE_FULL` after a `503` from `/file`, or `TELEGRAM_FILE_MISSING` with `detail` after its `404` |
| `GET /api/v1/settings/thumbnails/rebuild` | Owner: latest rebuild run | |
| `POST /api/v1/settings/thumbnails/rebuild` | Owner: `{"confirmed": true}` starts a rebuild; optional `mode` is `missing_or_failed` (default) or `force` | `202`; reuses a running one |
| `POST /api/v1/settings/thumbnails/rebuild/pause`, `POST /api/v1/settings/thumbnails/rebuild/resume` | Owner: pause the rebuild, or continue it | `503` when the media tools are unavailable |
| `POST /api/v1/settings/thumbnails/rebuild/cancel` | Owner: stop the rebuild | |

### One file from an archive

`GET /api/v1/archive-entry?path=<archive>&entry=<name>` works for files in a ZIP that are stored or use Deflate,
and for stored files in a plain TAR, 7z or RAR. It is always a download, as `application/octet-stream` except for
PNG, JPEG, GIF, WebP and AVIF. Ranges are not supported. `preview=1` gives it the priority of a preview.

| Answer | Meaning |
| --- | --- |
| `415` | Encrypted, a link, another compression, or larger than 64 MiB and packed more than 200 times |
| `422` | Damaged, or no file with this name in the part that TGDrive can list |
| `503` with `Retry-After` | Busy |
| The connection closes before `Content-Length` | **The file is damaged.** TGDrive holds back the last piece until the checksum fits. A TAR has no checksums, so there only the length is checked |

### Saved progress

Only for the owner and the demo administrator, never with a link or for demo visitors: these must keep their
position in the browser. Answers are `no-store`.

| Method and route | Body | Result |
| --- | --- | --- |
| `GET /api/v1/files/{file_id}/progress?kind=video\|pdf` | — | `progress` is null or contains `position_seconds`, `duration_seconds` and `updated_at` (`video`, also for audio files) or `page_number`, `page_count` and `updated_at` (`pdf`) |
| `GET /api/v1/files/{file_id}/progress/session?kind=video\|pdf` | — | `generation` is opaque or null |
| `POST /api/v1/files/{file_id}/progress/session?kind=video\|pdf` | `expected_generation` (including null) | Starts a writer and returns `session_id`, `generation`, current `progress` and `save_interval_seconds` |
| `PUT /api/v1/files/{file_id}/progress?kind=video\|pdf` | `session_id`, increasing `sequence`, video (`position_seconds`, `duration_seconds`) or PDF (`page_number`, `page_count`), optional `final` | Saves progress; a final save closes the writer |
| `POST /api/v1/progress/summaries` | `{"kind": "video" \| "pdf", "file_ids": [...]}` (`kind` defaults to `"video"`; 0–128 entries before deduplication) | `progress` maps eligible file IDs to saved progress; unsaved, missing, trashed or non-matching items are omitted, and so are audio files |

**One device writes at a time.** Read `generation`, then start a session with it. A `409` means that another device
started meanwhile: read again. A newer session ends the older one. A `PUT` with an old `sequence` or from an ended
session gets `409`; sending the same one again is fine. Save every five seconds (`429` with `Retry-After` if
sooner); the save with `final` may come at any time. Positions must lie within the length. For a PDF, `1 <=
page_number <= page_count <= 10000`.

Error codes start with `VIDEO_PROGRESS_` or `PDF_PROGRESS_`: `OWNER_ONLY` (`403`), `REOPEN_REQUIRED`,
`SESSION_CHANGED`, `SEQUENCE_STALE` (`409`), `RATE_LIMITED` (`429`). Positions are in backups, but saving one does
not start a backup.

**Thumbnails** are `private, no-cache`. With `version`, the `thumbnail_version` of the row, the owner gets an
answer that the browser can keep for a year. No image request ever loads the original video. [What gets an
image](thumbnails.md)

## Jobs

All routes are **Owner**.

| Method and route | Purpose | Notes and errors |
| --- | --- | --- |
| `GET /api/v1/jobs` | All jobs that TGDrive still holds, also finished ones | Optional `since`, see below |
| `GET /api/v1/jobs/{job_id}` | One job | `404` |
| `POST /api/v1/jobs/{job_id}/cancel` | Cancel | May stay `cancelling` while Telegram work settles |
| `POST /api/v1/jobs/cancel` | `{"ids": [...]}`: cancel up to 1,000 jobs, or receipts without a job | One result per ID; see below. `422` for an empty or longer list |
| `POST /api/v1/jobs/{job_id}/retry` | Retry with the same operation identity | `409` if it can't be retried, such as after a restart (`interrupted_upload_recovery: "start_again"`), and for bot imports that must be sent again |
| `POST /api/v1/jobs/{job_id}/review-bot-intake` | The owner has looked for a temporary copy that TGDrive is not sure about | When the job has `bot_intake_review_required`. `bot_intake_cleanup_pending`: TGDrive still removes the copy. `409` if the copy is known or still being sent. Sending it again is fine |
| `POST /api/v1/jobs/{job_id}/torrent-files` | `{"files": [indexes]}`: choose torrent files | `422` for empty, duplicate or out-of-range indexes |

**Only the changes:** every answer has a `revision`. Send the last one as `since`. With `complete: false`, `jobs`
replaces those with the same ID, and `removed` lists IDs that moved to the history. With `complete: true`, `jobs`
is the whole list, also after a restart or for an unknown `since`.

**Several at once:** `POST /api/v1/jobs/cancel` always answers `200` with `results`. Each is `{id, status: 200,
job}`, or `{id, status, code, error}` with the status that its own request would have. `503 CANCELLATION_PENDING`:
still busy, send it again.

A job has `id`, `kind` (`upload`, `remote`, `delete`, `archive`, `extract`, `copy`, …), `status` (`queued`,
`running`, `cancelling`, `completed`, `error`, `cancelled`), `phase`, `current`/`total`, timestamps, nullable
`speed_bytes_per_second` and `eta_seconds`, `queue` and `telegram_parts`. Speed and time are for the current phase
only. A large `delete` counts items and adds `percentage`. Decide by these fields, and treat an unknown value as
normal:

- `stage_kind`: `upload`, `workspace`, `url_import`, `bot_intake`, or `delete`
- `stage_state`: `queued`, `waiting`, `active`, `finalizing`, `cleanup_pending`, `completed`, `failed`,
  `interrupted`, or `cancelled`
- `stage_phase`: the same as `phase`, in one spelling
- `wait_reason`: `null`, or why it waits (`telegram_reconnect`, `staging_space`, `server_memory`, `source_queue`,
  `retry_backoff`, `file_selection`, `backup_check`, `active_uploads`, `password_required`, `intake_review`, or
  `intake_cleanup`)
- `workspace_kind`: `null`, or the kind of workspace (`archive`, `extract`, `pdf_password`, or `torrent`)
- `is_waiting`, `is_byte_transfer`, `is_terminal`, `is_retryable`: true or false
- `retry_help`: what to do when a failed bot import cannot be retried and `error` does not already say so

**After a restart,** uploads whose `complete` was answered go on, and open receipts stay open. Imports, archive
jobs and uploads without their bytes end as `status: "error"`, `phase: "interrupted"`,
`interrupted_upload_recovery: "start_again"`: start a new job. [All rules](architecture.md#transfer-pipeline)

## Owner Logs

`GET /api/v1/logs` (**Owner**, `403` for demo visitors) returns `events`, newest first, and `oldest_at` in Unix
seconds or `null`. It also works while MongoDB or Telegram is away. An event has `event_id`, `at`, `area`,
`summary`, `outcome` (`Completed`, `Failed`, `Warning` or `Cancelled`) and `details`, and sometimes `filename`,
`code`, `next_step`, or `connection_position`, the place of the account in the saved list. Every field of `details`
can be missing, and `details` can be `null`:

| Fields in `details` | Meaning |
| --- | --- |
| `size`, `seconds`, `items`, `destination` | Bytes, duration, files in a torrent or an extracted archive, name of the target folder |
| `count`, `first_at`, `examples` | Several events were joined into one: how many, when the first one started, and up to three file names of failures |
| `job`, `account`, `attempt`, `error` | Transfer ID, Telegram account, number of the try, and the internal error type |
| `wait` | Seconds that Telegram asked an account to pause |
| `version`, `uploads`, `downloads`, `disk_cache`, `memory_cache`, `staging` | Version, and the limits that automatic tuning chose at the start |

**An event can change:** repeated ones, such as the files of a folder or refused sign-ins, share one row and its
`event_id`.

**`support_text` is safe to publish.** It has the time, area, outcome, error code, size, duration, version and
fixed sentences, and no names, paths, addresses, accounts or IDs.

## Transfer history

All routes are **Owner** and `no-store`. Storage: [finished history](architecture.md#finished-history).

| Method and route | Purpose | Notes |
| --- | --- | --- |
| `POST /api/v1/transfers/history/tasks` | `status`, `page`, `limit` (1–200), `q`, optional `offset` and `exclude_folders`: numbered task pages | A folder upload is one task |
| `GET /api/v1/transfers/history` | `page` for numbered pages, or `before` + `before_id` cursors; `status`, `limit`, `q` | Returns all files of each task. `400` for a page together with a cursor |
| `DELETE /api/v1/transfers/history` | `{"exclude_folders": []}` clears finished display history | `{"cleared": N}`. Running work and files stay |
| `POST /api/v1/transfers/location` | `transfer_id`, `destination`, `completed`: find a transfer's folder and item | `available: false` if moved to Trash or missing |

`status` is `all`, `queued`, `running`, `finished`, `completed`, `error` or `cancelled`; `finished` is the last
three. `q` finds text in file and folder names, and returns the whole folder upload of a match. Entries stay 90
days. With more than 20,000, the oldest leave after 7 days. Work that can still run or be retried stays.

**Cursor:** start without one. While `has_more` is true, send `next_before` as `before` and `next_before_id` as
`before_id`, exactly as you got it, with its `job:` or `folder:` in front, and with the same filter and limit.

## Recent files

| Method and route | Access | Purpose | Notes and errors |
| --- | --- | --- | --- |
| `GET /api/v1/recent` | Owner | `limit` (`25`, `50` or `100`; default 50), `cursor` (up to 256 characters), optional `type`: files by last upload or owner open | `{items, next_cursor}`; items add `path`, `parent_names`, `active_at`. `422` for other limits |

## Starred items

| Method and route | Access | Purpose |
| --- | --- | --- |
| `GET /api/v1/starred` | Owner | Starred items, optional `q` filter |
| `PATCH /api/v1/starred` | Owner | `{"path", "starred": bool}`; repeating is harmless |

Stars follow moves and renames, hide in Trash and return with a restore. The top folder can't have one.

### Starred and Trash pagination

`GET /api/v1/starred` and `GET /api/v1/trash` have two kinds of pages. **Their cursors can't be mixed.**

| | Simple | Ordered |
| --- | --- | --- |
| Send | `limit` (1–500), then `cursor` | `sort` (`name`, `date`, `size`), `order` (`asc`, `desc`) or `type`, then `cursor`. 100 rows by default |
| Returns | The usual answer and `next_cursor` | `{items, next_cursor, revision}` |
| Order | Name without upper and lower case, then ID | Folders first. `file2` before `file10`, and accents do not matter |
| If the drive changes meanwhile | Start again to see the new order | `409 MARKED_CURSOR_STALE` after a star, rename, move or Trash, not after an upload. Start again without a cursor |

Without any of these parameters, you get the whole list. Keep `q`, sorting, `type` and page size the same for all
pages.

`counts=true` is a request of its own: `{total, type_counts}`. `total` counts the search with the type,
`type_counts` the search in all types. Send the `revision` of the page to count the same state, or get `409
MARKED_CURSOR_STALE`.

## Shares, downloads, and ranges

| Method and route | Access | Purpose | Notes and errors |
| --- | --- | --- | --- |
| `GET /api/v1/shares` | Owner | All links, also expired ones. `limit` (1–500) and `cursor` for pages by creation time | `kind` (`share` or `download`), `password_required`, `open_count`, `opens_since`. Never tokens |
| `POST /api/v1/shares` | Owner | `path`, optional `label`, `password`, `expires_in_days` (1–3650, default 7; `null` = never) or explicit `expires_at` | `201` with `auth` |
| `POST /api/v1/shares/link` | Owner | Copy an existing link by `share_id` or `path` | `409` unrecoverable or ambiguous; `410` expired |
| `PATCH /api/v1/shares` | Owner | `share_id` and any of `label`, `expires_at` (`null` = never), or `password` (`null` removes protection) | Update one link. A Download Link cannot have a password (`400`) |
| `DELETE /api/v1/shares` | Owner | Revoke one link by `share_id`, or all direct links by `path` | |
| `GET /api/v1/download-links` | Owner | `path`: what to show before copying a file's Download Link | `{link, password_link}`. `link`: the active Download Link that lasts longest, or `null`. `password_link: true`: the file also has a Share Link with a password, **which a Download Link goes around** |
| `POST /api/v1/download-links` | Owner | Get a Download Link. `path`, optional `expires_in_days` (1–3650, default 1; `null` = never) or explicit `expires_at`, and `new` (default `false`) | `{id, url, expires_at, path}`. Files only. **Without `new: true`, it returns an existing link** that lasts at least 12 more hours, and ignores your expiry. **That link can last forever** |
| `POST /api/getFileShareAuth`, `/api/getFolderShareAuth` | Owner | Older Share Link creation routes | |
| `GET /api/v1/embed` | Share | File metadata for the embed viewer | Token required even with an owner cookie |
| `POST /api/v1/shared/unlock` | Share | `auth`, `password`, optional `embedded` (defaults to false) | Sets an HTTP-only unlock cookie for up to eight hours. `403` invalid link or `SHARE_PASSWORD_INCORRECT`, `429` retry later |
| `POST /api/v1/shared/opens` | Share | Counts a visit: `auth`, `path` of the shown item, and `event_id`, 32 random lowercase hex characters | `204`, also for a repeat within a day. `429` after 30 visits per visitor or 600 per link in one minute. A crash can lose the last 10 seconds |
| `GET`, `HEAD /file` | Owner, Share | File bytes; `Range`, `quality`, `preview=1`, `download=1` | `206`, `304`, `416`, `503` with `Retry-After` |

**Password links** answer `403 SHARE_PASSWORD_REQUIRED` until you unlock them. After that, send `auth` *and* the
cookie. In an iframe on another website, send `embedded: true` over HTTPS for a cookie that works there. If the
browser blocks it, open the link in a new tab.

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
- Answers are `private, no-store`. A photo with `preview=1` is `private, no-cache`.
- A wrong `auth` is refused, also with an owner cookie.
- **A new `SESSION_SECRET` does not break links,** but you can't copy an old one again: the token is made from the
  share ID and this secret, and only its hash is stored.

[Embed step by step](guides/share.md#embed-a-file-or-folder-in-a-website) · [Queues and
cache](performance.md#shared-download-load-and-queues)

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

- **A bad link still gets a job.** The source, its size and the disk space are checked inside the job, so look at
  the job for the error.
- Without a `filename`, `name` starts as the last part of the link and changes when the source answers.
- **A `client_request_id` lives until the next restart**, so save the job ID. Other values with the same ID get `409`.
- **No answer to a start?** Look it up with the same `client_request_id`, or cancel it. `404` means that the server
  does not know the ID: it never started, or the server restarted. Then look at the jobs, the history and the
  folder before you start again. A cancelled ID can't be used again. A start that failed before there was a job
  can.
- `/api/upload` has no resume: use [receipts](#resumable-browser-receipts) for large files.

[Retries and connections](performance.md#url-import-intake)

### Import several links at once

`POST /api/v1/transfers/links` (**Owner**) starts 1 to 100 imports for one folder. Each link becomes its own job.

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

- `kind` is `url` or `torrent`. `singleThreaded` counts for all `url` links, `select_files` for all `torrent`
  links. You can't choose file names.
- Every link needs its own `client_request_id`, so you can send the same request again after a lost answer.
- A link can have up to 16,384 characters.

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

A problem of the whole request, such as a missing folder, returns the usual HTTP error and starts nothing.

## Torrent imports

`POST /api/v1/transfers/torrent` (**Owner**; older name `POST /api/startTorrentDownload`) takes `{"url", "path",
"select_files", "client_request_id"}` with a magnet link or the public address of a `.torrent` file, and returns a
job `id`. The same request ID with another `select_files` gets `409`. Jobs do not repeat the link.

| Policy | Value |
| --- | --- |
| Engine | `aria2c` on `PATH`; included in Docker |
| How many at once | **Concurrent transfers**. When automatic, a server with less than 2 GB runs one |
| Metadata | `.torrent` up to 256 MiB, at most 10,000 files. A magnet link has 5 minutes, twice, to find its files |
| File choice | With `select_files: true`, the job waits in the phase `torrent_select` with `torrent_choice`. Send the indexes, as they are listed, to `/torrent-files`. Empty and padding files are left out; a torrent with nothing else fails |
| Peers | Trackers over HTTP, HTTPS and UDP, web seeds and IPv4 DHT. Private addresses are blocked, and bad trackers are skipped. [What works](formats.md#torrents-and-magnet-links) · [Why a proxy](adr/0004-aria2-loopback-validating-proxy.md) |
| Stall | After five minutes without progress, the job tries again after 5, 15 and then every 60 minutes, with `source_stalled: true` and `retry_at`. It gives its place away and keeps its pieces. After 24 hours without new data, it fails |
| Upload to others | At most 2 MiB/s, only while it downloads, or your upload limit. Fixed port: [`TORRENT_PORT`](reference.md#remote-https-uploads) |
| Network errors | Four tries, after 15, 30 and 60 seconds. After other errors, use **retry**: checked pieces and saved files stay |
| Restart of the server | **An unfinished import fails** and must be started again. Saved files stay |

Phases: `torrent_metadata`, `downloading`, `torrent_uploading`, with `torrent_files: {total, completed}`. A
cancelled import keeps what it saved, so its folder can be incomplete. [Steps for
people](guides/import.md#import-a-torrent-or-magnet-link)

The metadata is read in a process of its own (`transfers/torrent_worker.py`), with 30 seconds, 512 MiB, 10 CPU
seconds, 100,000 tokens, 10,000 entries and 16 MiB of values. A small but very complicated `.torrent` can fail for
that reason.

## WebDAV

`/dav/` uses names, not IDs, and answers `404` until the owner [turns it on](guides/webdav.md).

- **Sign in with HTTP Basic:** any user name and an app password. Cookies do not work here, and app passwords work
  nowhere else.
- **Without HTTPS** it answers `403`, unless `COOKIE_SECURE=false`.
- Five wrong passwords from one address in five minutes give `429`. A password that already worked from there goes
  on working, and the website sign-in is not affected.

| Method | Behavior |
| --- | --- |
| `OPTIONS` | Class `1, 2`; `1` for read-only passwords. `OPTIONS /` also answers this, without a sign-in, because Windows asks there first. It answers `405` while WebDAV is off |
| `PROPFIND` | `Depth: 0` or `1`. Without `Depth`, or with `infinity`, `403 propfind-finite-depth`. Large folders are sent in pages while they are read. Named requests also get `oc:checksums` and, for folders, `quota-used-bytes` and `quota-available-bytes` |
| `GET`, `HEAD` | Same ranges and `ETag` rules as [downloads](#shares-downloads-and-ranges). Always an attachment. `If-Modified-Since` counts only if it is exactly `Last-Modified`, and `If-Range` only with an `ETag` |
| `PUT` | `201` for a new file and `204` for a replaced one, when this server has the whole file. The size is optional: `Content-Length`, or `X-Expected-Entity-Length` from macOS. Supports `If-Match`, `If-None-Match`, `X-OC-Mtime` and `OC-Checksum`. No partial uploads |
| `MKCOL` | `405` if the name exists, `409` without the parent folder |
| `DELETE` | Moves to Trash. `412` for rclone's delete right after its own failed upload |
| `MOVE` | `Overwrite: F` gives `412`; else the replaced item moves to Trash |
| `COPY` | Files, and folders with `Depth: 0` or `infinity`. `Overwrite: F` gives `412`; else the replaced item moves to Trash when the copy is complete. `202` if a very large folder needs more than 50 seconds; it goes on as a job. `409` without the parent folder, `403` onto or into itself, `503` while the file is still on its way to Telegram |
| `PROPPATCH` | Sets the date of a file: `DAV:lastmodified`, `DAV:getlastmodified` or `Win32LastModifiedTime`. Accepts `oc:checksums` and the other Windows properties without keeping them; others get `403` |
| `LOCK` | Exclusive and shared write locks, `Depth: 0` or `infinity`. A new name becomes an empty file (`201`). `423` if another lock is in the way. Without a body it renews the lock in `If`, or answers `412` |
| `UNLOCK` | `400` without `Lock-Token`, `409` if this lock is not here, `403` if another app password made it |

XML bodies are limited to 64 KiB. Document types and entities are refused. The `ETag`
is the item's ID, because the content of a stored file never changes. It is the same
before and after Telegram has the file.

**Locks.** Without the token in `If`, `PUT`, `DELETE`, `MOVE`, `COPY` onto it, `PROPPATCH` and `MKCOL` in a locked
folder get `423`. A token counts only with the app password that made the lock. `If` takes tokens, `ETag`s, `Not`
and addresses, and answers `412` when nothing in it is true. A lock lasts up to 600
seconds, also if a client asks for more, and as long as an upload that names it. After that, its token still works for
24 hours and gives the lock back, but only on a file, and only if nobody has changed the file or locked it since.
Locks are only in memory, so a restart ends them. Then a `PUT` with an old token works only if its `If-Match` names the
present version and nobody else has a lock. Each app password can have 10,000. `PROPFIND` shows them in `lockdiscovery` without their tokens. Only
the answer to `LOCK` has the token. The website and the other routes of this API ignore locks.

**Dates.** `X-OC-Mtime` has Unix seconds and is answered with `X-OC-Mtime: accepted`.
The other forms may also be an HTTP or ISO 8601 date. Dates before 1970 or from the
year 2100 on, and text that is no date, are ignored; `PROPPATCH` answers `403` for
them in a `DAV:` property. An upload without a date gets the time of its request.

**Checksums.** The server makes MD5 and SHA-1 while the bytes arrive. If `OC-Checksum`
names one of them and it differs, the upload gets `400` and the earlier file stays.
Files without stored checksums report none.

**Waiting.** With 1,000 unfinished transfers or no upload space left, a `PUT` waits up
to 50 seconds for earlier uploads, then gets `429` or `503` with `Retry-After`. `507`
means that waiting would not help.

## Errors and retry discipline

Most errors have `detail`, a sentence for people, and often a stable `code`, such as
`PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED`, `FOLDER_TREE_CONFLICT`, `UPLOAD_OFFSET_CHANGED`, `TRANSFER_LIMIT_REACHED`,
`BACKUP_PENDING`, `TRANSFER_NOT_FOUND`, `DATABASE_UNAVAILABLE` or `RECOVERY_REQUIRED`. Older routes can have
another form.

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
| 429 | Too many wrong passwords, searches, visits or unfinished transfers | Wait for `Retry-After` |
| 502 | Remote source failed | Retry later |
| 503 | Not ready or queue full | Wait for `Retry-After` |
| 507 | Not enough staging space | Free space or wait |

**After a timeout, read before you repeat:** the offset of an upload, the job of a transfer or deletion, the list
after a change. Never log cookies, link tokens or signed addresses.

In the code: [app.py](../tgdrive/web/app.py), [api_v1.py](../tgdrive/web/api_v1.py) and `api_v1_*.py`,
[schemas.py](../tgdrive/web/schemas.py) and the website's [api.ts](../website/src/shared/api.ts).
