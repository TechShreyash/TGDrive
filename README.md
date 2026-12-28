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

</div>

<a name="see-it-in-action"></a>

[![My Files in TGDrive showing folders, photo previews, and a starred file](docs/assets/my-files-space-atlas.jpg)](docs/showcase.md)

[See more screenshots](docs/showcase.md)

<a name="why-tgdrive"></a>

## Features

- 📁 **Unlimited storage.** TGDrive sets no fixed limit on how many files you store or how much space they take up. [Storage FAQ](docs/faq.md#are-there-storage-or-upload-limits)
- 📤 **Upload from your device or Telegram.** Add whole folders from your browser, or forward a file to your Telegram bot and find it in your drive.
- 🧲 **Import links and torrents.** Paste a file URL or choose which files to import from a torrent or magnet link.
- 🔍 **Find what you saved.** Search by name, star favorites, revisit recent files, and restore items from Trash.
- ▶️ **Watch and read in your browser.** Stream video and audio, zoom into photos, search in PDFs, and go on where you stopped on another device when signed in.
- 📦 **Work with archives.** Turn files and folders into a ZIP, unpack an archive directly into your drive, or look inside one without unpacking it.
- 🔗 **Share or embed.** Send a file or folder link with an optional password or expiration date, or embed a viewer on your website.
- 💻 **Use it from your computer.** Copy, sync or mount your drive with rclone, Windows, macOS or Linux over [WebDAV](docs/guides/webdav.md).
- 🛟 **Back up and recover.** Save a backup of your drive's catalog and keep a second copy of your files in another Telegram channel.

<a name="make-it-yours"></a>

## Get started

<a name="try-the-demo"></a>
<a name="try-the-public-demo"></a>

- [**Try it in your browser**](https://tgdrive.nexgenbots.us/). The demo opens without a password; start with **Demo Files**. Every visitor shares it, so use sample files only.
- [**Run it on your computer**](docs/setup.md). Build v2.3 from `dev` with Docker Compose.
- [**Run it on a server**](docs/setup.md#hosting-beyond-your-machine). Deploy with Coolify or Docker Compose.

[Install the published v2.2.0 release](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/setup.md)

> [!IMPORTANT]
> **Save your `ENCRYPTION_KEY` permanently.** In v2.3, `ENCRYPTION_KEY` is the
> single key for everything: it encrypts your stored TGDrive files in Telegram
> and your `.tgdb` database backup files. You must always keep a copy outside
> the server, and it cannot be changed later (including when moving to another
> server). **Losing it means permanently losing all your TGDrive data**—neither
> encrypted files nor `.tgdb` backups can be recovered.
> [How to generate and save it](docs/setup.md#save-your-encryption-key) ·
> [Encryption coverage](docs/reference.md#stored-file-encryption)

<a name="find-your-guide"></a>

## Documentation

**[TGDrive documentation](docs/README.md)** covers installation, everyday tasks, and running a drive.

[Upload files](docs/guides/upload.md) · [Back up or restore](docs/backup-recovery.md) · [HTTP API](docs/api.md) · [FAQ](docs/faq.md)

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
