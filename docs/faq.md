# TGDrive FAQ

[Docs home](README.md) · [Install TGDrive](setup.md) · [User guide](README.md#use-tgdrive)

## Getting started

### Can I try TGDrive before installing it?

Yes. [Open the demo](https://tgdrive.nexgenbots.us/) and browse **Demo Files**.
You need no password or account. Try uploads in **My Files** outside that
collection. Use disposable samples because other visitors can open, change or
delete unprotected files.

### What do I need to run TGDrive?

You need a computer or server running Docker Compose, a Telegram bot and
private channel, and a MongoDB database. Keep TGDrive running to access your
drive or serve share links. Hosting and database providers may charge for
their resources. [Compare hosting options](hosting.md)

### Where are my files stored?

Your private Telegram channel holds the files. MongoDB keeps the names,
folders, share links, and information TGDrive uses to find each file.
[How TGDrive works](new-user-guide.md#what-tgdrive-needs)

## Storage and uploads

### Are there storage or upload limits?

TGDrive sets no fixed quota for the number of files or the total space they
use. The host, MongoDB, and Telegram still affect how much you can store and
transfer. Individual uploads have a configurable size limit and need enough
temporary disk space on the host. [File-size and storage limits](reference.md#file-capacity-staging-and-work-limits)

### Can I upload a file larger than Telegram's limit?

Yes, up to your installation's upload limit. TGDrive splits the file across
Telegram messages and shows it as one file in your drive. You get the original
file when you download it. Telegram Premium is optional.
[Files above 2 GB](guides/upload.md#upload-a-large-file)

### Can I add files I already have in Telegram?

Forward them to your configured TGDrive bot. They'll appear in the drive when
the upload completes. Send photos **as files** to preserve quality.
[Upload through Telegram](guides/import.md#upload-through-your-telegram-bot)

### Does uploading a folder keep it synchronized?

Uploading copies the selected folder once. To save later edits, upload the
updated files. [Upload files or folders](guides/upload.md)

### Can I resume an interrupted upload?

Yes, also after the server restarts. Keep the tab open, and the upload continues by
itself. If you closed it, choose the same file again in **Transfers** within 24 hours.
Start a new upload for files that show **Failed**. [Recover an interrupted upload](guides/upload.md#recover-an-interrupted-upload)

## Previews and sharing

### Will previews or downloads change my original?

Browser uploads preserve your original file. The viewer creates previews
separately and **Download** retrieves the original.
[Supported previews](formats.md#file-previews)

### Does someone need my password to open a shared file?

Give them a share link. It grants read access to the file or folder you
selected, subject to the link's password or expiration settings.
[Share or revoke a link](guides/share.md#share-and-revoke)

## Privacy and recovery

### Are my files encrypted?

New uploads in v2.3 and `.tgdb` database backup files are encrypted using your
drive's `ENCRYPTION_KEY`—it is the single key for everything and cannot be
changed later (including when moving to another server). Older v2.2 files and
optional plaintext bot copies can be unencrypted. The host can read files and
temporary uploads.
[Encryption coverage](reference.md#stored-file-encryption)

### What should I keep in case I lose my drive?

Always keep your original `ENCRYPTION_KEY` and a confirmed `.tgdb` backup
somewhere safe outside the server. `ENCRYPTION_KEY` is the only key for
everything (encrypted files and database backups) and cannot be changed when
reinstalling or moving servers. **Losing it means permanently losing all your
TGDrive data**—neither encrypted files nor `.tgdb` backups can be recovered. A
catalog backup still needs the matching files in Telegram. Keep a separate copy
of irreplaceable files.
[What to save and how to restore](backup-recovery.md)

## Integrations and help

### Can I use TGDrive as a drive on my computer?

Yes. Turn on WebDAV in Settings, then connect rclone, Windows Explorer, macOS Finder
or a Linux file manager. [Use TGDrive from a computer](guides/webdav.md)

### Can I use TGDrive from my own software?

Yes. The HTTP API guide shows how to sign in and list files.
[Make your first API request](api.md#list-files-from-your-own-software)

### Where can I ask a question or report a bug?

Ask in the [Telegram support group](https://t.me/TechZBots_Support) or
[open a GitHub issue](https://github.com/TechShreyash/TGDrive/issues/new/choose).
Keep credentials, private filenames, and share links out of public reports.
