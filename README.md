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

[![Latest release](https://img.shields.io/github/v/release/TechShreyash/TGDrive?style=flat-square&color=3157ff)](https://github.com/TechShreyash/TGDrive/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/TechShreyash/TGDrive/ci.yml?branch=dev&style=flat-square&label=tests)](https://github.com/TechShreyash/TGDrive/actions/workflows/ci.yml?query=branch%3Adev)
[![License](https://img.shields.io/github/license/TechShreyash/TGDrive?style=flat-square&color=3157ff)](LICENSE)

<a name="see-it-in-action"></a>

<a href="docs/showcase.md"><img src="docs/assets/readme/hero.webp" alt="TGDrive on a computer and on a phone: folders, and previews of a video, photos, a PDF, a song and a map" width="100%"></a>

**On this page:** [Features](#features) · [How it works](#how-it-works) · [Get started](#get-started) ·
[Before you start](#before-you-start) · [Documentation](#documentation) · [Help shape TGDrive](#help-shape-tgdrive)

</div>

<a name="why-tgdrive"></a>

## Features

<p align="center">
  <a href="docs/guides/upload.md"><img src="docs/assets/readme/card-add.webp" alt="Add files from anywhere: from your device, a web link, a torrent, or by forwarding them to your Telegram bot" width="410"></a>
  <a href="docs/guides/files.md#open-preview-and-download"><img src="docs/assets/readme/card-watch.webp" alt="Watch without downloading: jump to any moment, and go on where you stopped, also on another device" width="410"></a>
  <a href="docs/guides/files.md#read-a-pdf"><img src="docs/assets/readme/card-read.webp" alt="Read PDFs in the browser: search the text, go to a chapter, and come back to the page where you stopped" width="410"></a>
  <a href="docs/guides/files.md#open-one-file-from-an-archive"><img src="docs/assets/readme/card-archive.webp" alt="Look into archives: see what is inside a ZIP, TAR, 7z or RAR before you extract it" width="410"></a>
  <a href="docs/guides/share.md"><img src="docs/assets/readme/card-share.webp" alt="Share with a link: send one file or a whole folder, with a password and an end date" width="410"></a>
  <a href="docs/showcase.md#browse-and-organize"><img src="docs/assets/readme/card-phone.webp" alt="Take it with you: the same drive in the browser of your phone, with nothing to install" width="410"></a>
</p>

- **No storage limit from TGDrive.** Large files are [divided and put together](docs/guides/upload.md#upload-a-large-file) for you.
- **Works with your computer.** [Copy, sync or mount your drive](docs/guides/webdav.md) with rclone.
- **Faster with more bots.** One bot sent a large file to Telegram at 134 Mbps, four bots at 427. [How fast is TGDrive?](docs/speed.md)
- **Ready for a loss.** Names and folders are [backed up](docs/backup-recovery.md) by themselves. A second channel can keep a copy of the files.
- **And more:** [Trash](docs/guides/files.md#browse-and-organize), [ZIPs](docs/guides/files.md#create-zips-and-extract-archives), [embedding in your website](docs/guides/share.md#embed-a-file-or-folder-in-a-website) and an [HTTP API](docs/api.md). [More pictures](docs/showcase.md) · [New in v2.3](docs/whats-new.md)

## How it works

<p align="center"><a href="docs/new-user-guide.md"><img src="docs/assets/readme/flow.webp" alt="You use a browser, a phone or rclone. Your TGDrive server encrypts every file before it leaves, and decrypts it when you open it. Your private Telegram channel keeps the encrypted files. Your MongoDB database keeps names, folders and settings." width="100%"></a></p>

<a name="make-it-yours"></a>

## Get started

1. <a name="try-the-demo"></a><a name="try-the-public-demo"></a>**[Try the demo](https://tgdrive.nexgenbots.us/)**, without an account. Every visitor can open and delete what you upload, so use nothing private.
2. **Get four things:** Docker, a MongoDB database, a Telegram bot and a private channel. The guide sets up each one.
3. **[Install it on your computer](docs/setup.md)**, or [on a server](docs/setup.md#hosting-beyond-your-machine) to open your drive from anywhere. [A small server is enough](docs/hosting.md#choose-a-server-size).

This page shows v2.3, which is not released yet: the guide installs it from the `dev` branch. The newest release is v2.2.0, with [its own guide](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/setup.md).

## Before you start

> [!IMPORTANT]
> **Save your `ENCRYPTION_KEY` outside the server.** Without it, your files and backups are lost
> for good. Nobody can recover it, and it can never be changed.

- **Your files depend on Telegram.** If you lose the channel or delete its messages, the files are gone, unless you added a [backup channel](docs/backup-recovery.md#add-a-backup-channel).
- **The server must keep running.** While it is off, your drive and all links are offline.
- **A file must first fit on the server's disk.** It waits there until Telegram has it. [Limits for one file](docs/faq.md#are-there-storage-or-upload-limits)

[**Good to know: things that surprise people**](docs/good-to-know.md) takes four minutes to read.

<a name="find-your-guide"></a>

## Documentation

**[All guides](docs/README.md)** · [Good to know](docs/good-to-know.md) · [Upload files](docs/guides/upload.md) · [Back up or restore](docs/backup-recovery.md) · [HTTP API](docs/api.md) · [FAQ](docs/faq.md)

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
