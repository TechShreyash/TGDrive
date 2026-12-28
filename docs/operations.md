# Run, protect and recover TGDrive

[Docs home](README.md) · [Backup & recovery](backup-recovery.md) · [Configuration](configuration.md)

Use this guide to run, move, or upgrade a v2.3 deployment. For v2.2, use the
[tagged operations guide](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/operations.md).

> [!IMPORTANT]
> Keep **one app instance and one worker per drive**. Preserve the database, secrets and persistent volumes across restarts and updates.

| I need to… | Start here |
| --- | --- |
| Start, stop or inspect the app | [Run and monitor](#run-and-monitor) · [Logs](#read-useful-logs) |
| Recover interrupted work | [After a shutdown or network loss](#after-a-shutdown-crash-or-network-loss) |
| Move or reinstall | [Move to another host](#move-to-another-host) · [Reopen the drive](#reopen-after-losing-the-local-installation) |
| Fix lost access | [Connections](#connection-changes) · [Password reset](#forgotten-login-password) |
| Update the app | [Upgrade and rollback](#upgrade-and-rollback) |
| Diagnose an error | [Troubleshooting](#troubleshooting) · [Capacity and waits](performance-tuning.md#diagnose-an-upload-space-wait) |
| Choose a recovery route | [What you need after a loss](backup-recovery.md#what-you-need-after-a-loss) |

## Run and monitor

Run these from the installation folder.

| Action | Local Docker command |
| --- | --- |
| Start the existing container | `docker compose start app` |
| Stop safely | `docker compose stop` |
| Restart | `docker compose restart app` |
| Recent logs | `docker compose logs --tail=100 app` |

Use the same Compose files and project name as your install. For a local
source build, add `-f compose.yaml -f compose.override.yaml -f compose.source.yaml`
after `docker compose`. See [source builds](setup.md#build-from-the-repository-dev-or-local-edits). A server behind its own proxy uses the
[server override](setup.md#docker-compose-on-a-server). In Coolify, use Stop,
Restart, Logs, and Redeploy. Keep Docker running while TGDrive is in use.
Follow [Upgrade and rollback](#upgrade-and-rollback) before changing versions.

Check **Connections** for Telegram access, **Backups** for database,
disk and backups, and **Performance** for queues, caches and cooldowns.
Queue times are estimates.

For an uptime monitor, watch `/health/ready`. It fails when MongoDB or Telegram is
unavailable or the drive needs recovery. It does not test a full file or public
domain. Docker watches `/health/live` instead, which only says that the server
answers, so an outage does not take the whole site offline.

Accepted server jobs continue with the browser closed while TGDrive, MongoDB and
Telegram stay available. A server can keep them running while your laptop is off.

### Read useful logs

Keep `LOG_LEVEL=INFO` for normal use. Match `id`/`job_id` across log events to
follow a transfer. For failures, also read the error and suggested repair in
**Transfers**. Normal entries omit filenames, destinations and source URLs;
routine byte updates and successful polling are quiet.

<details>
<summary>Transfer events and timing fields</summary>

| Event or field | What it tells you |
| --- | --- |
| `Device upload accepted` | Verified server bytes were handed to a durable job; the browser is no longer needed for that file. |
| `receipt_age_seconds` | Time since this receipt was created, including browser pauses and server handoff. Older receipts can report `unknown`. |
| `verify_seconds`, `handoff_seconds` | Verification time and total completion-request time, including waiting for its receipt lock and committing the job. These overlap. |
| `Transfer started`, `Transfer finished` | Bytes, time before first processing and total job lifetime, including waits. |
| `Transfer retry scheduled` or `Transfer waiting` | The cooldown or unavailable Telegram client, automatic retry policy and suggested action. Unchanged waits are not repeated. |
| `Transfer failed` | Job ID, phase, exception type, stable failure category and suggested repair. Inspect the user-facing error in Transfers. |
| Backups, connections, logins, shares, Trash | Saved, skipped or failed backups; which Telegram accounts connected; failed or blocked logins; share links created or revoked (by ID, never token); items trashed, restored or queued for deletion. Passwords and client addresses are never logged. |
| `Automatic tuning` | A resource budget or CPU-based preload cap changed, and why. Telegram account cooldown/recovery is separate from resource sizing. |

</details>

For a reproduced problem, temporarily set `LOG_LEVEL=DEBUG` and recreate/redeploy.
It adds phase changes, tracebacks and provider details; return to INFO afterwards.
Provider warnings/errors remain visible at INFO. Logs go to the process/container
output. Raw HTTP access logs stay disabled because URLs can contain share
credentials. **Review logs before sharing**, even with automatic redaction.

<details>
<summary>Restart policy</summary>

The laptop override leaves TGDrive stopped after reboot. Server restart policy handles process exits; an `unhealthy` check alone does not restart a running container. Inspect logs before restarting. See [Docker restart policies](https://docs.docker.com/engine/containers/start-containers-automatically/).

</details>

## After a shutdown, crash or network loss

Start the **same deployment**, then check **Transfers**, **Connections** and **Backups**. Reopen interrupted videos/downloads.

| Interrupted work | Next step |
| --- | --- |
| Completed file | Its MongoDB [catalog](reference.md#terms-used-here) and Telegram documents survive a normal restart. |
| Browser upload | After a server restart, files that TGDrive had received completely continue by themselves. A file that was still being sent continues where it stopped: by itself in an open tab, or after choosing the same file again. Both need the same data and cache folders. A file whose staged copy is missing or damaged appears as **Failed** in Transfers; start a new upload if it is missing from My Files. TGDrive removes the parts of the failed one from the storage channel after about a day. |
| URL import | An unfinished import appears as **Failed** in Transfers after a restart. Start a new URL import if the file is missing from My Files. |
| Torrent import | An unfinished import appears as **Failed** in Transfers after a restart, including imports waiting for file selection. Start a new torrent import for the files you still need. Files already saved remain in My Files. |
| Telegram outage | Restore connectivity and observe the displayed retry/cooldown time; restarting does not bypass it. |
| Database outage | Writes pause and resume by themselves once MongoDB answers again. |
| Another instance took over the database | Stop the competing instance, then restart this one. |
| Backup/channel copy | Check its status. Only the last confirmed restore point is protected. |
| Full disk | Free unrelated space or disposable cache; keep staged uploads and journals. |

Unfinished upload sessions normally expire after 24 hours of inactivity;
longer interruptions can require a fresh upload. Restart cannot recover deleted
file bytes, missing keys or revoked credentials.

<details>
<summary>Ownership leases and unavailable MongoDB</summary>

After an unclean stop, stop the old app, wait about a minute, then restart once.
Never delete internal ownership records or disable single-instance protection.

Unreachable MongoDB or insufficient permissions rejects startup and owner login.
Restore database access first: local recovery configuration provides no offline
login. A reachable database with a missing/corrupt catalog can permit the owner
recovery screen.

</details>

A running instance renews its ownership every 15 seconds. After an outage or a
paused server of any length, it continues by itself as long as no other instance
took over in the meantime. Until then it refuses changes.

When another instance takes over the database, the older one refuses every
change, logs the reason and stops. Its restart policy starts it again, and it
waits for ownership like any new instance. If this repeats, two deployments use
the same database: stop one of them.

## If someone changed the Telegram channel

Keep Storage Bots as administrators, the channel private and auto-delete off. Repair tokens, membership or permissions in Telegram, then use **Connections → Refresh** and retry; replaced credentials apply when you save.

Missing/replaced documents are detected when checked or accessed; cached bytes can temporarily hide damage. Make changes through TGDrive rather than editing Telegram messages or captions. Restore a [confirmed independent copy](backup-recovery.md#main-channel-lost), or upload the original as a new file. **A database backup cannot recreate missing Telegram bytes.** Do not change channel/database bindings to bypass the error.

<details>
<summary>Channel checks</summary>

Guarded Telegram writes check channel privacy and usable bots' permissions. All bots are asked at once, for up to 15 seconds. A successful check is reused for up to 30 seconds.

- **One bot lost access or a permission:** uploads continue through the other bots. The bot appears in Connections with its problem. TGDrive checks it again after one minute, then less often, up to once an hour.
- **The channel is public, uses auto-delete, or no bot can verify it:** uploads stop until a check succeeds.

Once a day, TGDrive also looks up the messages of up to 100 random stored files and shows a warning if some are missing. This is not a continuous channel audit or a lock on Telegram settings.

</details>

## What is saved where

| Location | Contents |
| --- | --- |
| Telegram | Completed files/parts and encrypted backups |
| MongoDB | Catalog, shares, settings, transfers and recovery state |
| Persistent data/cache volumes | Secrets, sessions, recovery state, unfinished uploads and disposable cache |
| Private `.env` | Database access and deployment configuration |

> [!WARNING]
> **`docker compose down -v` removes persistent volumes**, risking secrets and unfinished uploads. It also deletes the database if you run [MongoDB on the same server](setup.md#mongodb-on-the-same-server). Use `docker compose stop` to stop safely.

Keep the same Compose project name to reuse its volumes. Deleting the app folder
alone does not delete Docker volumes, Telegram documents or MongoDB records;
preserve its private configuration so you can reconnect safely.

### Save these somewhere separate

Keep the [off-host recovery material](backup-recovery.md#save-off-host-recovery-material)
and preserve the volumes for local configuration and recovery state. Use the
[restart guidance](#after-a-shutdown-crash-or-network-loss) for unfinished transfers.

## Move to another host

> [!IMPORTANT]
> **`ENCRYPTION_KEY` cannot be changed when moving to another server.** It is
> the single key for all encrypted TGDrive files in Telegram and your `.tgdb`
> database backup files. The new server must use the exact same original key;
> startup stops if it differs. **Losing it means permanently losing all your
> TGDrive data**—neither encrypted files nor `.tgdb` backups can be recovered.

Before server access ends, save what the replacement installation needs.
Completed files can reopen elsewhere without re-uploading if their catalog and
Telegram documents remain accessible.

1. Keep your MongoDB database accessible. If it is on the old server, move
   it or save a confirmed recovery file and the original `ENCRYPTION_KEY` before access ends.
   If the database is lost, [restore a confirmed backup](backup-recovery.md#restore-after-losing-mongodb);
   only data captured in that restore point returns.
2. Preserve Telegram channel/bot access, private deployment configuration,
   original secrets and your [off-host recovery material](backup-recovery.md#save-off-host-recovery-material).
3. Stop the old instance, then run TGDrive on your laptop or a new server and
   [reopen the existing drive](#reopen-after-losing-the-local-installation).
   **Do not initialize a new catalog over it.**

Sharing and background work stop until the app is reachable again. Check
[interrupted work](#after-a-shutdown-crash-or-network-loss) once the app starts.
If the catalog, channel, or key is missing, first
[choose the matching recovery route](backup-recovery.md#what-you-need-after-a-loss).

See [Keep control of your drive](hosting.md#keep-control-of-your-drive) for access
and recovery essentials.

## Reopen after losing the local installation

If MongoDB and the storage channel survive, reconnect to the same drive using
the original deployment key.

1. Stop the old instance. Use the same version or source commit where possible and
   [copy the configuration template](setup.md#3-configure-your-drive) using the
   command for your system. Use the existing values below.

2. Set the **existing** `MONGODB_URI`, `MONGODB_DATABASE`, `API_ID`, `API_HASH` and
   `STORAGE_CHANNEL`. Keep the original `MAIN_BOT_TOKEN` and `TELEGRAM_ADMIN_IDS`
   if configured. Older `BOT_TOKENS` configurations remain supported; do not
   replace an existing list just to reinstall. Saved Connections are reused.
3. Keep the original `ENCRYPTION_KEY` and any explicitly configured
   `SESSION_SECRET`. To reuse the saved owner password, set `ADMIN_PASSWORD=`
   and omit `ADMIN_PASSWORD_HASH` from the copied template.
   This applies only while the original MongoDB survives. Empty-database recovery
   needs an explicit owner password/hash; see the [recovery checklist](backup-recovery.md#save-off-host-recovery-material).
4. Set `COOKIE_SECURE=false` for local HTTP or `true` for HTTPS. Reuse the
   Compose files for your installation. For a local v2.3 source build, run:

   ```bash
   docker compose -f compose.yaml -f compose.override.yaml -f compose.source.yaml config --quiet
   docker compose -f compose.yaml -f compose.override.yaml -f compose.source.yaml up -d --build
   ```

5. Sign in with the existing password. Confirm that your folders and
   **Connections** appear and that a representative original downloads correctly.
   Review any [interrupted work](#after-a-shutdown-crash-or-network-loss).

For hosting, use [Coolify](setup.md#coolify) or [server Compose](setup.md#docker-compose-on-a-server). Retain surviving persistent volumes. If Atlas paused the cluster, [resume it](https://www.mongodb.com/docs/atlas/pause-terminate-cluster/) first.

<a name="emergency-database-restore"></a>
<a name="encrypted-telegram-backups"></a>

## Backups and database restore

Recovery files, backup channels and database restore are covered in
[Backup & recovery](backup-recovery.md). A normal reinstall reopens the existing
database; restore only when MongoDB is lost, and switch only through explicit
activation.

## Connection changes

Manage accounts in **Connections**; saves apply at once, without a restart. Keep an enabled bot with
channel permissions. **Changing channel ID does not move files**; a different
drive needs its own database.

The Main Bot, which receives files in Telegram, has its own card there. When it is
also a Storage Bot, one new token updates both. `MAIN_BOT_TOKEN` has no effect
once a Main Bot token is saved, and changing it never replaces saved storage
credentials.

### Switch or turn off the Main Bot

Only the bot that received a file can read it. So when you switch to a different
bot, or turn off **Receive files in Telegram**, TGDrive first shows how many
pending imports it will cancel. After you confirm, it:

1. Checks a new bot before anything changes. If the check fails, the current bot
   and its imports continue.
2. Cancels the pending imports and frees their temporary disk space. Files
   already saved stay in your drive.
3. Removes temporary copies from the storage channel while the old bot is still
   connected. If it cannot confirm one, such as after the old token was revoked,
   **Transfers** shows **Review temporary copy**.
4. Connects the new bot. If that fails later, **Connections** shows the reason
   and TGDrive keeps trying.

Send unsaved files again, to the new bot or after turning the bot back on. A new
token for the *same* bot cancels nothing. The on/off choice survives a restart.

Finish or cancel unfinished/failed transfers before changing accounts, enabled
states or API credentials. With work pending, repair only the token/session for
the **same account**; TGDrive verifies its identity.

### Revoked tokens, removed sessions and lost channel access

After its three native Telegram connection retries finish, TGDrive automatically
retries transient transport failures with a normal 5–30 second backoff. Account cooldowns and
provider FloodWaits can extend the wait beyond 30 seconds. Each connect and
same-account verification attempt has a 45-second timeout; native connection
cleanup has no hard deadline, so these are not total recovery-time bounds.

Repair reuses the existing session and verifies the original account before
resuming bot actions. It does not sign in again, replace credentials, clear
account cooldowns/quarantine or retry failed upload jobs automatically. Check
**Connections** and **Transfers** after connectivity returns; preserve staged
bytes and retry the existing job when needed.

Problems with their account status code, and the repair:

- **Revoked bot token** (`TELEGRAM_CREDENTIALS_REVOKED`): Replace with a valid token for
  the same bot, then retry.
- **Expired/removed Premium session** (`TELEGRAM_CREDENTIALS_REVOKED`): Reconnect the
  same account through **Connections**, then retry. Changed identity also requires
  verification of the original account.
- **Missing channel permissions**: Restore membership/admin rights, Refresh and retry. A
  still-connected client can resume after a successful check.
- **Network/Telegram wait** (`TELEGRAM_RECONNECTING`): Automatic transport retry is in
  progress. Restore connectivity and follow retry/cooldown status.
- **Other verification failure** (`TELEGRAM_CONNECTION_UNAVAILABLE`): Automatic repair
  stopped. Open Connections and verify or refresh the account.

<details>
<summary>Why an upload may need its original account</summary>

Failed accounts are excluded from new work. Healthy accounts can serve eligible reads. An upload part can switch accounts only before dispatch. After dispatch, TGDrive keeps its sender, request ID and staged bytes for retries during the same server run. If the sender loses access, restore it in Connections before retrying. If a browser upload shows **Failed** after a restart, check My Files and start a new upload if the file is missing.

The independent backup bot has separate credentials and permissions; check its [backup status](backup-recovery.md) too.

</details>

## HTTPS and private configuration

For public access, use an HTTPS reverse proxy, `COOKIE_SECURE=true` and a private
app port. Trust only your actual proxy's addresses
([how to set this up](setup.md#https-in-front-of-tgdrive)). Preserve authorization/cache
headers; do not let a proxy/CDN cache private responses or share URLs.
Keep `ALLOW_PRIVATE_REMOTE_URLS=false` unless internal-network imports are intentional.

### Can TGDrive run over HTTP?

**On localhost:** the local Compose setup uses `http://127.0.0.1:8000` with
`COOKIE_SECURE=false`. Browsers allow the required APIs on
[loopback addresses](https://developer.mozilla.org/en-US/docs/Web/Security/Defenses/Secure_Contexts).

**From another device, including on a LAN: use HTTPS.** Plain HTTP can break
upload IDs, resume verification and media actions, and exposes passwords,
sessions and traffic. `COOKIE_SECURE=false` does not fix those browser requirements.
Hosted Compose explicitly enables secure cookies; `.env` alone cannot override it.

Use your own domain with a valid certificate. Coolify's generated
[`sslip.io` address](https://coolify.io/docs/core/networking/domains) uses HTTP;
shared-domain [certificate issuance limits](https://letsencrypt.org/docs/rate-limits/)
can prevent HTTPS setup. They do not limit requests once a valid certificate exists.

### Protect a public deployment

Use a password-manager-generated password or unique passphrase of at least 15
characters, and protect Telegram/MongoDB accounts. TGDrive accepts a 12-character
minimum and has no built-in second factor or passkeys. Public deployments should
also limit login traffic at the reverse proxy; the app's per-IP throttle resets
after restart. Keep secrets and share links out of Git/logs; review even redacted
logs before sharing. See [security boundaries](reference.md#security-and-privacy).

<details>
<summary>Change credentials and verify public access</summary>

Follow [password reset](#forgotten-login-password), or set `ADMIN_PASSWORD_HASH`
with `ADMIN_PASSWORD` empty. Verify the new login works and the old
password/session fails. Restarts with unchanged credentials preserve sessions.
Revoke shares separately in **Shared Links**.

After exposure, rotate the affected provider credential and `SESSION_SECRET` as
needed. Preserve `ENCRYPTION_KEY` and older archives' matching keys; changing a
login or provider credential does not re-encrypt files. Restores/rollbacks can
reintroduce older credentials or shares.

Reusing an old owner credential together with its old `SESSION_SECRET` can make
unexpired old cookies valid again. Choose a fresh signing secret when prior
sessions must remain invalid, and review shared links separately.

After HTTPS setup, test owner login/upload, denied private access in an incognito browser, a scoped share and its revocation. Confirm the direct app port is unreachable publicly.

</details>

## Forgotten login password

TGDrive has no email-based reset or way to reveal a password from its hash. You
can reset access if you control the deployment's private environment or `.env`:

1. Set a new private `ADMIN_PASSWORD` of at least 12 characters and clear
   `ADMIN_PASSWORD_HASH`. TGDrive hashes the password internally. An empty hash
   value is sufficient. Keep the replacement explicitly configured; missing owner
   credentials can reuse the original hash saved during setup.
2. Recreate the app container with `docker compose up -d --force-recreate app`,
   passing the same Compose files and project name you use to start TGDrive.
   Keep the existing database and volumes. For the local build from `dev`, run:

   ~~~bash
   docker compose -f compose.yaml -f compose.override.yaml -f compose.source.yaml up -d --force-recreate app
   ~~~

   In Coolify, update the private variables and choose **Redeploy**.
3. Confirm the new password works in a private browser window and the old
   password/session fails. Changing the effective credential invalidates that
   password's existing browser sessions after restart. Shared links are separate.

For a demo's private administrator password, set `DEMO_ADMIN_PASSWORD` and clear
`DEMO_ADMIN_PASSWORD_HASH` in the deployment environment, then recreate/redeploy.
It does not change `ADMIN_PASSWORD`. Rotating or removing this credential
invalidates elevated demo sessions; ordinary visitor sessions remain independent.
Rotate `SESSION_SECRET` too when both session types must be invalidated, and
avoid restoring old credentials and signing secrets together.

If you also lost access to the server, recover the hosting/deployment account
first. TGDrive cannot reset a Telegram, MongoDB or hosting provider account.
See [password and session storage](reference.md#owner-authentication).

Login password resets do not change `ENCRYPTION_KEY` or affect backups.

## Upgrade and rollback

1. Finish active work. Keep a confirmed backup and the matching key off-host.
   Record what runs now, the Compose project name, and your private deployment settings:

   ~~~bash
   # A build from source:
   git rev-parse HEAD
   # A ready-made image:
   docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' \
     "$(docker compose ps -q app)"
   ~~~

2. Choose the target revision. For a v2.3 development build, follow
   [Build from the repository](setup.md#build-from-the-repository-dev-or-local-edits).
   For an already published image version, pin that version or digest with
   `TGDRIVE_IMAGE` and use its matching Compose files.
3. Stop the current application. Keep its MongoDB database, storage channel,
   project name, and volumes. If you are upgrading a v2.0–v2.2 database, follow
   the [in-place upgrade](#upgrade-from-22-or-earlier) before starting v2.3.
4. Start the target revision with its usual Compose arguments or redeploy it
   through Coolify. Sign in, check **Connections**, and download a known
   original. [Confirm a new backup](backup-recovery.md#how-backups-work).

**Before a rollback, wait until Transfers shows no unfinished upload.** This version
continues uploads after a restart. An older one marks them as failed and
deletes the received bytes, so you would have to upload those files again.
Earlier 2.3 builds run at most 8 **Concurrent transfers**
([what changes](release.md#upgrading-from-v23)). For one of them, also
[revoke the renamed Download Links](backup-recovery.md#go-back-to-an-earlier-23-version)
that it can't back up.

For a rollback within a compatible database format, stop the current app and
redeploy the recorded image digest or source revision using its own Compose
files. Check that you can sign in, open the expected files, and download a
representative original. For a build from source, get the recorded revision like this,
then repeat your build command:

~~~bash
git fetch --depth 1 origin <recorded-revision>
git checkout <recorded-revision>
~~~

`git switch dev` brings you back to the development version. For a
[ready-made image](setup.md#use-a-ready-made-image), put the recorded revision in place of
`dev` in `TGDRIVE_IMAGE` and repeat `up -d`.

To return to v2.2 after the schema upgrade, stop v2.3 and restore the pre-upgrade
archive with its original recovery key in a separate empty database using
[tagged v2.2.0](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/backup-recovery.md).
Keep the upgraded database available for inspection. v2.2 cannot open a backup
made by v2.3.

### Upgrade from 2.2 or earlier

1. Save a confirmed [v2.2 backup and its matching recovery key](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/backup-recovery.md#save-your-recovery-file-and-key)
   and the original configuration off the host. Stop v2.2. Retain the old independent copy
   until a new restore point is verified.
2. [Generate and save the v2.3 key](setup.md#save-your-encryption-key).
   Add it as `ENCRYPTION_KEY` to your existing configuration.
3. Start v2.3 with the same MongoDB, channel, volumes, and project name.
   The log shows `Upgrading the TGDrive 2.2 catalog` and then
   `TGDrive 2.2 catalog upgrade finished`.
4. Check representative files, folders, shares, original downloads, and
   **Connections**. If v2.2 had an independent backup channel, set it up again
   in [Backups](backup-recovery.md#add-a-backup-channel).
5. If you send files to your bot, open **Connections → Main Bot** and check that
   it is connected. It now needs **Post Messages** and **Delete Messages** in the
   storage channel, and stays off until it has them.
   [What changed for the bot](release.md#telegram-bot-in-v23).
6. [Confirm a new backup](backup-recovery.md#how-backups-work) before retiring
   old resources. Keep the v2.2 archive and matching key for rollback.

| What happens | Detail |
| --- | --- |
| Safety copy first | Supported recovery collections, runtime and replica records are written to a unique `DATA_DIR/upgrade-2.2-<time>-<random>.json.gz` with mode `0600`. The file and directory are synced before migration; retries reuse the recorded original. It includes sensitive raw settings, omits optional telemetry and is not a `.tgdb` import. Keep it private; it does not replace an off-host 2.2 backup. |
| Kept | Files, folders, Trash, stars, shares, connections, settings, sessions and share links. `SESSION_SECRET` is kept, so old links still work. |
| Added | Search words, type groups, drive totals, record expiry and the encryption-key check. |
| Removed | The saved 2.2 `MONGODB_BACKUP_KEY` and an unused index. Current backup keys derive from `ENCRYPTION_KEY`; keep the old key for old archives. |
| Backup channel | 2.2's independent channel progress can't be read by 2.3, so it starts from scratch. Its messages stay in Telegram; the old files are renamed `channel-backup.sqlite3.2.2-unused` and `replica-bootstrap.json.2.2-unused`. |
| Telegram files | Not touched. Files uploaded by 2.2 stay unencrypted and readable; new uploads are encrypted. |
| Interrupted | The version is raised last, so the upgrade runs again on the next start. On an upgraded drive it does nothing. |

If a retry reports a missing or unsafe migration copy, stop and preserve the
database and volumes. Recover the original file at its recorded path with
owner-only permissions before restarting. Do not replace it with a dump taken
after a partial migration or remove the recorded copy name to bypass the error.

Use the [rollback procedure](#upgrade-and-rollback) to run v2.2 again after
upgrading. To recover from an archive instead of migrating a surviving
database, [open it with its original key](backup-recovery.md#upgrade-or-restore-an-older-drive).

## Troubleshooting

| Symptom | Check |
| --- | --- |
| TGDrive is slow | Run a [speed check](performance-tuning.md#run-a-speed-check). It names the slowest part. |
| Every page is slow | Measure the [distance to MongoDB](performance-tuning.md#database-distance). |
| MongoDB cannot connect | URI/password, Atlas Network Access, cluster availability and permissions |
| Startup exits; website unavailable | Correct MongoDB configuration, authentication, network access and replica-set transaction support. A pristine database initializes automatically; existing or incomplete state requires recovery. See [setup](setup.md). |
| Another installation owns the database | Stop the old app and let its lease expire. After a forced stop this takes about 20 seconds with the same data volume, and up to a minute without it. On Coolify, check that it [does not start two containers at once](setup.md#coolify-with-the-docker-image-type). |
| Catalog missing | Verify database name and use [recovery](backup-recovery.md); preserve the database, volumes, secrets and unfinished bytes. Do not clear a volume to bypass recovery. |
| Old transfer stuck after a fresh install | It is saved in this browser only. Cancel marks it cancelled when the server no longer knows it. |
| A saved account shows an error | It could not connect. Fix the token, session or channel permissions, then use **Connections → Refresh**. |
| Backup fails or the recovery file cannot open | [Confirm pin and backup status](backup-recovery.md#how-backups-work). [Choose the version and key for the archive](backup-recovery.md#upgrade-or-restore-an-older-drive). |
| The image cannot be pulled, or the build is `Killed` | [Use a ready-made image](setup.md#use-a-ready-made-image). |
| Sign-in fails with **Cross-origin requests are not allowed** | Your proxy must send `Host` and `X-Forwarded-Proto`. If it runs in a container or on another server, [trust its address](setup.md#https-in-front-of-tgdrive). |
| Upload waits for server space | [Read the staging budget, reservations, and available space](performance-tuning.md#diagnose-an-upload-space-wait). |
| `ACTIVATION_RESOURCE_LIMIT` | Preserve the rejected pending record, database, volumes and keys. Follow the separate-deployment procedure only with an intact compatible archive; [prerequisites and limits](backup-recovery.md#restore-after-losing-mongodb). |
| Upload cannot resume | Reselect the original in the existing transfer. Start a new upload for files shown as **Failed**. |
| Archive job fails | Read its error in Transfers, free temporary server storage if needed, then retry the existing job. Unsupported, encrypted or damaged archives need a corrected source; non-Docker installations also need libarchive. Earlier committed outputs remain; see [archive workflow and limits](guides/files.md#create-zips-and-extract-archives). |
| Video/download slow or fails | Check [performance](performance.md), connections and the Telegram document; unsupported codecs need original download. |
| Browser slow, server download fast | Check [HTTP delivery](#http-delivery-and-proxy-configuration). |
| Preload incomplete | Check effective cache tier/free space; full coverage includes integrity overhead. |
| Copied private URL fails | Use Copy download link or an explicit share; owner URLs require its cookie. |
| Revoked share still plays | Already received/buffered bytes cannot be recalled. |
| URL import interrupted | In Transfers, retry an eligible failed job. After a server restart ends a job, submit a new URL import. |

<a name="disposable-media-cache-and-preloads"></a>
<a name="tune-a-busy-installation"></a>

## Media cache and slow installations

The media cache is disposable: when TGDrive is stopped, `DATA_DIR/media-cache`
can be removed and rebuilt on demand. Use **Preloads** to inspect,
cancel or evict cached files.

> [!WARNING]
> Never clear upload receipts, staged payloads or backup sources as cache.

For queues, cache reuse and server or bot capacity, follow the
[load and capacity guide](performance-tuning.md).

## HTTP delivery and proxy configuration

TGDrive sends `Alt-Svc: clear`; the supplied Compose middleware also sets it at
the Coolify/Traefik edge to clear cached alternative-service advertisements.
An external CDN can apply its own protocol policy. Inspect the browser's actual
connection protocol; a response header alone does not establish it.

<details>
<summary>External proxies and existing custom rules</summary>

Traefik can append its own advertisement, so the Compose middleware ensures the final edge response carries the policy. An external CDN/proxy must preserve it, range/length headers and streaming delivery. Avoid compression of byte-addressed responses; TGDrive supplies `Content-Encoding: identity`.

TGDrive compresses its own interface files and API JSON with zstd or gzip, so a
proxy does not need to. File, stream and range responses are never compressed.
Interface files have a content hash in their names and are cached for a year
(`immutable`); fonts are cached for 30 days, and pages are never stored.

Remove temporary custom rules once the updated app/Compose supplies the policy. Redundant routers can break when domains/services change. Coolify watches dynamic files; main proxy Compose edits need restart and must be saved through its UI.

The default follows one reproduced slowdown, not a universal QUIC claim: on 18 October 2026 the same 17.8 MB MP4 took 93.7 seconds over HTTP/3 and 1.0 second over HTTP/2 on the tested connection. References: [Coolify Traefik](https://coolify.io/docs/core/networking/proxy/traefik/overview), [Traefik HTTP/3](https://doc.traefik.io/traefik/reference/install-configuration/entrypoints/#http3), [Alt-Svc specification](https://www.rfc-editor.org/rfc/rfc7838.html#section-3.1).

For a Cloudflare-proxied deployment with slow playback, compare the same ranges
and cache state over HTTP/2 and HTTP/3, inspecting browser timing and origin
logs. Cloudflare's [HTTP/3 setting](https://developers.cloudflare.com/speed/optimization/protocol/http3/)
controls the visitor-to-Cloudflare connection, not HTTP/3 at the TGDrive origin.
Change it only when that comparison identifies a problem.

TGDrive's resumable uploads send **8 MiB per request**, below Cloudflare Free's
documented **100 MB** ceiling. A lower configured body limit, rate limit or
timeout can still reject them ([Cloudflare 413 guidance](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/4xx-client-error/error-413/)).
For failed uploads, inspect the failing response, Cloudflare Security Events and
origin logs. If a specific WAF rule is responsible, scope any
[exception](https://developers.cloudflare.com/waf/custom-rules/skip/) to that
hostname, method and receipt path, keeping logging and login protection. Do not
apply a blanket upload-path security bypass.

</details>
