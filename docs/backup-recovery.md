# Back up your drive, or get it back

[Docs home](README.md) · [Good to know](good-to-know.md#you-can-lose-files) · [Run and repair](operations.md)

**You lost something? Do not upload anything and do not start a new drive.** Go to
[What you need after a loss](#what-you-need-after-a-loss).

**A TGDrive backup saves names, folders and where each file is in Telegram. It does not
contain the files.** They stay in your Telegram channel. For a second copy of the files
themselves, [add a backup channel](#add-a-backup-channel).

**On this page**

- [Make a backup now](#make-a-backup-now)
- [What to save outside your server](#what-to-save-outside-your-server)
- [What you need after a loss](#what-you-need-after-a-loss)
- [Restore after losing MongoDB](#restore-after-losing-mongodb)
- [Verify the recovered drive](#verify-the-recovered-drive)
- [Add a backup channel](#add-a-backup-channel)
  - [Main channel lost](#main-channel-lost)
  - [Backup channel lost](#backup-channel-lost)
- [How backups work](#how-backups-work)
- [Interruptions](#interruptions)
- [Start a new drive](#start-a-new-drive)
- [Upgrade or restore an older drive](#upgrade-or-restore-an-older-drive)

This page is for v2.3. For v2.2.0, use
[its own page](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/backup-recovery.md).

<a name="make-and-check-a-mongodb-backup"></a>

## Make a backup now

TGDrive makes backups by itself, and pins the newest one in your channel. Make one yourself before an
update, and download one now and then:

1. Open **Backups** in the sidebar, under **Tools and settings**, and choose **Back Up Now**.
2. Wait until **Last Confirmed Telegram Backup** shows the new date. If pinning fails, give the bot the
   right **Edit Messages** in Telegram.
3. Under **Backups and recovery**, choose **Download backup** and save the file outside your
   computer or server.

![The Backups page with Back Up Now, the date of the last confirmed backup, and a backup channel](assets/backups.jpg)

<a name="save-off-host-recovery-material"></a>
<a name="save-your-recovery-file-and-key"></a>
<a name="keep-the-mongodb-recovery-kit-outside-the-server"></a>

## What to save outside your server

- **`ENCRYPTION_KEY`.** Without it, [backups and files can't be
  opened](setup.md#save-your-encryption-key). Keep it in a password manager, apart from the backup.
- **The downloaded backup,** a file that ends in `.tgdb`. You need it if the pinned backup is gone.
  Note its date.
- **A copy of `.env`.** It has everything a new server needs: the database address, API ID and hash,
  channel ID and bot token.
- **Your Telegram account.** It must stay the owner of the channel. For the backup channel, use a
  second account.
- **Files that you can't replace.** Telegram is one company. Keep one more copy somewhere else.

<a name="choose-a-recovery-route"></a>
<a name="choose-the-right-mongodb-recovery-route"></a>

## What you need after a loss

Find your case. MongoDB is the database that knows the names and folders of your files.

- **The server is gone, but the database is in Atlas or elsewhere.** You need your `.env`, and no
  backup. [Open the same drive on a new server](operations.md#move-to-another-host).
- **The database is gone, or the server together with its database.** You need the original
  `ENCRYPTION_KEY` and the channel. TGDrive finds the backup there, or you use a downloaded `.tgdb`
  file. [Restore after losing MongoDB](#restore-after-losing-mongodb)
- **The Telegram channel is gone.** You need a [backup channel](#add-a-backup-channel) that you added
  before the loss, and the original `ENCRYPTION_KEY`. [Rebuild the main
  channel](#main-channel-lost). Without a backup channel, only your own copies of the files are left.
- **The backup channel is gone.** Nothing is lost. [Replace it](#backup-channel-lost).
- **The `ENCRYPTION_KEY` is gone.** Nothing brings it back. Look for a saved copy: the `.env` of the
  server, a password manager, the variables in Coolify. If the drive still opens, download your files
  now. Without the key, only [unencrypted files](reference.md#stored-file-encryption) in Telegram are
  readable, such as those from v2.2.

<a name="restore-a-lost-database-from-telegram"></a>

## Restore after losing MongoDB

You need the original `ENCRYPTION_KEY` and the channel with your files.

### Start with an empty database

**On the same computer or server, where TGDrive is still installed.** You install nothing again. Type the
commands in the folder `TGDrive-dev`.

1. Type `docker compose stop`.
2. Open `.env` with `nano .env`, or `notepad .env` on Windows. **Change only the line that fits, and keep all others, above all
   `ENCRYPTION_KEY` and `STORAGE_CHANNEL`:**

   - **TGDrive runs its own MongoDB** (`COMPOSE_FILE` contains `compose.mongodb.yaml`): add the line
     `COMPOSE_PROJECT_NAME=tgdrive-new`. Docker then makes a new, empty database and leaves the broken one
     alone. Keep this line from now on.
   - **Atlas, and the cluster still works:** add the line `MONGODB_DATABASE=tgdrive2`. This is a new name for an
     empty database.
   - **Atlas, and the cluster is gone:** [make a new one](setup-server.md#mongodb-atlas) and put its address into
     `MONGODB_URI`.

3. Type `docker compose up -d`. Then [restore the drive](#restore-the-drive).

**In Coolify.** Choose **Stop** for the old application, and do not delete it.

- **TGDrive runs its own MongoDB** (`/compose.coolify.yaml`): [add TGDrive a second
  time](setup-coolify.md#5-add-tgdrive-to-coolify), with your old variables, above all the same `ENCRYPTION_KEY` and
  `STORAGE_CHANNEL`. It gets a new, empty database. Move the domain to it, deploy, and [restore the
  drive](#restore-the-drive).
- **Atlas:** change the variable that fits in the list above, and choose **Redeploy**.

**On a new computer or server.** Stop the old TGDrive if it still runs. Install TGDrive [on a
server](setup-coolify.md) or [on your computer](setup.md). You need no new bot and no new channel. **In `.env`, use
your old values, above all the same `ENCRYPTION_KEY` and the same `STORAGE_CHANNEL`,** not new ones. No `.env`?
[Collect the values again](operations.md#if-the-old-server-and-env-are-gone).

- A MongoDB that the guide installs is new and empty by itself.
- In Atlas, allow the IP address of the new server under **Network Access**, and use a new cluster or a new
  `MONGODB_DATABASE`, as above.
- Change the DNS record of your domain name to the IP address of the new server.

### Restore the drive

1. Open your drive in the browser and sign in. The page **Storage recovery** opens:

   ![Storage recovery with Backup found, its date and the Restore drive button](assets/storage-recovery.jpg)

   - **Backup found:** check the date and the number of files, then choose **Restore drive**. You
     need no other button. Is your downloaded file newer? [Use that one](#use-a-downloaded-backup).
   - **Telegram backup not confirmed:** read the reason. Usually it is the bot's rights or a wrong key.
     Repair it and restart, or [use your downloaded file](#use-a-downloaded-backup).

2. Restart when TGDrive asks: `docker compose restart app`, or **Restart** in Coolify.
3. [Check the restored drive](#verify-the-recovered-drive).

**The drive is as it was on the date of the backup.** Files that you deleted later are back. Files
that you uploaded later are missing, and TGDrive can't tell you their names. Their messages are still in
the channel, but only the lost database could open them. Upload these files again.

A file whose messages are gone from Telegram keeps its name, but can't be opened. TGDrive
lists these files, and **Download report** saves the list. All others are restored. In a
large drive this check goes on in the background.

If the server stops during a restore, start it again: either nothing has changed, or the
restore finishes by itself.

**"Telegram requested a pause":** after several sign-ins in a short time, such as repeated restores, Telegram
makes a bot wait, sometimes 20 minutes or more. The page shows when TGDrive tries again. Wait: a restart
does not make it faster.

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
| `BACKUP_KEY_MISMATCH` | This is not the key of this backup, or the file is damaged. TGDrive can't tell which. Check the key, then try another copy of the file |
| `RECOVERY_FILE_NEWER` | A newer TGDrive made the file. Update first |
| `RECOVERY_FILE_INVALID` | The file is damaged, or your TGDrive is too old for it. Update, then try another backup |
| `LEGACY_BACKUP_REQUIRES_UPGRADE` | The file is from v2.0 to v2.2. [Enter its own key](#upgrade-or-restore-an-older-drive) |
| `ACTIVATION_RESOURCE_LIMIT` | An older version began a restore that is too large to go on. Delete nothing. Restore the `.tgdb` file again, with an empty database and with the line `COMPOSE_PROJECT_NAME=tgdrive-new` in `.env`, so that nothing old is touched. Without the file, ask for help |

</details>

## Verify the recovered drive

1. Open some folders and download a file that you know. Take a large one too.
2. Look at **Connections**. Premium accounts can need a new sign-in.
3. In **Connections → Main Bot**, turn on **Receive files in Telegram**. It is always off
   after a restore. If the old server still runs, turn it off there first.
4. [Make a new backup](#make-a-backup-now). If you use WebDAV, create new app passwords.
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

<a name="automatic-database-backups"></a>
<a name="what-the-recovery-file-contains"></a>

## How backups work

TGDrive makes a backup about 10 minutes after your last change, or about every 15 minutes while you
change things all the time, and at least once a day. In Telegram, the newest one is the pinned message of
the channel. If you lose the database, you also lose the changes since the last backup. Stopping TGDrive
makes no backup: your changes wait in the database, and the next start saves them after five minutes.

What **Backups** tells you:

- **Saved to MongoDB:** your changes are in the database, but not yet in a backup.
- **Last Confirmed Telegram Backup:** the newest backup that TGDrive has checked. It has all changes
  up to this date.
- **Waiting for the next backup:** normal. TGDrive adds the newest changes by itself.
- **Saved in the main channel. The backup channel waits until** a time: nothing to do. The backup
  channel gets the changes later.
- **Backup confirmed,** in **Backups and recovery:** the backup channel has a complete copy. Later
  changes follow.
- **Download backup:** you get the last file that this server has. It can be older than your last
  change.

After you delete a file for good, older backups still contain its name and place.

Once a week, TGDrive opens the pinned backup as a test and looks for files whose messages
are gone from Telegram. **Backups** tells you if something is wrong.

<details>
<summary>What is not in a backup, and other details</summary>

- **Not included:** the files, unfinished uploads, browser sign-ins, Premium accounts,
  [WebDAV](guides/webdav.md) app passwords and the traffic totals, which start again at zero.
- **Large drives** are backed up less often, because each backup reads the whole list of files: up to
  about 30,000 files every 15 minutes, from about 120,000 files once an hour, and a million files about every
  hour and a half. A slow server takes longer.
  [Change the daily backup](reference.md#persistence-and-initialization)
- **Main and backup channel** do not wait for each other. If the backup channel is paused or
  has a problem, the main channel still gets its backup, about five minutes later than usual.
  **Backups** warns you if the backup channel stays behind for two days.
- **You deleted or unpinned a backup in Telegram:** TGDrive looks once an hour, and then makes and
  pins a new one. **Back Up Now** does this at once.
- **"A second installation may be using this channel":** somebody else's TGDrive, or your old server,
  pinned a backup there. A restore would find that one, so TGDrive stops and asks you. Stop the server that
  you no longer need. On the right one, open **Backups**, compare the date and the number of files, and
  choose **Pin My Own Backup**. Nothing is deleted in Telegram.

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

<a name="interruptions-and-reports"></a>

## Interruptions

You can stop a backup at any time. **Pause**, a restart or a lost connection keep what is
already copied, and the last confirmed backup stays valid. TGDrive tries again by itself.
Choose **Retry** only when it names a problem that you must solve, such as a missing right.

**Activity and report → Download report** contains no passwords, but file names and channel
IDs. Read it before you share it.

## Start a new drive

There is no button that empties a drive. A new drive needs a new home:

1. Download the files that you want to take with you. Then stop the old TGDrive. Keep its database, channel, volumes (the data that Docker keeps),
   `.env` and a downloaded backup until you are sure that you don't need them.
2. Create a new channel, a new bot, a new database and a new `ENCRYPTION_KEY`, and follow
   [the setup](setup.md). On the same server, use a new folder and add
   the line `COMPOSE_PROJECT_NAME=tgdrive-new` to its `.env`, so that Docker keeps the data of the two
   drives apart.
3. Upload a file and [make a backup](#make-a-backup-now).

The old files do not appear in the new drive. Do not give it the backup channel of the old
drive.

<a name="use-the-old-channel-or-database-again"></a>

<details>
<summary>Use the old channel or database again</summary>

This gives up the old drive. Download a backup first.

- **Database:** use an empty one. Another channel ID with the old database does not make a
  new drive. Never empty a database that other programs use too.
  Did you follow the [setup guide](setup.md)? Then `docker compose down -v` in your TGDrive folder deletes
  its database, settings and waiting uploads **for good**. Type it only if this drive holds nothing you need.
- **Channel:** TGDrive starts an empty drive only if the channel has no pinned backup. Unpin
  it to give up the old drive. The old messages stay in Telegram.

</details>

<a name="older-backups"></a>

## Upgrade or restore an older drive

- **You have the running database of v2.0, v2.1 or v2.2:** [update
  it](operations.md#upgrade-from-22-or-earlier).
- **You have a backup from v2.3:** [restore it](#restore-after-losing-mongodb) with its
  `ENCRYPTION_KEY`.
- **You have only a `.tgdb` file from v2.0, v2.1 or v2.2:** follow the steps below. You need the recovery
  key that belongs to it.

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
- For 7 days after you upload a folder with more than about 15,000 subfolders, an older version can't
  make or open a backup.
