# What's new in v2.3

[Docs home](README.md) · [Before you update](#before-you-update) · [Screenshots](showcase.md)

> [!NOTE]
> **v2.3 is not published yet.** The newest release is
> [v2.2.0](https://github.com/TechShreyash/TGDrive/releases/tag/v2.2.0). You can
> [test v2.3 from the `dev` branch](setup.md).

**On this page:** [Use your drive from your computer](#use-your-drive-from-your-computer) ·
[View more without downloading](#view-more-without-downloading) ·
[Share with more control](#share-with-more-control) ·
[Upload and import faster](#upload-and-import-faster) ·
[Run on a small or a large server](#run-on-a-small-or-a-large-server) ·
[Protect and recover your files](#protect-and-recover-your-files) ·
[See what is going on](#see-what-is-going-on) · [No longer included](#no-longer-included) ·
[Before you update](#before-you-update)

## Use your drive from your computer

- **WebDAV.** Copy, sync or mount your drive with rclone, or connect it in Windows
  Explorer, macOS Finder or a Linux file manager. So far it was tested with rclone, not on
  real Windows or macOS computers. [Connect a computer](guides/webdav.md)
- **App passwords.** Each computer gets its own password. It can be read-only, and you can
  revoke it at any time.

## View more without downloading

- **Pictures:** zoom, move around, and go to the next or previous file.
  [Look closely at a picture](guides/files.md#look-closely-at-a-picture)
- **PDFs:** search the text, use the outline, and zoom with your fingers.
  [Read a PDF](guides/files.md#read-a-pdf)
- **Archives:** open a ZIP, TAR, 7z or RAR like a folder. Some compressed files inside
  still need to be extracted first.
  [Open one file](guides/files.md#open-one-file-from-an-archive)
- **Text and code** have colours. [Supported formats](formats.md)
- **Video and audio:** start on one device and go on at the same place on another. If your
  device can't play a file, the player says why. [Resume](guides/files.md#resume-playback-or-reading)

## Share with more control

- **Passwords.** Protect a Share Link with a password. [Share](guides/share.md#share-and-revoke)
- **Search.** Visitors can search inside a shared folder, but nowhere else in your drive.
- **Download Links** have their own tab. You choose how long they last and can extend them.
  [Copy a Download Link](guides/share.md#copy-a-download-link)
- **Fewer surprises.** TGDrive asks before a move gives more people access, and before Trash
  ends active links. It asks search engines not to list your drive.

## Upload and import faster

- **Several bots work together.** With more than one bot, a file of 256 MiB or more goes to
  Telegram through up to four bots at once. [Large files](guides/upload.md#upload-a-large-file)
- **One bot is faster too.** A 1 GiB file went from the server to Telegram at 124 Mbps
  instead of 63 Mbps with v2.2 (one run each, one bot, 2 CPUs, 2 GB of memory).
  [All measurements](benchmarks/README.md#comparisons-by-hand)
- **Interrupted uploads continue by themselves** while the tab stays open, also after a lost
  connection, a new sign-in or a server restart.
  [Interrupted uploads](guides/upload.md#recover-an-interrupted-upload)
- **Copy files and folders** in moments, without uploading them again.
  [What a copy keeps](guides/files.md#what-a-copy-keeps)
- **Import many links at once,** and choose which files of a torrent you want.
  [Import](guides/import.md)
- **A quieter Telegram bot.** It shows one progress message and one summary, and you can
  cancel or retry in the chat. [Telegram bot](guides/import.md#upload-through-your-telegram-bot)

## Run on a small or a large server

- **No tuning needed.** TGDrive measures the processor and memory and chooses its own limits.
  512 MB is enough for TGDrive alone, with the database somewhere else.
  [Choose a server size](hosting.md#choose-a-server-size)
- **Large drives.** TGDrive no longer keeps the whole drive in memory. In the test above, a
  folder page took 6.7 ms instead of 2.7 ms (p95), but this no longer grows with the drive.
- **MongoDB on your own server.** An extra Compose file sets it up.
  [How to](setup.md#mongodb-on-the-same-server)

## Protect and recover your files

- **Encryption.** New uploads are encrypted before they reach Telegram. Keep your
  `ENCRYPTION_KEY`: without it, nobody can open them.
  [What is encrypted](reference.md#stored-file-encryption)
- **Backups follow your changes,** about 10 minutes after the last change and at most
  about once an hour. [Backups](backup-recovery.md#how-backups-work)
- **Easier recovery.** With an empty database, TGDrive finds the backup in your channel and
  offers **Restore drive**.
  [Restore](backup-recovery.md#restore-after-losing-mongodb)
- **Outages.** TGDrive keeps running while MongoDB or Telegram can't be reached, and goes on
  by itself afterwards. [Interruptions](operations.md#after-a-shutdown-crash-or-network-loss)

## See what is going on

- **Logs** show what happened, why something failed and what to do next.
  [Read logs](guides/transfers.md#read-logs)
- **Speed check** measures each part of your server, names the slowest one, and says what the
  speeds mean: how long 1 GB takes, and which video quality plays.
  [Run a speed check](performance-tuning.md#run-a-speed-check)
- **Public demo.** Visitors enter without a password and can run a speed check.
  [Public demo mode](configuration.md#public-demo-mode)
- **Recent** lists the files you opened or added last.
- **A new look** for Performance, Logs, Shared Links, Settings and Backups.

## No longer included

The readers for EPUB ebooks and CBZ or CBR comics are gone. You can still download these files.

## Before you update

**Nothing is lost.** Files, folders, Trash, stars, share links, connections and settings
stay. TGDrive saves a copy of the old database before it changes anything.

**Do this first:**

1. Save a confirmed v2.2 backup and its recovery key outside the server.
2. Create an `ENCRYPTION_KEY` and save it outside the server too. v2.3 does not start
   without it, and it can never be changed.
3. Use the Compose files of v2.3, with your old database, channel, volumes and project name.

Follow the [update steps](operations.md#upgrade-from-22-or-earlier) for v2.0, v2.1 and v2.2.

| | What to know |
| --- | --- |
| **Changes by itself** | The database is brought to the new format at the first start. New uploads are encrypted. Old files stay as they are and still open. Limits you never changed follow your server. |
| **Needs you** | Set up an independent backup channel again. Check that your bot has **Post Messages** and **Delete Messages** in the storage channel, or it stays off. Make a new backup. |
| **If you run a public demo** | With `DEMO_MODE=true`, visitors now enter without a password. Set `DEMO_OPEN=false` before you update to keep asking for it. Drives without demo mode do not change. |
| **Stays off until you turn it on** | WebDAV, and new previews for old files. |
| **Going back to v2.2** | v2.2 can't open the updated database. You restore your v2.2 backup into an empty one, without the changes you made after that backup. [How to go back](operations.md#upgrade-and-rollback) |

[All upgrade notes](release.md#upgrade-notes) · [Known limits](roadmap.md#known-correctness-and-recovery-gaps)
