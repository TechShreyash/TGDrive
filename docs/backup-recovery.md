# Backup & recovery

[Docs home](README.md) · [Good to know](good-to-know.md#you-can-lose-files) · [Operations](operations.md) · [v2.2 guide](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/backup-recovery.md)

**A TGDrive backup saves names, folders and where each file is in Telegram. It does not
contain the files.** They stay in your Telegram channel. For a second copy of the files
themselves, [add a backup channel](#add-a-backup-channel).

**On this page**

- [What you need after a loss](#what-you-need-after-a-loss)
- [How backups work](#how-backups-work)
- [What to save outside your server](#what-to-save-outside-your-server)
- [Restore after losing MongoDB](#restore-after-losing-mongodb)
- [Verify the recovered drive](#verify-the-recovered-drive)
- [Add a backup channel](#add-a-backup-channel)
  - [Main channel lost](#main-channel-lost)
  - [Backup channel lost](#backup-channel-lost)
- [Interruptions](#interruptions)
- [Start a new drive](#start-a-new-drive)
- [Upgrade or restore an older drive](#upgrade-or-restore-an-older-drive)

<a name="choose-a-recovery-route"></a>
<a name="choose-the-right-mongodb-recovery-route"></a>

## What you need after a loss

| What you lost | What brings it back |
| --- | --- |
| The server, but not the database (for example Atlas) | Your `.env`. [Open the same drive on a new server](operations.md#move-to-another-host). No backup needed |
| The database, also together with the server | The original `ENCRYPTION_KEY` and the channel. TGDrive finds the backup there, or you use a downloaded `.tgdb` file. [Restore](#restore-after-losing-mongodb) |
| The Telegram channel | A [backup channel](#add-a-backup-channel) that you added before the loss, and the original `ENCRYPTION_KEY`. [Rebuild the main channel](#main-channel-lost) |
| The backup channel | Nothing is lost. [Replace it](#backup-channel-lost) |
| Both channels | Only your own copies of the files |
| `ENCRYPTION_KEY` | Nothing. Look for a saved copy: the `.env` of the server, a password manager, the variables in Coolify. If the drive still opens, download your files now. Without the key, only [unencrypted files](reference.md#stored-file-encryption) in Telegram are readable, such as those from v2.2 |

<a name="automatic-database-backups"></a>
<a name="make-and-check-a-mongodb-backup"></a>
<a name="what-the-recovery-file-contains"></a>

## How backups work

TGDrive makes backups by itself: about 10 minutes after your last change, at most about once
an hour, and at least once a day. It pins the newest one in your channel. To make one now:

1. Open **Backups** and choose **Back Up Now**.
2. Wait until **Last Confirmed Telegram Backup** shows the new date. In Telegram, the backup
   is now the pinned message of the channel. If pinning fails, give the bot the right
   **Edit Messages**.
3. Under **Backups and recovery**, choose **Download backup** and
   [save the file outside your server](#what-to-save-outside-your-server).

| What you see | What it means |
| --- | --- |
| **Saved to MongoDB** | Your changes are in the database, but not yet in a backup |
| **Last Confirmed Telegram Backup** | The newest backup that TGDrive has checked |
| **Saved in the main channel. The backup channel waits until** a time | Nothing to do. The backup channel gets the changes later |
| **Backup confirmed** in **Backups and recovery** | The backup channel has a complete copy. Later changes follow |
| **Download backup** is available | You get the last file that this server has. It can be older than your last change |

After you delete a file for good, older backups still contain its name and place.

Once a week, TGDrive opens the pinned backup as a test and looks for files whose messages
are gone from Telegram. **Backups** tells you if something is wrong.

<details>
<summary>What is not in a backup, and other details</summary>

- **Not included:** the files, unfinished uploads, browser sign-ins and
  [WebDAV](guides/webdav.md) app passwords.
- **Large drives** are backed up less often, so that backups use at most about 5 % of one
  processor core. After a start, TGDrive waits five minutes.
  [Change the daily backup](reference.md#persistence-and-initialization)
- **Main and backup channel** do not wait for each other. If the backup channel is paused or
  has a problem, the main channel still gets its backup. **Backups** warns you if the backup
  channel stays behind for two days.
- **"A second installation may be using this channel":** TGDrive found a pinned backup that is
  newer or belongs to another drive, and does not replace it. Stop the other installation. If
  this one is right, unpin that message in Telegram and choose **Back Up Now**. If you have a
  backup channel, choose **Retry** instead.

</details>

<details>
<summary>Space and limits for a restore</summary>

A backup file can be up to 2000 MiB. A restore unpacks it on the server and needs free disk
space for several times its size, and the new database needs space for all records. Keep
`DATA_DIR` and `CACHE_DIR` on a real disk, not in memory (tmpfs). There is no limit for the
number of files, but very large drives were not tested on very small servers.

While a restore runs, passwords and names are on the server's disk without encryption.
[How a restore works inside](architecture.md#database-safety-copies-and-security)

</details>

<a name="save-off-host-recovery-material"></a>
<a name="save-your-recovery-file-and-key"></a>
<a name="keep-the-mongodb-recovery-kit-outside-the-server"></a>

## What to save outside your server

| Save | Why |
| --- | --- |
| `ENCRYPTION_KEY` | Without it, [backups and files can't be opened](setup.md#save-your-encryption-key). Keep it in a password manager, apart from the backup |
| The downloaded `.tgdb` file | If the pinned backup is gone. Note its date |
| A copy of `.env` | It has everything a new server needs: database address, API ID and hash, channel ID, bot token |
| Your Telegram account | It must stay the owner of the channel. For the backup channel, use a second account |
| Files that you can't replace | Telegram is one company. Keep one more copy somewhere else |

<a name="restore-a-lost-database-from-telegram"></a>

## Restore after losing MongoDB

You need the original `ENCRYPTION_KEY` and the channel with your files.

1. Stop the old TGDrive if it still runs.
2. Prepare the server with your saved `.env`: the original `ENCRYPTION_KEY`, the same
   channel and an `ADMIN_PASSWORD`. No `.env`?
   [Create it again](operations.md#move-to-another-host).
3. Give it an **empty** database. With [MongoDB on the same server](setup.md#mongodb-on-the-same-server),
   the new one is empty by itself. In Atlas, set a new name in `MONGODB_DATABASE`.
4. Start TGDrive [as on a new server](setup.md#docker-compose-on-a-server) and sign in. **Storage
   recovery** opens:

   | You see | Do this |
   | --- | --- |
   | **Backup found** ([picture](assets/storage-recovery.jpg)) | Check the date and the number of files, then choose **Restore drive**. Is your downloaded file newer? [Use that one](#use-a-downloaded-backup) |
   | **Telegram backup not confirmed** | Read the reason: usually the bot's rights or a wrong key. Repair it and restart, or [use your downloaded file](#use-a-downloaded-backup) |

5. Restart when TGDrive asks: `docker compose restart app`, or **Restart** in Coolify.
6. [Check the restored drive](#verify-the-recovered-drive).

A file whose messages are gone from Telegram keeps its name, but can't be opened. TGDrive
lists these files, and **Download report** saves the list. All others are restored. In a
large drive this check goes on in the background.

If the server stops during a restore, start it again: either nothing has changed, or the
restore finishes by itself.

**TGDrive shows an empty drive instead of the recovery page?** It found no pinned backup. Do
not upload anything. [Use your downloaded file](#use-a-downloaded-backup). Without one, look in the
channel for the newest file that ends in `.tgdb`, download it and use that.

### Use a downloaded backup

1. Open **Restore backup**, on the recovery page or under **Backups**. Select your `.tgdb`
   file and choose **Inspect backup**. If the old bot no longer works, enter a new token
   under **Channel access changed?**.
2. Under **Recovery copy found**, check that this is the channel with your files. Turn on
   **Restore the database only on this surviving channel**: your files stay where they are.
3. Type the channel ID and choose **Verify and prepare database restore**.
4. Wait for **Recovered drive verified**. Type the channel ID again and choose **Activate
   recovered drive**.
5. Restart, then [check the restored drive](#verify-the-recovered-drive).

<details>
<summary>Error codes</summary>

| Code | What to do |
| --- | --- |
| `BACKUP_KEY_MISMATCH` | This is not the key of this backup, or the file is damaged |
| `RECOVERY_FILE_NEWER` | A newer TGDrive made the file. Update first |
| `RECOVERY_FILE_INVALID` | The file is damaged, or your TGDrive is too old for it. Update, then try another backup |
| `LEGACY_BACKUP_REQUIRES_UPGRADE` | The file is from v2.0 to v2.2. [Enter its own key](#upgrade-or-restore-an-older-drive) |
| `ACTIVATION_RESOURCE_LIMIT` | An older version began a restore that is too large to go on. Delete nothing. Restore the `.tgdb` file again, with an empty database and with `docker compose -p tgdrive-new` in every command, so that nothing old is touched. Without the file, ask for help |

</details>

## Verify the recovered drive

1. Open some folders and download a file that you know. Take a large one too.
2. Look at **Connections**. Premium accounts can need a new sign-in.
3. In **Connections → Main Bot**, turn on **Receive files in Telegram**. It is always off
   after a restore. If the old server still runs, turn it off there first.
4. [Make a new backup](#how-backups-work). If you use WebDAV, create new app passwords.
   Delete nothing old before this works.

<a name="set-up-an-independent-backup-channel"></a>
<a name="enable-and-confirm-the-first-copy"></a>

## Add a backup channel

TGDrive can copy every file to a second private channel. If Telegram closes your main
channel, you rebuild the drive from the copy. Set it up while all is well: later is too late.

1. With a **second Telegram account**, create a private channel and a new bot. If the first
   account is lost, you still reach this one.
2. Add the new bot to **both channels** as an administrator that can post, edit and delete
   messages. In the main channel, do this with your first account.
3. In TGDrive, choose **Backups → Set up backup channel**. Enter the channel ID and the bot
   token, confirm, and choose **Verify and start backup**.
4. Keep TGDrive running until you see **Backup confirmed**. You can close the browser.

The files are copied inside Telegram, so this uses almost no traffic of your server.
Encrypted files stay encrypted. New files follow with each backup. If a file is already gone
from Telegram, **Backups** shows its name, and all others are copied.

A channel with an older backup of the same drive can be used again. TGDrive keeps the files
that are already there.

<a name="recover-a-lost-main-channel-from-a-surviving-channel"></a>

### Main channel lost

1. If the database is also lost, start TGDrive with your old `.env` and an empty database. Leave
   the old `STORAGE_CHANNEL` in it for now.
2. On **Storage recovery**, or in **Backups → Restore backup**, open **Main channel lost:
   restore from the backup channel**. Enter **Surviving backup channel ID** and **Surviving
   backup bot token**, then choose **Find backup**.
3. Create an empty private channel. Add two bots as administrators: the backup bot, and one for
   the new main channel, which can be your old bot or a new one from BotFather. Both need
   [the usual rights](setup.md#2-prepare-telegram). Enter the new channel ID and the token of that
   second bot, confirm, and choose **Copy to new main channel**.
4. Wait for **Recovered drive verified**, type the channel ID and choose **Activate recovered
   drive**. Restart when asked.
5. Set `STORAGE_CHANNEL` in `.env` to the new channel, then
   [check the drive](#verify-the-recovered-drive).

The backup channel stays your backup channel.

<a name="rebuild-a-lost-backup-from-the-surviving-main-channel"></a>

### Backup channel lost

Create a new private channel and bot, then choose **Backup settings → Replace backup
channel**. Wait for **Backup confirmed**. Nothing is deleted in Telegram.

<a name="interruptions-and-reports"></a>

## Interruptions

You can stop a backup at any time. **Pause**, a restart or a lost connection keep what is
already copied, and the last confirmed backup stays valid. TGDrive tries again by itself.
Choose **Retry** only when it names a problem that you must solve, such as a missing right.

**Activity and report → Download report** contains no passwords, but file names and channel
IDs. Read it before you share it.

## Start a new drive

There is no button that empties a drive. A new drive needs a new home:

1. Download the files that you want to take with you. Then stop the old TGDrive. Keep its database, channel, volumes, `.env` and a downloaded backup
   until you are sure that you don't need them.
2. Create a new channel, a new bot, a new database and a new `ENCRYPTION_KEY`, and follow
   [the setup](setup.md). On the same server, use another project name in every command, such
   as `docker compose -p tgdrive-new …`, so that the new drive gets its own volumes.
3. Upload a file and [make a backup](#how-backups-work).

The old files do not appear in the new drive. Do not give it the backup channel of the old
drive.

<details>
<summary>Use the old channel or database again</summary>

This gives up the old drive. Download a backup first.

- **Database:** use an empty one. Another channel ID with the old database does not make a
  new drive. Never empty a database that other programs use too.
- **Channel:** TGDrive starts an empty drive only if the channel has no pinned backup. Unpin
  it to give up the old drive. The old messages stay in Telegram.

</details>

<a name="older-backups"></a>

## Upgrade or restore an older drive

| You have | Do this |
| --- | --- |
| The running database of v2.0, v2.1 or v2.2 | [Update it](operations.md#upgrade-from-22-or-earlier) |
| Only a `.tgdb` file from v2.0, v2.1 or v2.2 | Follow the steps below. You need the recovery key that belongs to it |
| A backup from v2.3 | [Restore it](#restore-after-losing-mongodb) with its `ENCRYPTION_KEY` |

1. Stop the old TGDrive.
2. Start v2.3 with an empty database, a **new** `ENCRYPTION_KEY`, the same channel and an
   `ADMIN_PASSWORD`. **Storage recovery** opens.
3. Under **Restore backup**, select the file. Open **Backup from TGDrive 2.0, 2.1 or 2.2?**,
   enter the old recovery key (the exported key or `MONGODB_BACKUP_KEY`) and choose **Inspect
   backup**. Go on with [step 2 here](#use-a-downloaded-backup).
4. Make a new backup. Keep the old file and its key, in case you want to go back.

Files, folders, Trash, stars and share links come back. Old files stay unencrypted. A pinned
`drive.json` from 2.0 or 2.1 is only a list of files, not a backup.

### Go back to an earlier 2.3 version

- Let a restore finish before you change the version.
- Links with a changed name stop its backups. Before you go back, open **Shared Links**, choose
  **All** in both tabs, and revoke each **Download Link** that you renamed. Also revoke a **Share
  Link** if its file is named exactly `Download link`.
- If files were missing in Telegram when a backup was made, only the newer version can open that
  backup. The older one says `RECOVERY_FILE_INVALID`, although the file is not damaged.
