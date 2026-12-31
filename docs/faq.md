# TGDrive FAQ

[Docs home](README.md) · [Install TGDrive](setup.md) · [Things that surprise people](good-to-know.md)

**On this page:** [Getting started](#getting-started) ·
[Storage and uploads](#storage-and-uploads) · [Previews and sharing](#previews-and-sharing) ·
[Privacy and recovery](#privacy-and-recovery) · [Integrations and help](#integrations-and-help)

## Getting started

### Can I try TGDrive before installing it?

Yes. [Open the demo](https://tgdrive.nexgenbots.us/). It needs no password or account. Look at
**Demo Files**, or upload something to **My Files**. Do not upload anything private: every
visitor can open, change and delete it.

### What do I need to run TGDrive?

A computer or a small server, and a Telegram account. The [installation](setup.md) shows how to get
the rest: Docker, a Telegram bot and a private channel. All of this is free. A server and a domain name
can cost money. [Your computer or a server?](hosting.md)

### Do I need to know Docker or MongoDB?

No. You copy the commands from the [installation](setup.md). Docker runs TGDrive, and MongoDB is the
database that it starts next to it.

### Can I open my drive from my phone?

Yes, in the browser, if TGDrive runs [on a server](setup-coolify.md) with a domain name. TGDrive on your own
computer opens only on that computer.

### Where are my files stored?

In your private Telegram channel. The database, MongoDB, keeps only names, folders and links.
[How it works](new-user-guide.md#what-tgdrive-needs)

## Storage and uploads

### Are there storage or upload limits?

There is no limit for the number of files or the total size. One file can be as large as the
[temporary upload storage](configuration.md#transfer-limits) of your server, because it waits
there until Telegram has it. Empty files can't be stored.

### Can I upload a file larger than Telegram's limit?

Yes. TGDrive splits it into pieces of up to 2000 MiB and shows it as one file. You download
the original again. Telegram Premium is not needed. [Large files](guides/upload.md#upload-a-large-file)

### Can I add files I already have in Telegram?

Yes. Forward them to your bot. [How to do it](guides/import.md#upload-through-your-telegram-bot)

### Does uploading a folder keep it synchronized?

No. An upload copies the folder once. To keep a folder in sync, use
[rclone](guides/webdav.md#copy-and-sync-with-rclone), a free copy program.

### Can I resume an interrupted upload?

Yes. In an open tab it goes on by itself. If you closed the tab, choose the same file again in
**Transfers** within 24 hours. [All cases](guides/upload.md#recover-an-interrupted-upload)

## Previews and sharing

### Will previews or downloads change my original?

No. **Download** always gives you the original file.
[What opens in the browser](formats.md#file-previews)

### Does someone need my password to open a shared file?

No. Send a share link. It opens only that file or folder, and can have its own password and end
date. [Share](guides/share.md#share-and-revoke)

## Privacy and recovery

### Are my files encrypted?

In Telegram, yes: v2.3 encrypts new uploads with your `ENCRYPTION_KEY`. Files from v2.2 stay
unencrypted. Your server can read everything, because it opens the files for you.
[What is encrypted](reference.md#stored-file-encryption)

### What should I keep in case I lose my drive?

Your `ENCRYPTION_KEY`, a downloaded backup and a copy of the settings file `.env`, all outside the server. The
backup does not contain your files, so also keep the channel.
[What to save, and how to restore](backup-recovery.md)

### I forgot my password. What now?

Set a new one in `.env` on your server. [How to do it](operations.md#forgotten-login-password)

### Is it bad to delete old messages in the channel?

Yes. Those messages are your files. [What you can do](operations.md#if-someone-changed-the-telegram-channel)

## Integrations and help

### Can I use TGDrive as a drive on my computer?

Yes, on Windows, macOS and Linux, for example as a drive letter in File Explorer.
[Choose your device](guides/webdav.md)

### Can I use TGDrive from my own software?

Yes. [Make your first API request](api.md#list-files-from-your-own-software)

### Where can I ask a question or report a bug?

In the [Telegram group](https://t.me/TechZBots_Support) or on
[GitHub](https://github.com/TechShreyash/TGDrive/issues/new/choose). Do not post passwords,
private file names or share links.
