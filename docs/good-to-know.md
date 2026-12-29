# Good to know: things that surprise people

[Docs home](README.md) · [Set up TGDrive](setup.md) · [FAQ](faq.md)

Read this before you store files that you care about. The most painful surprises come first. If you have
only one minute, read [You can lose files](#you-can-lose-files).

**On this page:** [You can lose files](#you-can-lose-files) ·
[Uploads](#uploads) · [Privacy and sharing](#privacy-and-sharing) ·
[Running the server](#running-the-server)

## You can lose files

### Without your encryption key, your files are gone

`ENCRYPTION_KEY`, a line in the settings file `.env`, locks your files in Telegram and your backups. Nobody can
recover it, and you can never change it, even [if somebody saw
it](operations.md#if-somebody-saw-your-encryption-key). Save a copy in a password manager today. [Create and save the key](setup.md#save-your-encryption-key)

### Your backup does not contain your files

The backup holds names, folders and where each file is in Telegram. The files stay in your
channel. If Telegram closes it, the backup alone brings nothing back. For a real second copy,
add a [backup channel](backup-recovery.md#add-a-backup-channel).

### Deleting messages in the Telegram channel deletes your files

Each message there is one of your files, or a part of one. If you delete it, clear the
history or turn on auto-delete, the name stays in your drive but the file no longer opens.
Delete files only in TGDrive. [Rules for the channel](setup.md#2-prepare-telegram)

### `docker compose down -v` can delete your database

`-v` also deletes the places where Docker keeps your data: unfinished uploads and, if you followed the
[installation](setup.md), the database MongoDB with all names and folders. Stop TGDrive with
`docker compose stop`.

If it happened, or the computer broke: TGDrive keeps an automatic backup of the names and folders in your
Telegram channel, so [your drive comes back](backup-recovery.md#restore-after-losing-mongodb). It can miss
the last 15 minutes, on very large drives more. You need your `ENCRYPTION_KEY` for it, so keep that somewhere
else.

### You cannot run a test copy of your drive

Two TGDrives with the same database address (`MONGODB_URI`) are the same drive. The second one can't open while
the first one runs. When the first one is off, the second opens your real files, and what
you delete there is really deleted. For a test, use another database, channel and bot.
[When two copies fight](operations.md#two-servers-on-one-database)

### You cannot go back to v2.2 by starting it again

The first start of v2.3 changes the database, and v2.2 can't open it any more. The only
way back is a backup made with v2.2. Save it and its recovery key before you update.
[Update from v2.2](operations.md#upgrade-from-22-or-earlier)

## Uploads

### 100 % does not mean that you can leave

A file goes to your server first, and the server then sends it to Telegram. Close the tab
only when **Transfers** says **You can close this tab**. Too early? Choose the same file
again within 24 hours, and the upload continues. Keep your original until **Completed**. [Interrupted uploads](guides/upload.md#recover-an-interrupted-upload)

### A large file needs space on your server first

The whole file waits on the server's disk until Telegram has it. A 40 GB video can't pass
through a 30 GB disk. By default, uploads may also use only half of the disk.
[Raise this limit](configuration.md#transfer-limits)

### Telegram shrinks photos before TGDrive gets them

A photo that you send to your bot the usual way arrives smaller and less sharp. Attach it
as a **File** instead.
[Send files to your bot](guides/import.md#upload-through-your-telegram-bot)

## Privacy and sharing

### A link can open more than you think

A link to a folder also opens every file that you add later. TGDrive asks before you move
files into a shared folder, but not before you upload there. And a **Download Link** never
asks for a password, even when the file's Share Link does. Look through **Shared Links**
now and then. [Share and revoke](guides/share.md#share-and-revoke)

### "Delete Permanently" leaves a copy in Telegram

The file leaves your drive, but its messages stay in your channel. Files uploaded with v2.3
are encrypted there. Older ones are not, so let nobody into the channel.
[Why the messages stay](guides/files.md#why-permanent-deletion-keeps-the-telegram-files)

### A new password does not lock everybody out

It signs out every browser. But share links keep working, and so do app passwords,
which [programs on your devices](guides/webdav.md) use. An app password opens your whole drive. If somebody got in, revoke those too, in **Shared
Links** and **Settings → WebDAV**.
[Change the password](operations.md#forgotten-login-password)

## Running the server

### Editing `.env` often changes nothing

`docker compose restart` does not read `.env` again. Repeat [your start
command](operations.md#run-and-monitor), or choose **Redeploy** in Coolify. And once you save a setting in the app, such as the token of your
bot, `.env` no longer changes it. [Which value counts](configuration.md#settings-in-env)

### A bot without "Edit Messages" can upload but not back up

TGDrive refuses a bot without **Post Messages** and **Delete Messages**. Without **Edit
Messages** uploads work, so all looks fine, but no new backup can be pinned in the channel.
Give each bot all three. [Set up the bot](setup.md#2-prepare-telegram)

### Sign-in needs HTTPS, and HTTPS can cut uploads

Plain `http://` works only on the computer that runs TGDrive. From a phone or another
computer you need an `https://` address. The program that provides it (the proxy) can break
uploads: nginx refuses more than 1 MB at once until you
[change it](setup-server.md#6-give-your-drive-an-https-address), and Coolify stops a copy from a program
such as rclone after 60 seconds until you
[change it](setup-server.md#large-webdav-copies-on-coolify).

### A bigger server rarely makes TGDrive faster

Each click waits for answers from MongoDB. If the database is far away, every page is slow
on any server. More bots in the same channel help only with files of 256 MiB or more, or
with many files at once. **Performance → Speed check** names your slowest part.
[Find out why it is slow](performance-tuning.md)
