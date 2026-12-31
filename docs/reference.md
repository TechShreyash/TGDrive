# Settings, limits and security

[Docs home](README.md) · [Change settings](configuration.md) · [API reference](api.md)

Every variable that TGDrive reads from `.env`, the limits behind it, and what TGDrive protects.
Most drives need only the lines in `.env.example`. For settings that you change on screen, see
[Change settings](configuration.md).

**On this page**

- [Terms used here](#terms-used-here)
- [Configuration](#configuration)
  - [Telegram accounts](#telegram-accounts)
  - [Owner authentication](#owner-authentication)
  - [Persistence and initialization](#persistence-and-initialization)
  - [Performance and cache settings](#performance-and-cache-settings)
  - [File capacity, staging, and work limits](#file-capacity-staging-and-work-limits)
  - [Remote HTTP(S) uploads](#remote-https-uploads)
  - [Deployment variables outside application Settings](#deployment-variables-outside-application-settings)
- [Security and privacy](#security-and-privacy)
- [Stored file encryption](#stored-file-encryption)

<a id="http-api"></a><a id="resumable-browser-receipts"></a><a id="conventions-and-authentication"></a><a id="session-configuration-health-and-assets"></a><a id="independent-channel-backup-and-recovery"></a><a id="owner-connection-management"></a><a id="listing-and-metadata"></a><a id="atomic-folder-preparation"></a><a id="move-and-bulk-actions"></a><a id="performance-cache-inventory-and-preparation"></a><a id="archive-jobs"></a><a id="previews-and-media"></a><a id="jobs"></a><a id="transfer-history"></a><a id="starred-items"></a><a id="shares-downloads-and-ranges"></a><a id="url-imports-and-transfer-routes"></a><a id="torrent-imports"></a><a id="errors-and-retry-discipline"></a>

HTTP routes are in the [API reference](api.md).

## Terms used here

| Term | Meaning |
| --- | --- |
| Catalog / metadata | The records of your files and folders in MongoDB, not their contents |
| Receipt | The server's record of the upload bytes that it already has |
| Staging | Server disk that holds a file until Telegram has it |
| Publication | The last upload step: send the Telegram message and save the file record |
| Origin request | A request to Telegram for bytes that are not in the cache |
| Byte range | A section of a file, given by byte positions |
| Manifest | The ordered list of Telegram parts of one large file |
| Preload | A copy in the cache, made before somebody asks for the file |
| Replica set | The MongoDB mode with transactions. Atlas has it; a plain `mongod` does not |
| Bootstrap settings | Startup values saved in MongoDB, used to reopen an existing drive |
| Lease / ownership | The lock that lets only one TGDrive write to a drive |
| Share capability | The secret token in a link |
| Restore point / checkpoint | A confirmed backup that a recovery can return to |
| Idempotent request | Sending it again does not create a second result |

[More project terms](../GLOSSARY.md)

<a name="file-syntax-and-secret-handling"></a>
<a name="owner-administration"></a>

## Configuration

What goes wrong most often:

- **An unknown name is ignored without a message.** Check the spelling. Upper and lower case do
  not matter.
- **`docker compose restart` does not read `.env`.** Recreate the container
  ([how](configuration.md#settings-in-env)).
- **A value saved in the app wins over `.env`.** See the table below.
- **Example values such as `<strong-admin-password>` do not work.** An invalid setting stops the
  start, and the log names it without its value.
- **An Argon2 hash contains `$`.** Put it in single quotes. Don't `source .env` in a shell.

| Source | When it counts |
| --- | --- |
| Environment of the container, then `.env` | At every start. The environment wins over the file, and `environment` in a Compose file wins over `env_file` |
| Saved **Connections** | Replace the API ID, API hash, bots and Premium sessions, at once |
| Saved performance settings | Replace the matching startup values, at once |
| Bootstrap settings in MongoDB | Fill only values that are missing above. They never replace a value that you set. `DEMO_*`, the probes, `MONGODB_URI_FILE` and sizes that depend on the server are never restored |

Write one `NAME=value` per line, `true` or `false`, whole numbers for bytes, and commas in lists.
A blank value means:

| Blank | Result |
| --- | --- |
| `ADMIN_PASSWORD_HASH=` | Counts as not set |
| `ADMIN_PASSWORD=` | Allowed only with a hash, set here or saved in MongoDB |
| `STRING_SESSIONS=` | No Premium accounts |
| `MAIN_BOT_TOKEN=`, `TELEGRAM_ADMIN_IDS=` | The saved value stays in use, so a blank does not turn the bot off |
| `SESSION_SECRET=` | Reuses the saved one, or makes one for an empty database |

TGDrive has no maintenance commands. After the first start, do everything on the website, except
passwords, deployment settings and restarts.

### Telegram accounts

| Variable | Default | What it does |
| --- | --- | --- |
| `API_ID` | Required | The number of your Telegram application, 1–2147483647 |
| `API_HASH` | Required, secret | Exactly 32 hexadecimal characters |
| `STORAGE_CHANNEL` | Required | The private channel, a negative number. **Changing it does not move your files:** the drive belongs to its channel, and TGDrive asks for recovery (`RECOVERY_REQUIRED`). [Rights of the bot](setup.md#2-prepare-telegram) |
| `MAIN_BOT_TOKEN` | Required for a new drive, secret | The bot that you chat with. On a new drive it is also the first Storage Bot. Once you save a token in **Connections**, only the saved one counts |
| `TELEGRAM_ADMIN_IDS` | Empty | Telegram user IDs, not names, that may use the bot in a private chat. Counts until the list in **Settings → Bot imports** is saved. [Bot access](configuration.md#telegram-bot-access) |
| `PUBLIC_URL` | Empty | Address of the website, for `/set_folder` and **Open in TGDrive** in the bot's messages. Without it TGDrive remembers the address from which you save the bot import settings |
| `BOT_TOKENS` | Older drives, secret | List of Storage Bots without repeats. For new drives, add bots in **Connections**. If it is set, `MAIN_BOT_TOKEN` does not add a Storage Bot, and such a drive also works without a Main Bot. In Compose, keep it in `.env`: a value from your shell does not reach the container |
| `STRING_SESSIONS` | Empty, secret | Telethon `StringSession` values of Premium users, already signed in, without repeats |

If one bot has both roles, a new token saved for one role updates the other. The drive stays ready
as long as one Storage Bot works.
[More bots and Premium accounts](setup.md#additional-bots-and-premium-accounts)

### Owner authentication

| Variable | Default | What it does |
| --- | --- | --- |
| `ADMIN_PASSWORD` | Empty, secret | The owner password, at least 12 characters without spaces at the ends; [15 or more](https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html) are better, because there is no second factor |
| `ADMIN_PASSWORD_HASH` | Empty, secret | An Argon2id hash instead. **It wins over `ADMIN_PASSWORD`**, so remove it when you want to set a new password there. Memory 19,456–262,144 KiB, time 2–10, at most 16 lanes. An `ADMIN_PASSWORD` that is set too must still be valid |
| `SESSION_SECRET` | Made automatically, secret | Signs browser sessions and makes the links that you share. At least 32 characters, random, used nowhere else |
| `SESSION_TTL_SECONDS` | `86400` (24 hours) | How long a browser stays signed in, at least 300. A stolen session lives as long. There is no separate limit for idle time |
| `COOKIE_SECURE` | `true` | Sign-in then needs HTTPS. The local Compose file sets `false` for `http://localhost`. [Why plain HTTP does not work elsewhere](operations.md#can-tgdrive-run-over-http) |
| `DEMO_MODE` | `false` | **Keep it off.** Only for a public showcase of TGDrive: it lets everyone in without a password. [Public demo mode](configuration.md#public-demo-mode) |
| `DEMO_OPEN` | `true` | Only with `DEMO_MODE=true`. `false` asks visitors for `ADMIN_PASSWORD`. It can't open a private drive |
| `DEMO_ADMIN_PASSWORD` | Empty, secret | Full access in demo mode. At least 12 characters, and different from the owner password |
| `DEMO_ADMIN_PASSWORD_HASH` | Empty, secret | Argon2id hash that wins over `DEMO_ADMIN_PASSWORD` |

- **A new password or `SESSION_SECRET` ends every owner session** at the next start. Share links and
  WebDAV app passwords stay valid, but with a new `SESSION_SECRET` you can't copy an old link again. Old sessions come back if you restore the old password *and* the
  old secret before they expire, so change `SESSION_SECRET` when they must stay out.
- MongoDB and its encrypted backups hold the password hash, never the password. The password in
  `.env` stays readable there. The demo administrator password is saved nowhere else.
- Each sign-in is its own session. **Sign out** ends only that browser.
- Five wrong passwords from one address within five minutes block it (one /64 network for IPv6).
  A restart resets the count, and it does not stop an attack from many addresses: on a public
  server, also limit `/api/checkPassword` at the proxy.
- TGDrive checks one password at a time. A second sign-in waits up to two seconds and then gets
  `429` with `LOGIN_BUSY`. The website tries three times in total.
- A visitor session of an open demo has its own key, lasts 6 hours (longer while the page stays
  open) and is not stored. A new
  demo administrator password ends only the demo administrator's sessions.

[Reset a lost password](operations.md#forgotten-login-password)

### Persistence and initialization

| Variable | Default | What it does |
| --- | --- | --- |
| `ENCRYPTION_KEY` | Required, secret | 64 hexadecimal characters. **It can never change and can't be recovered.** It encrypts files in Telegram and the backups. It is not stored in MongoDB, backups or logs. The drive keeps a fingerprint and refuses to start with another key. [What it covers](#stored-file-encryption) |
| `MONGODB_URI` | Required, secret | `mongodb://` or `mongodb+srv://`, for a replica set. There is no local fallback: without the database, TGDrive does not start |
| `MONGODB_URI_FILE` | Empty | File with the address, for Docker secrets. Read only while `MONGODB_URI` is empty. TGDrive waits up to 30 seconds for the file. [Set it up](configuration.md#keep-the-mongodb-address-in-a-file) |
| `MONGODB_DATABASE` | `tgdrive` | 1–63 letters, digits, `_` or `-`. One database for one drive |
| `MONGODB_BACKUP_SECONDS` | `86400` (1 day) | A backup is made after this time even without changes, at least 60. Changes are backed up earlier: about 10 minutes after they stop, at most every 15 minutes, and [less often on large drives](backup-recovery.md#how-backups-work). While [channel protection](backup-recovery.md#add-a-backup-channel) works, its backups replace these |
| `DATA_DIR` | `data` | Generated secrets, Telegram sessions, recovery state and the media cache |
| `CACHE_DIR` | `cache` | **Not only a cache:** unfinished uploads live here until Telegram has them |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` |

- `DATA_DIR` and `CACHE_DIR` must be two writable folders on disks that stay. Not the same folder,
  not one inside the other, not `/` or a home folder. In the container they are `/app/data` and
  `/app/cache`, and user `10001:10001` must be able to write there.
- **A lost `SESSION_SECRET` is not replaced on an existing drive.** With an empty database, for a new
  drive or a restore, TGDrive makes one and saves it in `DATA_DIR/deployment-secrets.json` (mode 0600). A
  drive that exists but has none does not start.
- TGDrive sets up only an empty database. If it finds old records, settings or recovery state but
  no catalog, it stops and asks, so an empty drive never replaces yours. A restore needs an empty
  database, or the unused drive that a first start made.

### Performance and cache settings

Leave these out: TGDrive [measures the server](performance.md#sizes-for-your-server) and adjusts
every five seconds. The choices of an owner are in the app
([cache](configuration.md#cache-settings), [transfers](configuration.md#transfer-limits)) and saved
in MongoDB, which wins over `.env`.

| Variable | API name | Default | Values |
| --- | --- | --- | --- |
| `MAX_CONCURRENT_TRANSFERS` | `max_concurrent_transfers` | Automatic: one for each CPU core, 2–32 | 1–64. `null` is automatic. Limits URL imports, torrents and uploads, each on its own. Twice as many upload chunks may arrive if there is memory. A 2 saved by an early 2.3 build counts as automatic ([set it again](release.md#upgrading-from-v23)) |
| `UPLOAD_SPLIT_MIB` | `upload_split_mib` | `2000` | 0–2000. With 2000 or 0, files from 256 MiB are [divided between accounts](performance.md#automatic-parts). 1–1999 is used as it is. Uploads that already started keep their parts |
| `AUTO_PRELOAD` | `auto_preload` | `true` | Load ahead while somebody plays audio or video. **Preload file** also works when it is off |
| `CACHE_TTL_SECONDS` | `cache_ttl_seconds` | `86400` (24 hours) | From 60. How long a cached block stays on disk after its last use. It leaves earlier if space is short |
| `TIMEZONE` | `timezone` | `Asia/Kolkata` | IANA name. For all shown dates and for the end of a link |
| | `upload_limit_bytes_per_second`, `download_limit_bytes_per_second` | `null`: unlimited | From 1024. 0 is invalid. The app shows Mbps: `Mbps × 1,000,000 / 8`. [What counts](performance.md#file-transfer-speed-limits) |
| | `cache_memory_limit_bytes` | [Follows the server](performance.md#sizes-for-your-server) | 0 turns the memory cache off |
| | `cache_disk_limit_bytes` | A tenth of the disk, 10–100 GiB | 0 turns the disk cache off |
| | `staging_limit_bytes` | Half of the disk, at least 16 GiB | Above 0. **Also the largest file that you can upload** |
| | `stream_memory_limit_bytes` | [Follows the server](performance.md#sizes-for-your-server) | At least 2 MiB. Not part of the memory cache |
| | `protected_free_bytes` | 1 GiB or 5 % of the disk, whichever is more | Free space that TGDrive leaves alone. 0 removes the reserve |

The API names go into `PATCH /api/v1/settings/performance`: strict JSON integers up to
`2^53 − 1`, `null` for automatic. Send the `ETag` as `If-Match`, and an old one gets `409`.

- A lower limit works at once, a higher one within five seconds. A lower staging limit does not
  stop transfers that already have their space.
- These are limits and not reservations. Real free disk space is still checked, and the preview
  images, recovery files and the rest of the process are not included.

**Managed values.** The variables are startup values. You can't change them on the website, and a PATCH
that names them gets `422`: `CACHE_MEMORY_BYTES`, `CACHE_DISK_BYTES`,
`CACHE_MIN_FREE_BYTES`, `PRELOAD_MAX_JOBS`, `TELEGRAM_UPLOAD_PIPELINE`, `TELEGRAM_REQUEST_LIMIT`,
`TELEGRAM_PARTS_PER_SECOND`, `TELEGRAM_MEDIA_PER_BOT`, `TELEGRAM_MAX_QUEUE`,
`TELEGRAM_UPLOADS_PER_BOT`, `MAX_FILE_SIZE`, `STAGING_BUDGET_BYTES`, `MIN_FREE_BYTES`.
Those for Telegram stay as they start; TGDrive adapts the others while it runs ([defaults](performance.md#upload-pipeline-and-smaller-splits)).

`REMOTE_DOWNLOAD_CONCURRENCY` and `SLEEP_THRESHOLD` are accepted and do nothing.

### File capacity, staging, and work limits

| Variable | Default | What it does |
| --- | --- | --- |
| `UPLOAD_SESSION_TTL_SECONDS` | `86400` (24 hours) | How long an unfinished upload can continue after its last chunk. At least 60 |
| `TRANSFER_TTL_SECONDS` | `3600` | When a finished job moves to the [history](guides/transfers.md#transfer-history), which keeps it for 90 days. At least 60 |

| Limit | Value |
| --- | --- |
| One Telegram document | 2000 MiB (2,097,152,000 bytes), also for Premium. Larger files are stored in parts and appear as one file |
| One file | `staging_limit_bytes`, or less if the disk is full. `/api/config` reports it as `max_file_size` |
| Items in a drive | No limit in TGDrive. MongoDB and [recovery](backup-recovery.md#how-backups-work) have theirs |
| Browser upload chunk | 8 MiB; the last one can be smaller |
| Files that a browser sends at once | 1–4, starting with 1, or 3 for files under 8 MiB |
| Finished uploads remembered by a browser | 30 selections, 2,000 rows |

A new transfer needs room in the staging limit *and* free disk space above the reserve, after what
other transfers already claimed. [Why does a transfer wait?](performance-tuning.md#diagnose-an-upload-space-wait)
· [How transfers work](architecture.md#transfer-pipeline)

### Remote HTTP(S) uploads

| Variable | Default | What it does |
| --- | --- | --- |
| `ALLOW_PRIVATE_REMOTE_URLS` | `false` | `true` lets imports reach your private network, and in demo mode every visitor too |
| `REMOTE_CONNECT_TIMEOUT` | `20` | Seconds, more than 0 |
| `REMOTE_READ_TIMEOUT` | `120` | Seconds without a new byte until the source counts as stalled and is tried again. An import has no overall time limit |
| `REMOTE_MAX_REDIRECTS` | `5` | Each target is checked like the first address |
| `TORRENT_PORT` | Empty: random, outgoing only | 1024–65535. Fixed port for peers and DHT. Publish it for TCP and UDP in [your own Compose file](configuration.md#add-your-own-compose-file). Only one torrent at a time can use it |

With the default policy, every address behind the name and every redirect must be public. Private,
loopback, link-local, multicast and reserved ranges, `100.64.0.0/10`, IPv6 site-local, IPv4-mapped
forms of these, and the public-looking addresses of cloud platforms are refused.
[Retries and connections](performance.md#url-import-intake)

### Torrents

TGDrive supports BitTorrent v1 and uses the v1 data in hybrid torrents. Bare infohashes, v2-only torrents
and IPv6 are not supported.

- **Trackers:** UDP trackers with a fixed IP address (direct), and HTTP or HTTPS trackers through TGDrive's
  own loopback proxy, which checks addresses. Unsafe or unreachable entries of a list are skipped.
- **Web seeds:** `url-list` and magnet `ws=` over HTTP or HTTPS, through the same proxy. It refuses private
  addresses, also after DNS and redirects. The server does not need to host padding files.
- **Peers:** IPv4 DHT (direct) and the supported trackers. An import needs reachable peers or web seeds.
- **Long names:** a name over 255 bytes is stored on the server under a shorter one. The file keeps its full
  name in your drive.
- **Empty and padding files** (`attr` contains `p`) are left out of the file list. A torrent with nothing
  else fails with a message.

[Torrent API and limits](api.md#torrent-imports)

### Deployment variables outside application Settings

Docker Compose and the launcher read these. **Always run exactly one worker:** `--workers` is not a
way to scale.

| Variable | Default | What it does |
| --- | --- | --- |
| `TGDRIVE_IMAGE` | `ghcr.io/techshreyash/tgdrive:latest` | Image that `compose.yaml` pulls. `compose.source.yaml` builds `tgdrive:local`. [Ready-made image](setup-server.md#use-a-ready-made-image) |
| `PORT` | `8000` | Port on the host. Inside the container it is always 8000 |
| `BIND_ADDRESS` | `127.0.0.1` | Address on the host, only in the local Compose file. The server file always uses `127.0.0.1`, and Coolify publishes no port |
| `TGDRIVE_PROXY_HOSTS` | Set by the Compose files: `coolify-proxy`, or `@gateway` on a server with its own proxy | Names of the proxies to trust, with commas. Only their private addresses count, looked up every minute. After a DNS error, the last address stays. `@gateway` is the container's own gateway |
| `FORWARDED_ALLOW_IPS` | `auto`; `127.0.0.1` locally | Fixed list of trusted proxy addresses. **It replaces `TGDRIVE_PROXY_HOSTS`.** Trust only the proxy that TGDrive really sees, or visitors can fake their address |
| `TGDRIVE_TRUST_CLOUDFLARE` | On | Takes the visitor's address from `CF-Connecting-IP`, only on connections from Cloudflare. `false` turns it off |
| `TGDRIVE_AUTO_SECRETS` | `true` | Makes a missing `SESSION_SECRET` for an empty database. Never an `ENCRYPTION_KEY`. `false`: you must set the secret yourself |
| `TGDRIVE_RESTART_POLICY` | `no` locally, `unless-stopped` on a server | Also for MongoDB from `compose.mongodb.yaml`, which without this line always uses `unless-stopped`. Docker does not restart a container only because it is unhealthy |
| `TGDRIVE_MEMORY_LIMIT`, `MONGODB_MEMORY_LIMIT` | No limit | For example `2g`. Both programs adapt to it. [Choose a size](hosting.md#choose-a-server-size) |
| `MONGODB_PASSWORD`, `MONGODB_ROOT_PASSWORD` | Required with `compose.mongodb.yaml` | MongoDB keeps the first values. **If you change them later, TGDrive can't connect.** [MongoDB on the same server](setup-server.md#mongodb-on-the-same-server) |
| `DATA_BACKING_CAPACITY_DIR`, `CACHE_BACKING_CAPACITY_DIR` | Empty | For a virtual disk that shows more space than the real one has, see below |

**Check the real disk behind a virtual one.** Make an empty folder on the real disk, mount it into
the container, and set its absolute path inside the container, one variable for `DATA_DIR` and one
for `CACHE_DIR`. TGDrive then uses the smaller of both free spaces, for reserves too. If the folder
is missing, unreadable, not empty or a symbolic link, TGDrive refuses new writes rather than guess;
saved files stay readable. It is a check and not a quota: other programs can still fill the disk.

## Security and privacy

| Topic | What you should know |
| --- | --- |
| Owner access | One owner and one password. No second factor, no accounts for others |
| Shared links | Whoever has the link can read what it covers, also files that you add to the folder later. You can't take back what was downloaded |
| The server | Its operator can read everything: the key, the temporary files and the database |
| MongoDB | Names, folders and settings are **not** encrypted there by TGDrive |
| Malware | TGDrive does not scan files |
| Lost originals | A database record or backup can't bring back a deleted Telegram file |
| Public server | Use HTTPS, and let only the proxy reach the app's port |

**Sessions and requests**

- Cookies are `HttpOnly`, `SameSite=Strict` and, with HTTPS, `Secure`. MongoDB holds only a hash of
  each session. **Sign out** deletes it.
- An open session is enough for settings and a backup download: TGDrive does not ask for the
  password again.
- Changes from other websites are refused (`Origin` and Fetch Metadata). Private routes check the
  session before they read a body, and [bodies have limits](api.md#conventions-and-authentication).
- A restore can bring back old links and settings. [Check them
  afterwards](operations.md#https-and-private-configuration).

**Shared links**

- The database stores a hash of the token, with its scope and expiry. Trash revokes the links inside.
- A search in a shared folder sees only that folder and checks the link each time. At most 4 run at
  once, 2 for each visitor and 120 a minute; more get `429` and `Retry-After`. One that takes 10
  seconds is stopped. A visitor is one IP address, or one /64 network for IPv6.
- There is no traffic limit for each link.
- The old single-item routes do not warn when a file moves into a shared folder. Programs that use
  them must check that themselves.

**WebDAV app passwords**

- 32 random characters, stored as a SHA-256 hash and shown once. One opens the whole drive, or only
  reading. Revoking it also ends its running requests.
- Wrong app passwords have their own limit, five in five minutes for each address, so an old computer can't block
  your sign-in.
- A lock on a file ends after ten minutes, or when its app password is revoked. While WebDAV is on, the root
  address tells anybody so (`OPTIONS /`), but nothing else.
- Backups leave them out, so a restore never revives a revoked one. [Guide](guides/webdav.md)

**Search engines**

- Every answer carries `X-Robots-Tag: noindex`, and the pages repeat it. Keep the header at your
  proxy. Don't block crawlers there, and don't add a `robots.txt`: a blocked crawler can't read the
  instruction. It does not stop people who have a link.
- Link previews in chat apps show a general card without the name of the file.

**Browser**

- Uploaded HTML, code and SVG never run, and PDF scripts, forms and annotations do nothing. Images,
  audio and video open in the page; active types are downloaded. No outside service receives a file.
- The Content Security Policy allows only TGDrive's own scripts, plus WebAssembly, blob workers and
  inline styles for the video player.
- Only `/embed` may be framed by other sites (`frame-ancestors *`, no `X-Frame-Options`). All other
  pages forbid it. A proxy must not replace these headers with one rule for all paths.

**Imports, backups and deletion**

- URL imports send no cookies and accept no password in the address. A signed address can stay in
  the private job record.
- Backups (`.tgdb`) use AES-256-GCM and need your `ENCRYPTION_KEY`. They contain the saved account
  tokens, but no browser or Telegram sign-ins and no unfinished uploads. While a backup is made, the
  server's disk can hold plain names and tokens.
- **Delete Permanently** removes a file from the catalog. Its Telegram messages, old backups, caches
  and copies of other people stay.

Before you publish a log or a report, remove `.env` values, sessions, keys and names. Turn off
logging of query strings and cookies at your proxy. [Known gaps](roadmap.md)

## Stored file encryption

**Encrypted:** file contents and preview images in Telegram, and backups. **Not encrypted:** the
catalog in MongoDB, temporary files on the server, files from v2.2 and older, and bot imports while
their encryption is off.

| Item | How |
| --- | --- |
| Uploaded parts, Thumbnails, Posters, Storyboards | AES-256-CTR with `ENCRYPTION_KEY` and a random 128-bit nonce for each document, saved in the catalog. The size does not change, so ranges and seeking work |
| What Telegram sees | A random `<hex>.bin` name, `application/octet-stream`, no caption, no preview |
| Bot imports, encryption on (default) | The server downloads the file to `CACHE_DIR/bot-imports` and uploads it encrypted. With two or more healthy accounts, a file from 20 MiB can first get a [temporary plain copy](guides/import.md#pooled-bot-imports-and-temporary-copies) in the channel, unless **Keep unencrypted copies out of the storage channel** is on |
| Bot imports, encryption off | Telegram copies the message, and the file stays plain |
| Files without a nonce | Read as plain bytes: files from v2.2, and plain bot imports. An update does not encrypt them |
| Key check | MongoDB `settings._id = "encryption"` holds a fingerprint (HMAC). A wrong key, or a missing record after the upgrade, stops the start |
| Integrity | A complete part is compared with its saved SHA-256. **A partial read is not verified cryptographically:** AES-CTR does not detect a changed byte |
| Disk cache | Keeps the bytes as Telegram sent them: encrypted files stay encrypted. Cached preview images are always encrypted |
| Memory cache | Decrypted blocks, never written to disk |
| Backups | AES-256-GCM with a key derived from `ENCRYPTION_KEY`. There is no second key to save |

Without `ENCRYPTION_KEY` nobody can open the drive, its encrypted files or its backups, not even the
older plain parts through TGDrive. [What to keep outside the server](backup-recovery.md#save-off-host-recovery-material)
