<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="website/public/static/brand/tgdrive-logo-dark.svg">
  <img src="website/public/static/brand/tgdrive-logo.svg" alt="TGDrive" width="300">
</picture>

<a name="a-file-drive-for-your-private-telegram-channel"></a>
<a name="a-file-drive-powered-by-telegram"></a>

# TGDrive: a file drive powered by Telegram

An open-source alternative to Google Drive that you run yourself.<br>Your files are kept in your own private Telegram channel.

<a href="https://tgdrive.nexgenbots.us/"><img src="docs/assets/readme/button-demo.webp" alt="Try the live demo" height="44"></a>
<a href="docs/setup.md"><img src="docs/assets/readme/button-install.webp" alt="Install TGDrive" height="44"></a>
<a href="docs/README.md"><img src="docs/assets/readme/button-docs.webp" alt="Read the docs" height="44"></a>

<a name="see-it-in-action"></a>

<a href="docs/showcase.md"><img src="docs/assets/readme/hero.webp" alt="TGDrive on a computer and on a phone: folders, and previews of a video, photos, a PDF, a song and a map" width="100%"></a>

**On this page:** [Features](#features) · [How it works](#how-it-works) · [Get started](#get-started) ·
[Before you start](#before-you-start) · [Documentation](#documentation) · [Help shape TGDrive](#help-shape-tgdrive)

</div>

<a name="why-tgdrive"></a>

## Features

<p align="center"><a href="docs/speed.md"><img src="docs/assets/readme/speed.webp" alt="Fast, also with many people at once. What TGDrive itself can do on a good server: 502 Mbps download of a file that is still in Telegram, 469 Mbps upload from the server to Telegram, 5.2 Gbps download of a preloaded file from the server's cache. 300 people can stream one preloaded HD video if the line allows, 95 % of clicks take 24 ms or less while 100 people browse, 1 million files listed in a test drive. Measured inside one server with 4 CPU cores, 8 GB of memory and 11 bots; the people were simulated." width="100%"></a></p>

- **Will you see these speeds?** Only if your connection can carry them. A download can't be faster than the slowest part of the way: Telegram → server → your internet. With 100 Mbps at home you get at most 100 Mbps, also for a [preloaded file](docs/guides/transfers.md#preload-a-file-for-smoother-playback-and-downloads). The [speed check](docs/performance-tuning.md#run-a-speed-check) shows your own slowest part.
- **How many people can stream at once?** That depends on the upload line of your server, the quality of the video, and whether it is preloaded. In our tests with an HD video of 6 Mbps, 300 people needed a line of about 3 Gbps. On 500 Mbps it was 40 people, and on 100 Mbps it was 5. With a video that was not preloaded, it was 40 on any line that is fast enough.

[How all of this was measured](docs/speed.md)

<p align="center">
  <a href="docs/faq.md#are-there-storage-or-upload-limits"><img src="docs/assets/readme/card-storage.webp" alt="No storage limit: TGDrive sets none. A large file is split for Telegram and comes back as one" width="410"></a>
  <a href="docs/new-user-guide.md"><img src="docs/assets/readme/card-private.webp" alt="Encrypted before it leaves: your server locks every upload with your own key. Telegram sees only random names and can't read the files" width="410"></a>
  <a href="docs/guides/files.md#open-preview-and-download"><img src="docs/assets/readme/card-watch.webp" alt="Watch without downloading: jump to any moment, and go on where you stopped, also on another device" width="410"></a>
  <a href="docs/guides/webdav.md"><img src="docs/assets/readme/card-computer.webp" alt="A folder on your computer: mount your drive, copy to it, or keep a folder in sync with rclone" width="410"></a>
  <a href="docs/speed.md#more-bots"><img src="docs/assets/readme/card-speed.webp" alt="More bots, more speed: one bot sent a large file to Telegram at 134 Mbps, two bots at 247, four bots at 427" width="410"></a>
  <a href="docs/guides/import.md"><img src="docs/assets/readme/card-add.webp" alt="Add files from anywhere: from your device, a web link, a torrent, or by forwarding them to your Telegram bot" width="410"></a>
  <a href="docs/guides/files.md"><img src="docs/assets/readme/card-open.webp" alt="Open files in the browser: photos, music, PDFs with search, and what is inside an archive" width="410"></a>
  <a href="docs/guides/share.md"><img src="docs/assets/readme/card-share.webp" alt="Share with a link: send one file or a whole folder, with a password and an end date" width="410"></a>
</p>

### Everything TGDrive can do

**Get files in**

- [Upload files and whole folders](docs/guides/upload.md). Interrupted uploads [go on where they stopped](docs/guides/upload.md#recover-an-interrupted-upload).
- [Import web links](docs/guides/import.md#import-from-a-url), also many at once. Import [torrents and magnet links](docs/guides/import.md#import-a-torrent-or-magnet-link), and choose which files you want.
- [Forward files to your Telegram bot](docs/guides/import.md#upload-through-your-telegram-bot). You choose the folder and who may use the bot.

**Keep them in order**

- [Folders, search, stars, Recent and sorting](docs/guides/files.md#browse-and-organize), as a list or a grid, in light and dark.
- Rename an item, or move and delete many at once. [Copy](docs/guides/files.md#what-a-copy-keeps) them in moments, without a new upload.
- [Trash](docs/guides/files.md#trash-and-permanent-deletion) brings deleted files back.
- [Create ZIPs](docs/guides/files.md#create-zips-and-extract-archives), also with a password. Extract ZIP, TAR, 7z and RAR into your drive.

**Open them**

- [Videos](docs/guides/files.md#open-preview-and-download) with subtitles, audio tracks, chapters and pictures on the timeline. [Music](docs/formats.md#file-previews) with its cover.
- [Photos with zoom](docs/guides/files.md#look-closely-at-a-picture), [PDFs with search](docs/guides/files.md#read-a-pdf), Markdown, text and code in colour.
- [Archives](docs/guides/files.md#open-one-file-from-an-archive): look inside a ZIP, TAR, 7z or RAR before you extract it.
- [Go on where you stopped](docs/guides/files.md#resume-playback-or-reading) in a video, a song or a PDF, also on another device.
- [Thumbnails](docs/thumbnails.md) for photos, videos, PDFs and music.

**Share them**

- [Share Links](docs/guides/share.md#share-and-revoke) for a file or a folder, with a password and an end date. Take them back at any time.
- [Download Links](docs/guides/share.md#copy-a-download-link) that start at once, for download managers and scripts.
- [Embed](docs/guides/share.md#embed-a-file-or-folder-in-a-website) a player, a picture or a folder in your website.

**Connect programs**

- [rclone and WebDAV](docs/guides/webdav.md): mount, copy, sync and back up from your computer or phone. Each device gets its own password, which can be read-only.
- [HTTP API](docs/api.md) for your own software: files, folders, uploads, links and jobs.

**Keep them safe**

- [Encryption](docs/reference.md#stored-file-encryption) with your own key, for files, previews and backups.
- [Automatic backups](docs/backup-recovery.md#how-backups-work) of names, folders and links to Telegram. With an empty database, TGDrive offers to restore the drive.
- [A backup channel](docs/backup-recovery.md#add-a-backup-channel) keeps a second copy of every file.
- [Checksums](docs/reference.md#stored-file-encryption) compare each part that TGDrive stores.

**Run it**

- [Small or large server](docs/hosting.md#choose-a-server-size): from 512 MB of memory. TGDrive measures the server and chooses its own limits.
- [Several bots](docs/setup.md#additional-bots-and-premium-accounts) share the work. A cache and [preloading](docs/guides/transfers.md#preload-a-file-for-smoother-playback-and-downloads) make popular files instant.
- [Speed check](docs/performance-tuning.md#run-a-speed-check) finds the slowest part of your server and says what to do.
- [Transfers](docs/guides/transfers.md) and [logs](docs/guides/transfers.md#read-logs) in plain words, with retry. [Speed limits](docs/configuration.md#transfer-limits) for your line.
- [Goes on by itself](docs/operations.md#after-a-shutdown-crash-or-network-loss) after a restart, a crash or a lost connection.
- [Public demo mode](docs/configuration.md#public-demo-mode) lets visitors try your drive without a password.

[See more pictures](docs/showcase.md) · [New in v2.3](docs/whats-new.md) · [Supported formats](docs/formats.md)

## How it works

<p align="center"><a href="docs/new-user-guide.md"><img src="docs/assets/readme/flow.webp" alt="You use a browser, a phone or rclone. Your TGDrive server encrypts every file before it leaves, and decrypts it when you open it. Your private Telegram channel keeps the encrypted files. Your MongoDB database keeps names, folders and settings." width="100%"></a></p>

<a name="make-it-yours"></a>

## Get started

1. <a name="try-the-demo"></a><a name="try-the-public-demo"></a>**[Try the demo](https://tgdrive.nexgenbots.us/)**, without an account. Every visitor can open and delete what you upload, so use nothing private.
2. **[Install it on your computer](docs/setup.md).** Six steps, on Windows, macOS or Linux. You need a Telegram account; the guide shows how to get everything else, for free.
3. **[Install it on a server](docs/setup-server.md)** if you want to open your drive from your phone or send links to others. This needs a domain name. [A small server is enough](docs/hosting.md#choose-a-server-size).

Did somebody else set up a drive and give you its address? You install nothing: [use it on your phone or computer](docs/README.md#use-your-drive).

This page and the guides are for v2.3. Take it for a new drive: it works, but it is not officially released yet. The newest release is v2.2.0, with [its own guide](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/setup.md).

## Before you start

> [!IMPORTANT]
> **Save your `ENCRYPTION_KEY` outside the server.** Without it, your files and backups are lost
> for good. Nobody can recover it, and it can never be changed.

- **Your files depend on Telegram.** If you lose the channel or delete its messages, the files are gone, unless you added a [backup channel](docs/backup-recovery.md#add-a-backup-channel).
- **TGDrive must keep running.** While your computer or server is off, your drive and all links are offline.
- **A file must first fit on the disk of that computer or server.** It waits there until Telegram has it. [Limits for one file](docs/faq.md#are-there-storage-or-upload-limits)

[**Good to know: things that surprise people**](docs/good-to-know.md) takes four minutes to read.

<a name="find-your-guide"></a>

## Documentation

**[All guides](docs/README.md)** · [Install](docs/setup.md) · [Upload files](docs/guides/upload.md) · [Back up or restore](docs/backup-recovery.md) · [Something does not work](docs/operations.md#troubleshooting) · [FAQ](docs/faq.md)

<a name="updates-and-support"></a>
<a name="contribute"></a>
<a name="community"></a>

## Help shape TGDrive

- [**Ask a question or share feedback**](https://t.me/TechZBots_Support) in the Telegram group.
- [**Report a bug or request a feature**](https://github.com/TechShreyash/TGDrive/issues/new/choose) on GitHub.
- [**Contribute**](CONTRIBUTING.md) by improving a guide, testing a change, or writing code.

[Releases](https://github.com/TechShreyash/TGDrive/releases) ·
[Project updates](https://t.me/TechZBots) ·
[Report a vulnerability privately](SECURITY.md) · [MIT License](LICENSE)
