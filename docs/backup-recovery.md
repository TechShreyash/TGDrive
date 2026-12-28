# Backup & recovery

[Docs home](README.md) · [Operations](operations.md) · [Configuration](configuration.md)

Use this guide to protect the drive or choose what to restore. For a published
v2.2.0 installation, use its [tagged backup and recovery guide](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/backup-recovery.md).

<a name="choose-a-recovery-route"></a>
<a name="choose-the-right-mongodb-recovery-route"></a>

## What you need after a loss

Start with the resources that are still accessible. A TGDrive recovery file
contains the catalog and file locations. Recovery needs a Telegram channel
that still holds the file parts.

| What you lost | What you need and where to start |
| --- | --- |
| The server | The surviving MongoDB database and storage channel, the original `ENCRYPTION_KEY`, and your [deployment configuration](#save-off-host-recovery-material). [Reopen the same drive](operations.md#reopen-after-losing-the-local-installation). |
| MongoDB | A confirmed pinned backup or compatible downloaded `.tgdb`, the original `ENCRYPTION_KEY`, access to a surviving channel, explicit owner credentials, and an empty dedicated database. [Restore the catalog](#restore-after-losing-mongodb). |
| The main Telegram channel, with or without MongoDB | A [confirmed independent backup](#add-a-backup-channel), access to its channel and bot, the original `ENCRYPTION_KEY`, and an empty replacement main channel. Use an empty dedicated database and explicit owner credentials if MongoDB was also lost. [Rebuild the main channel](#main-channel-lost). |
| The backup channel | The surviving main channel and its catalog. [Replace the backup channel](#backup-channel-lost). |
| Both Telegram channels | Recover the original files from external copies. A catalog backup alone has only the locations of the missing file parts. |
| `ENCRYPTION_KEY` | Retrieve the original key from off-host storage. TGDrive needs it to open the drive, encrypted files, and current backups. [Encryption coverage](reference.md#stored-file-encryption). |

[Create and confirm a backup](#how-backups-work) ·
[Save recovery material](#save-off-host-recovery-material) ·
[Upgrade or recover a v2.2 drive](#upgrade-or-restore-an-older-drive)

<a name="save-your-recovery-file-and-key"></a>
<a name="keep-the-mongodb-recovery-kit-outside-the-server"></a>

## Save off-host recovery material

> [!IMPORTANT]
> **`ENCRYPTION_KEY` is the only key for everything.** It encrypts both your
> TGDrive files in Telegram and your `.tgdb` database backup files. The owner
> must always keep a copy off-host, and it **cannot be changed** when moving to
> another server, reinstalling, or restoring. **Losing it means permanently
> losing all your TGDrive data**—neither encrypted files nor `.tgdb` backups can
> be recovered.

| Keep | Where or why |
| --- | --- |
| Original `ENCRYPTION_KEY` | Single key for encrypted TGDrive files and `.tgdb` database backups. Store it in a password manager apart from the archive. It cannot be changed; use the exact same key for every restart, reinstall, server move, or restore. |
| Confirmed downloaded `.tgdb` | Record the backup date and TGDrive version with the file. Keep a copy off-host and outside Telegram. |
| Private deployment configuration | Preserve the MongoDB URI and database name, Telegram API ID and hash, storage channel ID, and bot tokens. Include `MAIN_BOT_TOKEN` and `TELEGRAM_ADMIN_IDS` if set. Preserve `SESSION_SECRET`. Auto-generated deployment secrets live in the private `DATA_DIR/deployment-secrets.json`. |
| Owner credentials | Supply an explicit `ADMIN_PASSWORD` or `ADMIN_PASSWORD_HASH` when restoring into an empty database. Reopening a surviving MongoDB can reuse its saved hash. |
| Telegram administrator access | Retain access to the storage channel and, if configured, the independent backup channel and its bot credentials. Keep both channels private with auto-delete off. |

Keep separate copies of valuable originals. The archive excludes file bytes,
unfinished upload staging, and browser sessions. Keep persistent volumes for
local configuration and recovery state. Use the
[interrupted-work guidance](operations.md#after-a-shutdown-crash-or-network-loss)
for unfinished transfers.

<a name="automatic-database-backups"></a>
<a name="make-and-check-a-mongodb-backup"></a>
<a name="what-the-recovery-file-contains"></a>

## How backups work

1. Open **Backups** and choose **Back Up Now**.
2. Wait for **Last Confirmed Telegram Backup** to show the expected backup.
   Open the storage channel in Telegram and check that it pins the recovery
   file. Bots that publish backups need **Edit Messages** to pin them.
3. Choose **Download backup** under **Backups and recovery** and save the
   file with your [off-host recovery material](#save-off-host-recovery-material).
4. If you enabled an independent channel, check **Independent backup** for
   **Current revision confirmed** and confirm the expected date and recovery
   pin in the backup channel. Follow [Add a backup channel](#add-a-backup-channel) if
   you need a copy that can survive loss of the main channel.

| What you see | What it confirms |
| --- | --- |
| **Saved to MongoDB** | The catalog is saved in the live database. |
| **Last Confirmed Telegram Backup** | The newest confirmed backup in either channel. Check the actual pin before relying on automatic discovery. |
| **Saved in the main channel. The backup channel waits until** a time | A restore would bring back the latest changes. The backup channel gets them later, without your help. |
| **Backup confirmed** in **Backups and recovery** | The independent channel has a verified restore point. Later changes can still be waiting for the next point. |
| **Download backup** is available | An intact local recovery file is available. It can be an older point or have an unverified pin. |

Permanent delete does not wait for a backup. The next backup records it, and older
restore points can still contain the item.

<details>
<summary>Backup contents, schedule and retry behavior</summary>

The `.tgdb` contains supported durable MongoDB collections, including the
catalog and locations of Telegram file parts. TGDrive compresses it and
encrypts it with AES-256-GCM using a key derived from `ENCRYPTION_KEY`. The
archive excludes original file bytes, unfinished staging, browser sessions,
[WebDAV](guides/webdav.md) app passwords and diagnostic telemetry. Keep database-native or provider backups too if
you need separate database history.

Backups follow your changes. One is made about 10 minutes after the changes
stop, and at most about once an hour while the drive is busy. A drive without
changes is also saved once a day, because settings and reading positions can
still have changed. [Schedule setting](reference.md#persistence-and-initialization)

A large drive needs more work for each backup. The time between two backups is
therefore at least 20 times the processor time of the last one, up to one day, so
backups use about 5 % of one processor core at most. TGDrive also makes no
scheduled backup in the first five minutes after a start.

**Back Up Now** makes one at once. A long backup continues after the button is
ready again; **Check Again** shows its state. Only an unfinished recovery blocks
it.

With a backup channel, one backup covers both channels. The main channel does not
depend on it: **Back Up Now** saves in the main channel alone if the backup channel
is paused, fails, or must wait for Telegram, and the page says so. The schedule
does the same when the backup channel is paused, reports an error, must wait more
than five minutes, or is more than an hour late. The backup channel catches up
later. **Backups** asks for your attention if it stays behind for two days.

Pausing the backup channel or stopping TGDrive ends a running backup within about
a second. The last confirmed backup stays. An unfinished backup file is removed and
made again later; copying to the backup channel continues where it stopped.

An upload can reach 100% while verification and publication are pending. If
pinning fails, TGDrive retains the last confirmed time and retries the same
verified message when permissions and Telegram cooldown allow. The retry state
survives a restart with the same MongoDB. A backup that can never finish, for
example because its bot was removed, makes way for a new one. The last confirmed
backup stays available until a new one is confirmed, also after an update.

Before TGDrive pins a new backup, it looks at the pinned one. It stops with a
message if that backup is newer or belongs to another drive, because a second
installation may be using the channel. Stop the second one. If this is the right
installation, unpin that message in Telegram and choose **Back Up Now**, or
**Retry** with a backup channel.

TGDrive also checks what a restore would need. Once a week it opens the pinned
backup like a restore does, without changing anything, and it looks for files
whose messages are gone from Telegram. Both run slowly in the background. If the
pinned backup cannot be opened, TGDrive makes a new one.

A pin check describes the state at the time of verification. A changed pin or
lost Telegram access can make automatic discovery unverified while a downloaded
copy remains usable. Independent channel confirmation and old main-channel
history are reported separately. TGDrive checks a downloaded file against its
own saved digest, and keeps older eligible copies available when a newer
publication is pending. [Independent backup timing](architecture.md#independent-backup-pacing-and-verification)

</details>

<details>
<summary>Recovery file limits and staging requirements</summary>

Current V2 export, inspection, replica mapping and activation use private disk
staging and bounded records. The former aggregate 10,000-record, 8 MiB database
and 16 MiB expanded-metadata caps do not apply to this staged path.

| Staged recovery boundary | Limit |
| --- | --- |
| Encrypted recovery file, including HTTP import and Telegram retrieval | 2000 MiB (2,097,152,000 bytes) |
| One decoded BSON record | 16 MiB |
| V2 token or whitespace interval | Nominal 32 MiB with up to 64 KiB buffered allowance: 33,619,968 bytes |
| V2 parsed record/header value | Nominal 32 MiB with up to 128 KiB buffered allowance: 33,685,504 bytes |
| Combined map fields and array entries | 65,536 recursively per parsed value/record |
| Parser nesting | 128 levels |
| Total records and expanded metadata | No fixed aggregate count/byte cap; physical disk admission still applies |

The V2 byte figures are conservative buffered bounds; exact acceptance depends
on chunk alignment and the other record guards. Activation and recovery run
exclusively on V2 staged snapshots; obsolete V1 inline recovery records are
rejected with instructions to re-inspect or re-import a V2 snapshot, while
bounded decoding still guards preserved manifests against excessive allocation.

Recovery verifies the complete authentication tag before decompressing or
parsing records. It still needs room for the encrypted file, compressed
plaintext, expanded JSON, validation/mapping indexes and the preserved
pre-activation database copy. Several can coexist; allow for their expanded
sizes and the disk reserve, rather than only the `.tgdb` size. Destination
MongoDB also needs room for restored records, indexes and transaction overhead;
local staging does not reserve provider quota.

On a memory-constrained host, keep recovery staging in `DATA_DIR` and
`CACHE_DIR` on disk-backed filesystems with enough free space. A tmpfs/RAM-disk
mount consumes memory from the host/container budget; it is not extra disk
headroom. Staging expanded JSON and validation indexes there can exhaust RAM
despite bounded record processing.

Temporary recovery metadata can contain credentials and plaintext. It uses
private files but is not encrypted by `ENCRYPTION_KEY`; protect the host and
volumes. The final `.tgdb` remains encrypted. Keep independent MongoDB backups
and valuable originals. A failed snapshot/publication does not replace the last
confirmed backup; that older point cannot cover later changes.

Paged browsing and a file below these limits do not establish that recovery
will fit a particular host. Small-host acceptance remains provisional pending
complete-pipeline recovery evidence. One synthetic 10,001-file V2 pipeline
completed with disk-backed staging in a 256 MiB container without swap; its
MongoDB ran outside that container. This is not a guarantee for other catalogs,
database quotas or hosts. A second Telegram channel does not remove these
resource requirements.

</details>

<a name="restore-a-lost-database-from-telegram"></a>

## Restore after losing MongoDB

1. Stop the old instance and prepare a separate empty dedicated MongoDB database.
   Point `MONGODB_URI` and, if set, `MONGODB_DATABASE` at it. Keep the original
   `ENCRYPTION_KEY`, working channel configuration, and an explicit
   `ADMIN_PASSWORD` or `ADMIN_PASSWORD_HASH`. If MongoDB ran
   [on the lost server](setup.md#mongodb-on-the-same-server), use the same Compose files
   on the new server. Its database starts empty.
2. Start TGDrive and sign in. In **Storage recovery**, choose the backup source.

   | Source or status | Action |
   | --- | --- |
   | **Backup found** | Check the date and file count, then choose **Restore drive**. TGDrive checks the recorded Telegram messages and lists missing files; they never stop the restore. |
   | Downloaded archive | Open **Restore backup**, select the `.tgdb` and choose **Inspect backup**. If the saved bot token was revoked, supply a working token under **Channel access changed?**. |
   | **Telegram backup not confirmed** | Read the reason shown on the recovery screen. Check the bot's channel permissions and the original key, then restart TGDrive or inspect a saved recovery file. After a Telegram pause or a connection problem, TGDrive checks again by itself at the time shown. |

3. After inspecting a downloaded archive, check the revision and source channel
   under **Recovery copy found**. Select **Restore the database only on this
   surviving channel**. Enter the channel ID to confirm and choose **Verify
   and prepare database restore**. Wait for **Recovered drive verified** and
   choose **Activate recovered drive** after typing the channel ID again.
4. Restart TGDrive when prompted: `docker compose restart app`, or **Restart** in Coolify.
   [Verify the recovered drive](#verify-the-recovered-drive).

A file whose messages are gone from Telegram stays in the drive, with its name
and folder, but it cannot be opened. TGDrive shows how many there are and their
names; **Download report** has up to 1,000 of them. All other files are restored.
A restore checks up to 20,000 stored messages. If the drive has more, or Telegram
asks for a pause, the rest is checked in the background after the restart.

The restored drive is written next to the old data and takes its place in one
short step. If the server stops before that step, nothing has changed. If it stops
after it, the next start finishes the restore.

> [!WARNING]
> Keep `DATA_DIR` on a persistent volume. TGDrive warns at startup when a
> container would lose it with the next update. If a prepared restore is lost this
> way, TGDrive says so, changes nothing, and you can start the restore again.

Startup checks the current storage channel pin. It opens **Storage recovery**
when the pin identifies a backup, the check is inconclusive, or saved drive
state requires recovery. TGDrive can create an empty catalog after it verifies
that a writable storage channel has no pin and MongoDB has no saved drive state.
Older unpinned archives remain in Telegram. If an expected checkpoint is
missing, pin a known TGDrive recovery message and restart, or inspect the
saved archive. If TGDrive opens an empty drive, preserve the original resources,
then open **Backups → Restore backup**. Select the saved archive, choose
**Inspect backup**, and follow step 3. An existing catalog with a mismatched
key stops startup before serving files.

You can still browse, download, view transfer history, and open transfer
locations on a healthy main drive when a Channel Backup operation pauses writes.
If the main drive itself needs recovery, its recovery restrictions apply.

<details>
<summary>Troubleshoot recovery file inspection</summary>

A recognized `drive.json` pin directs
[version-compatible recovery](#upgrade-or-restore-an-older-drive).
`RECOVERY_FILE_NEWER` means that a newer TGDrive made the file; update first.
`BACKUP_KEY_MISMATCH` covers authentication failures, including a mismatched
key or altered ciphertext. `RECOVERY_FILE_INVALID` identifies malformed
structure or authenticated invalid metadata. Resource rejection has its own
error. Preserve the archive and investigate the reported condition before
retrying. If an invalid replacement is rejected, TGDrive identifies the
previous option by backup revision and channel.

</details>

<details>
<summary>Recover if an older pending activation exceeds resource limits</summary>

**If an older pending activation is rejected with `ACTIVATION_RESOURCE_LIMIT`**,
preserve it. Repeating inspection in the blocked deployment does not replace
that record, and there is no in-place bypass for an unreadable activation phase.
This resource rejection does not establish that the original archive is corrupt.

The effective whole-value ceiling is **32 MiB (33,554,432 bytes)**, counted over
the entire serialized UTF-8 value, including whitespace, before decoding. The
separate **64 MiB compatibility admission ceiling** does not enlarge that limit.
The **65,536-entry budget** counts every map field and array entry recursively
across the whole legacy value; nesting is capped at **128**, and token guards
also apply. These admission bounds do not establish the memory needed by
accepted decoded objects and validation copies. Resource rejection stops
startup before catalog initialization and preserves the input; normal controls
do not clear the rejected record.

1. Stop the old instance. Preserve its database, volumes, pending activation
   record, recovery archives and original keys.
2. Prepare a separate recovery deployment with fresh `DATA_DIR`/`CACHE_DIR`
   volumes, a distinct Compose project name and an empty dedicated MongoDB
   database. Use the original `ENCRYPTION_KEY`, an intact compatible recovery
   file and working channel access. Supply explicit owner login credentials
   (`ADMIN_PASSWORD` or `ADMIN_PASSWORD_HASH`) for the empty database.
3. Inspect and restore the compatible `.tgdb` file through the staged recovery
   path in that separate deployment, then restart when asked.
4. Verify the restore point, representative original downloads, shares and
   Connections before retiring any old resources. Retain the original recovery
   material until recovery is verified.

If the original archive is unavailable, this fallback is not established.
Preserve the pending activation record and the old deployment; do not remove
the record to force startup or assume that it can replace the missing archive.

</details>

## Verify the recovered drive

1. Sign in and confirm the expected channel, restore point, and representative
   files and folders. Check **Connections** and sign in again to Telegram user
   accounts if requested.
2. In **Connections → Main Bot**, turn on **Receive files in Telegram** when this
   drive should accept files from your bot. A backup restores the bot's token and
   your allowed users, but the bot stays off, even if `MAIN_BOT_TOKEN` is set.
   Turn it off on the original drive first if that still runs, so that both do
   not import the same files.
3. Download a representative original. Include a split file if the drive has
   one. Compare the download with a known copy using the
   [first download check](setup.md#5-open-your-drive).
4. Open a share you expect to survive from a signed-out browser. Check
   **Backups** and [confirm a fresh restore point](#how-backups-work) before
   retiring old resources.

<a name="set-up-an-independent-backup-channel"></a>
<a name="enable-and-confirm-the-first-copy"></a>

## Add a backup channel

A second private channel protects files included in its last confirmed restore
point if the main channel is lost. Both channels still depend on Telegram.

1. Create a private channel and a separate bot using **another Telegram
   account**. Keep independent access to that account. Add the bot as an
   administrator in **both channels** with post,
   edit, delete and pin rights.
2. Choose **Backups → Set up backup channel**, enter the channel ID and
   bot token, confirm, then **Verify and start backup**.
3. Leave TGDrive running and [verify the independent backup](#how-backups-work).
   The browser can close.

TGDrive checks bot/channel access, but cannot verify separate human ownership.
Media copies happen inside Telegram without downloading original files. New
changes are copied on the [backup schedule](#how-backups-work). Encrypted files
stay encrypted in the copy.

If Telegram no longer has a file, the backup is still made. **Backups** names the
files that could not be copied; every other file is protected.

A channel that already holds an older backup of this same drive can be set up
again. The files in it are used again instead of being copied a second time.
[Pacing and verification](architecture.md#independent-backup-pacing-and-verification).

<a name="recover-a-lost-main-channel-from-a-surviving-channel"></a>

### Main channel lost

1. On **Storage recovery**, or in **Backups → Restore backup** if the catalog
   opens, expand **Main channel lost: restore from the backup channel**. Enter **Surviving backup channel ID** and **Surviving backup bot
   token**, then **Find backup**.
2. Create an empty private main channel. Add the backup bot and a separate
   Storage Bot as administrators. Enter the new channel ID and Storage Bot token, confirm,
   then **Copy to new main channel**.
3. Wait for **Recovered drive verified**, type the channel ID and choose
   **Activate recovered drive**. Restart when asked.
4. Set `STORAGE_CHANNEL` in your deployment to the new main channel. TGDrive
   remembers it in `DATA_DIR`, but a new server knows only your settings.

The backup channel's files stay in place and keep their backup role.
[Verify the recovered drive](#verify-the-recovered-drive).

<a name="rebuild-a-lost-backup-from-the-surviving-main-channel"></a>

### Backup channel lost

Create a new private backup channel and bot, then **Backup settings → Replace
backup channel**. Wait for **Backup confirmed**. Nothing is erased in Telegram.

<a name="interruptions-and-reports"></a>

## Interruptions

**Pause** keeps progress; **Resume** and **Retry** reuse copies already
confirmed. Progress is saved in MongoDB, so a restart or a new server continues
the same work. Telegram wait times survive restarts and apply to startup backup
discovery and manual recovery requests. Before advancing the recovery point,
TGDrive verifies the newly copied files, checks the encrypted archive checksums,
and checks the pins. Older copies are looked at again about once a week; one that
is gone is copied again.
A failed check keeps the last confirmed backup visible. TGDrive tries again by
itself, with longer waits after each failure. Only a problem that needs you, such
as a missing permission, waits for **Retry**.

**Activity and report → Download report** omits tokens and keys, but file names
and channel IDs can still be private.

## Start a new drive

For a surviving 2.0–2.2 database, use the
[in-place upgrade](operations.md#upgrade-from-22-or-earlier). For an old archive,
use [version-compatible recovery](#upgrade-or-restore-an-older-drive).
**In-place reset is unavailable.** The start-new API rejects a valid
reset request with `409 START_NEW_UNAVAILABLE` and preserves the existing drive.

For an intentional fresh start, use this order:

1. Stop **every old TGDrive instance**. Keep a verified off-host recovery
   archive, the original `ENCRYPTION_KEY`, login and channel configuration,
   database and old volumes. Decide explicitly whether you may need the old
   drive: erasing its dedicated database or channel data is irreversible unless
   your retained recovery material is sufficient.
2. Recommended: create a **new dedicated MongoDB database and new private
   storage channel**, with fresh, separate `DATA_DIR` and `CACHE_DIR` volumes.
   Configure a new `ENCRYPTION_KEY` and explicit owner login credentials, then
   follow [Setup](setup.md). On the same Compose host, use a new project name
   such as `-p tgdrive-new` in every command; copying the Compose files alone
   does not select separate volumes.
3. If intentionally reusing resources instead, identify the exact dedicated
   database and channel first. You may empty that dedicated database or use a
   new one; never drop unrelated collections or a shared database. A new
   channel still needs an empty database: an existing catalog bound to channel A
   conflicts with channel B rather than becoming a fresh drive. Use fresh data
   and cache directories, preserving the old volumes.
4. A reused channel can initialize an empty catalog when TGDrive verifies
   the channel is accessible for writes and has no pin. Existing channel
   messages stay available in Telegram. A TGDrive recovery pin opens recovery
   even when the database is empty. To reuse that channel for a fresh catalog,
   preserve and verify your archive first. Remove only the old TGDrive recovery
   pin if you intentionally give up automatic discovery there. Prefer a new
   channel whenever the old one cannot safely be made dedicated and empty.
5. Start only the new deployment, verify its empty catalog and configuration,
   and create and verify its own backup before relying on it. Preserve the old
   recovery materials until you have verified the outcome.

A new drive cannot use the backup channel of an old one, because the old backup
there would be replaced. Use a new private backup channel.
Starting an empty drive does not import or erase the old files.

<a name="older-backups"></a>

## Upgrade or restore an older drive

| Your starting point | Key and first step |
| --- | --- |
| Surviving v2.0–v2.2 MongoDB catalog | Save the confirmed legacy archive and its matching recovery key first. Generate a v2.3 `ENCRYPTION_KEY` at the [in-place upgrade](operations.md#upgrade-from-22-or-earlier). |
| v2.0, v2.1 or v2.2 archive (`.tgdb`) | Use its original recovery key: the exported key, or the former `MONGODB_BACKUP_KEY`. Open it directly in this version, as below. |
| v2.3 archive | Restore with the original v2.3 `ENCRYPTION_KEY` through the [current restore procedure](#restore-after-losing-mongodb). |

For a v2.0, v2.1 or v2.2 archive:

1. Preserve the original archive, matching key, and old deployment. Stop the old
   instance before recovery work against its channels.
2. Start this version with an empty dedicated MongoDB, a new `ENCRYPTION_KEY`, the
   same storage channel and an explicit owner password. The backup pinned in the
   channel has its own key, so TGDrive opens **Storage recovery**.
3. Under **Restore backup**, select the `.tgdb`, open **Backup from TGDrive 2.0,
   2.1 or 2.2?** and enter the original recovery key. Choose **Inspect backup** and
   continue with [the restore](#restore-after-losing-mongodb).
4. Files, folders, Trash, stars and share links are restored and brought to the
   current format. Files that were stored without encryption stay readable. New
   uploads and new backups use the new `ENCRYPTION_KEY`.
5. Confirm a new restore point before retiring old resources. Keep the old archive
   and its key for [rollback](operations.md#upgrade-and-rollback).

`LEGACY_BACKUP_REQUIRES_UPGRADE` means that the file is from one of these versions
and still needs its original key. A pinned `drive.json` from 2.0 or 2.1 is only a
list of files, not a backup; use the `.tgdb` file instead.

### Go back to an earlier 2.3 version

An earlier 2.3 version opens a complete backup made by this one. It refuses
a backup that lists files without a copy, with `RECOVERY_FILE_INVALID` and
"Authenticated recovery metadata is invalid; nothing changed." It never restores
such a drive as if it were complete. Use this version to restore that file.

An earlier 2.3 version can't back up a drive that has a **Download Link** you
renamed, or read a backup of it. The same goes for a **Share Link** to a file that
you named exactly `Download link`. Before you go back, open **Shared Links**, choose
**All** in both tabs, and revoke these links. Your other links keep working.

Let a restore finish before you change the version. If an earlier version opened
the drive after a restore was interrupted, its files are kept, and this version
removes the unfinished restore at its next start.
