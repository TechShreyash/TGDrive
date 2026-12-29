<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="website/public/static/brand/tgdrive-logo-dark.svg">
  <img src="website/public/static/brand/tgdrive-logo.svg" alt="TGDrive" width="240">
</picture>

<a name="a-file-drive-for-your-private-telegram-channel"></a>
<a name="a-file-drive-powered-by-telegram"></a>

# TGDrive: a file drive powered by Telegram

An open-source alternative to Google Drive that you run yourself.<br>Your files are kept in your own private Telegram channel.

[**Try the demo**](https://tgdrive.nexgenbots.us/) · [**Install TGDrive**](docs/setup.md) · [**Read the docs**](docs/README.md)

[![Latest release](https://img.shields.io/github/v/release/TechShreyash/TGDrive)](https://github.com/TechShreyash/TGDrive/releases/latest)
[![CI](https://github.com/TechShreyash/TGDrive/actions/workflows/ci.yml/badge.svg?branch=dev)](https://github.com/TechShreyash/TGDrive/actions/workflows/ci.yml?query=branch%3Adev)
[![License](https://img.shields.io/github/license/TechShreyash/TGDrive)](LICENSE)

</div>

<a name="see-it-in-action"></a>

<p align="center"><a href="docs/showcase.md">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/my-files-dark.jpg">
    <img src="docs/assets/readme/my-files-light.jpg" alt="My Files in TGDrive in Grid view: four folders, and previews of a video, photos, a PDF, a song, an archive and a map" width="100%">
  </picture>
</a></p>

**On this page:** [Get started](#get-started) · [Features](#features) · [How it works](#how-it-works) ·
[Before you start](#before-you-start) · [Documentation](#documentation) · [Help shape TGDrive](#help-shape-tgdrive)

<a name="make-it-yours"></a>

## Get started

- <a name="try-the-demo"></a><a name="try-the-public-demo"></a>[**Try it in your browser**](https://tgdrive.nexgenbots.us/). No account or password needed. Every visitor can open and delete what you upload, so use nothing private.
- [**Run it on your computer**](docs/setup.md). You need Docker, a MongoDB database, a Telegram bot and a private channel. The guide sets up each one.
- [**Run it on a server**](docs/setup.md#hosting-beyond-your-machine) to open your drive from anywhere and share files. [A small server is enough](docs/hosting.md#choose-a-server-size).

This page shows v2.3, which is not released yet. The setup guide installs it from the `dev` branch.
The newest release is v2.2.0: [setup guide of v2.2.0](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/setup.md).

<a name="why-tgdrive"></a>

## Features

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/guides/files.md#open-preview-and-download"><img src="docs/assets/readme/video.jpg" alt="A video in the player, with a small picture of a later moment above the seek bar" width="100%"></a>
      <br><b>Watch without downloading.</b> Go on where you stopped, also on another device.
    </td>
    <td width="50%" valign="top">
      <a href="docs/guides/files.md#read-a-pdf"><img src="docs/assets/readme/pdf.jpg" alt="The PDF reader with a search for the word moon and the matches marked on the page" width="100%"></a>
      <br><b>Read PDFs.</b> Search the text and come back to the same page.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/guides/files.md#open-one-file-from-an-archive"><img src="docs/assets/readme/archive.jpg" alt="A ZIP open in the viewer, with its folders and a download button for each file" width="100%"></a>
      <br><b>Look into archives.</b> Open a ZIP, TAR, 7z or RAR without extracting it.
    </td>
    <td width="50%" valign="top">
      <a href="docs/guides/share.md"><img src="docs/assets/readme/share.jpg" alt="The Share link dialog with a label, a password and a choice of end dates" width="100%"></a>
      <br><b>Share a file or folder.</b> Add a password and an end date.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/showcase.md#browse-and-organize"><img src="docs/assets/readme/phone.jpg" alt="Three phone screens: a folder of photos, one photo, and a video that continues where it stopped" width="100%"></a>
      <br><b>Use it on your phone.</b> The same drive in the phone's browser.
    </td>
    <td width="50%" valign="top">
      <a href="docs/performance-tuning.md#run-a-speed-check"><img src="docs/assets/readme/speed-check.jpg" alt="A speed check that names the database as the slowest part and says how to improve it" width="100%"></a>
      <br><b>Find what is slow.</b> The speed check names it. The numbers here are examples.
    </td>
  </tr>
</table>

- **Add files** [from your device](docs/guides/upload.md), [a link or a torrent](docs/guides/import.md), or forward them to [your Telegram bot](docs/guides/import.md#upload-through-your-telegram-bot). TGDrive sets no limit on how much you store.
- **Keep them in order.** [Search, star and move them](docs/guides/files.md#browse-and-organize), copy them without a new upload, and restore them from Trash.
- **Pack and unpack.** [Create a ZIP](docs/guides/files.md#create-zips-and-extract-archives) or extract an archive into your drive.
- **Use them from your computer.** [Copy, sync or mount your drive](docs/guides/webdav.md) with rclone. Windows, macOS and Linux file managers can connect over WebDAV too, but so far only rclone is tested.
- **Put them on your website.** [Embed a file or folder](docs/guides/share.md#embed-a-file-or-folder-in-a-website).
- **Get more speed with more bots.** One bot sent a large file to Telegram at 134 Mbps, four bots at 427. [How fast is TGDrive](docs/speed.md)
- **Be ready for a loss.** TGDrive [backs up names and folders](docs/backup-recovery.md) by itself. A second channel can keep a copy of the files too.

**New in v2.3:** WebDAV, Copy, archives that open without extracting, passwords for links, a speed check and redesigned pages. [See all changes](docs/whats-new.md) · [See more pictures](docs/showcase.md)

## How it works

Your server encrypts each file you upload and sends it to your private Telegram channel. The list of
names and folders is in your own MongoDB database. When you open a file, the server gets it back from
Telegram and shows it to you. [TGDrive basics](docs/new-user-guide.md)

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
