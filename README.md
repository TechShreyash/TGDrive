<picture>
  <source media="(prefers-color-scheme: dark)" srcset="website/public/static/brand/tgdrive-logo-dark.svg">
  <img src="website/public/static/brand/tgdrive-logo.svg" alt="TGDrive" width="320">
</picture>

# A file drive for your private Telegram channel

TGDrive is a free, open-source alternative to Google Drive that you run
yourself. Browse, search, preview, and share files from your browser.
Telegram stores the files and MongoDB keeps the catalog.

[**Try the demo**](#try-the-demo) · [**Install TGDrive**](docs/setup.md) · [**Read the docs**](docs/README.md)

[![Latest release](https://img.shields.io/github/v/release/TechShreyash/TGDrive?label=release)](https://github.com/TechShreyash/TGDrive/releases/latest)
[![CI](https://github.com/TechShreyash/TGDrive/actions/workflows/ci.yml/badge.svg?branch=dev)](https://github.com/TechShreyash/TGDrive/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

<a name="see-it-in-action"></a>

[![My Files grid showing image, video, and PDF previews in TGDrive](docs/assets/my-files-dev.jpg)](docs/showcase.md)

*My Files on v2.3 dev with synthetic sample content. [Browse the gallery](docs/showcase.md).*

<a name="features"></a>

## Why TGDrive?

- **Store files without a fixed TGDrive storage quota.** All app features are free.
  TGDrive splits large files across Telegram messages and reassembles the
  original for download. [File and storage limits](docs/reference.md#file-capacity-staging-and-work-limits)
- **Send files to your drive through Telegram.** Message a file to your bot and
  find it in TGDrive. [Bot uploads](docs/usage.md#upload-through-your-telegram-bot)
- **Find and use what you saved.** Upload folders, star favorites, revisit
  recent files, and recover items from Trash. [Browse and organize](docs/usage.md#browse-and-organize)
- **Do more from the drive.** Import a URL or torrent, resume a video, preview
  a PDF or ZIP, and share selected files by link. [Everyday tasks](docs/usage.md)

<a name="try-the-public-demo"></a>

## Try the demo

**[Open the live demo](https://tgdrive.nexgenbots.us/)** · Password: `password12345`

The demo is shared. Use disposable files and keep private data off it.
[Demo guide](docs/usage.md#try-the-public-demo)

<a name="make-it-yours"></a>

## Get started

Bring Docker Compose, a Telegram account with a bot and a private channel, and a
MongoDB database. Run TGDrive on your computer or on a server.

- [Build v2.3 from dev and verify your first upload](docs/setup.md)
- [Deploy on a server or with Coolify](docs/setup.md#hosting-beyond-your-machine)
- [Set up published v2.2.0](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/setup.md)

<a name="find-your-guide"></a>

## Documentation

[Use the drive](docs/usage.md) · [Back up or restore](docs/backup-recovery.md) ·
[Troubleshoot](docs/operations.md#troubleshooting) · [HTTP API](docs/api.md)

<a name="updates-and-support"></a>
<a name="contribute"></a>

## Community

What would make TGDrive better for you? Tell us what felt confusing, what went
wrong, or what you'd like to do next.

[Ask a question or share feedback](https://t.me/TechZBots_Support) ·
[Report a bug or request a feature](https://github.com/TechShreyash/TGDrive/issues/new/choose) ·
[Contribute code or docs](CONTRIBUTING.md)

[Project updates](https://t.me/TechZBots) · [Report a vulnerability privately](SECURITY.md)
