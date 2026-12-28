<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="website/public/static/brand/tgdrive-logo-dark.svg">
  <img src="website/public/static/brand/tgdrive-logo.svg" alt="TGDrive" width="240">
</picture>

<a name="a-file-drive-for-your-private-telegram-channel"></a>
<a name="a-file-drive-powered-by-telegram"></a>

# TGDrive: a file drive powered by Telegram

An open-source, self-hosted Google Drive alternative that stores files in your private Telegram channel.

[**Try the demo**](#try-the-demo) · [**Install TGDrive**](docs/setup.md) · [**Read the docs**](docs/README.md)

[![Latest release](https://img.shields.io/github/v/release/TechShreyash/TGDrive)](https://github.com/TechShreyash/TGDrive/releases/latest)
[![CI](https://github.com/TechShreyash/TGDrive/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/TechShreyash/TGDrive/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/TechShreyash/TGDrive)](LICENSE)

</div>

**On this page:** [Features](#features) · [Get started](#get-started) ·
[Documentation](#documentation) · [Help shape TGDrive](#help-shape-tgdrive)

<a name="see-it-in-action"></a>

[![My Files in TGDrive showing folders, photo previews, and a starred file](docs/assets/my-files-space-atlas.jpg)](docs/showcase.md)

[See more screenshots](docs/showcase.md)

<a name="why-tgdrive"></a>

## Features

- 📁 **Unlimited storage.** TGDrive does not limit how many files you store or how much space they need. [Limits for one file](docs/faq.md#are-there-storage-or-upload-limits)
- 📤 **Upload from your device or Telegram.** Add whole folders in the browser, or forward files to your Telegram bot.
- 🧲 **Import links and torrents.** Paste a file URL or choose which files to import from a torrent or magnet link.
- 🔍 **Find what you saved.** Search by name, star favorites, revisit recent files, and restore items from Trash.
- ▶️ **Watch and read in your browser.** Stream video and audio, zoom into photos, search in PDFs, and go on where you stopped on another device.
- 📦 **Work with archives.** Create a ZIP, unpack an archive into your drive, or look inside one without unpacking it.
- 🔗 **Share or embed.** Send a link with a password or an end date, or embed a file or folder in your website.
- 💻 **Use it from your computer.** Copy, sync or mount your drive with rclone, Windows, macOS or Linux over [WebDAV](docs/guides/webdav.md).
- 🛟 **Back up and recover.** Back up names and folders, and keep a second copy of your files in another Telegram channel.

<a name="make-it-yours"></a>

## Get started

<a name="try-the-demo"></a>
<a name="try-the-public-demo"></a>

- [**Try it in your browser**](https://tgdrive.nexgenbots.us/). No password needed. Every visitor shares it, so upload nothing private.
- [**Run it on your computer**](docs/setup.md). You need Docker Compose on Windows, macOS or Linux.
- [**Run it on a server**](docs/setup.md#hosting-beyond-your-machine). Deploy with Coolify or Docker Compose.

[See what's new in v2.3](docs/whats-new.md) ·
[Setup guide of v2.2.0](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/setup.md)

> [!IMPORTANT]
> **Save your `ENCRYPTION_KEY` outside the server.** Without it, your files and backups are lost
> for good, and it can never be changed. This and other traps, in four minutes:
> [**Good to know: things that surprise people**](docs/good-to-know.md)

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
