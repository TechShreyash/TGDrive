# See TGDrive in action

[Docs home](README.md) · [User guide](README.md#use-tgdrive) · [Live demo and password](faq.md#can-i-try-tgdrive-before-installing-it)

## v2.3 screenshots

![My Files in v2.3 with folders, image thumbnails, and a PDF in a sample drive](assets/my-files-space-atlas.jpg)

See the controls in the current guides.

- [File actions](guides/files.md#browse-and-organize) · [New menu](guides/upload.md) · [Upload progress](guides/upload.md#can-i-close-the-tab)
- [Direct URL dialog](guides/import.md#import-from-a-url) · [Torrent file picker](guides/import.md#import-a-torrent-or-magnet-link)
- [Share link dialog](guides/share.md#share-and-revoke)

## Earlier tour and gallery


The tour and gallery below were captured on **28 October 2026**. The public-demo
screens use sample files. Monitoring, configuration and recovery screens use a
labeled local demo.
[Provenance and coverage](assets/README.md).

> [!NOTE]
> These captures predate the 2.3 interface redesign. Layout, colors and the
> reader toolbar have changed. Recovery and configuration controls also differ;
> use the written guides for current steps.

## Watch the feature tour

[![Watch TGDrive's current features: torrents, archives, Continue and recovery](assets/video-continue.jpg)](assets/current-features.mp4)

**[Play the 62-second tour](assets/current-features.mp4)** · Silent, with edited cuts.
The tour creates a ZIP, shows torrent/extraction setup, resumes a video and opens
the local recovery form. It does not perform a torrent import, extraction or recovery.

| Time | Feature |
| --- | --- |
| 0:03 | Torrent and magnet import dialog |
| 0:09 | Create ZIP dialog |
| 0:15 | ZIP job running in Transfers |
| 0:21 | Completed ZIP in the drive |
| 0:26 | Archive extraction choices |
| 0:38 | Continue from a saved video position |
| 0:47 | Built-in player settings |
| 0:52 | Obsolete local demo: recovery file and key form |

## Import torrents and work with archives

Import magnet links or `.torrent` URLs while keeping nested folders. Create a
ZIP from drive files/folders, or extract ZIP, 7z, RAR, TAR and compressed files.
Accepted archive jobs continue while TGDrive runs, even with the tab closed.
[Torrent guide](guides/import.md#import-a-torrent-or-magnet-link) · [Archive guide](guides/files.md#create-zips-and-extract-archives)

| Torrent import setup | Create a ZIP |
| --- | --- |
| ![Torrent and magnet import dialog](assets/torrent-import.jpg) | ![Create ZIP dialog for selected drive items](assets/create-zip.jpg) |

<details>
<summary>Extraction choices and the completed ZIP</summary>

The capture session created **Notes.zip** from disposable samples. The extraction
dialog shows destination choices; extraction was not submitted.

![Archive extraction dialog with destination choices](assets/extract-archive.jpg)

![Notes.zip present in the drive after its job completed](assets/archive-result.jpg)

</details>

## Read and preview

Videos offer **Continue** from saved progress: owners can continue across
devices; anonymous viewers keep browser-local positions. Built-in menus provide
available audio/subtitle tracks and playback settings; chapters and seek
previews depend on the file. PDFs have a dedicated reader.
[Player controls](guides/files.md#open-preview-and-download) · [Reader guide](guides/files.md#read-a-pdf)

| Continue watching | Player settings |
| --- | --- |
| ![Continue from a saved position in the video player](assets/video-continue.jpg) | ![Built-in video player settings menu](assets/video-settings.jpg) |

<details>
<summary>Video, image, audio and PDF viewers</summary>

![Video open in TGDrive's player](assets/media-preview.jpg)

| Image | Audio |
| --- | --- |
| ![Sample image in the image viewer](assets/image-preview.jpg) | ![Sample audio in the audio player](assets/audio-preview.jpg) |

![PDF reader with page and fit controls](assets/pdf-reader.jpg)

Preview support depends on the file and browser. The original remains downloadable.

</details>

## Connections and backups

Save a confirmed backup and retain the original `ENCRYPTION_KEY`. The file restores saved
database data using surviving Telegram files; an optional independent channel
copy supports rebuilding a lost main channel.
[Backup and recovery](backup-recovery.md) · [Connections](operations.md#connection-changes)

**Obsolete local demo:** this form predates recovery with `ENCRYPTION_KEY` and
does not show current restore steps. No recovery ran during capture. Follow the
[current recovery guide](backup-recovery.md).

<details>
<summary>Historical recovery form</summary>

![Obsolete recovery file and key form in a local demo](assets/recovery-file.jpg)

</details>

## Browse and organize

Use **My Files** for folders, List/Grid views and item actions.
[Browse, search and organize](guides/files.md#browse-and-organize)

![My Files grid with a disposable sample collection](assets/drive-overview.jpg)

<details>
<summary>List view, file actions and mobile</summary>

![List view](assets/drive-list.jpg)

![File actions menu](assets/file-actions.jpg)

The phone view is an emulated viewport, not a physical-device check.

<img src="assets/mobile-drive.jpg" alt="TGDrive file browser in an emulated phone viewport" width="360">

</details>

## Upload and follow transfers

Choose **New → Upload files / Upload folder**, or import a URL. Keep device-upload
tabs open until **You can close this tab** and originals until **Completed**.
[Upload and resume](guides/upload.md) · [History](guides/transfers.md#transfer-history)

<details>
<summary>New menu and URL import dialog</summary>

![New menu with upload and import entry points](assets/new-menu.jpg)

![Upload from URL dialog](assets/url-import.jpg)

The screenshots show entry points; the tour's running job creates a ZIP.
[URL import guide](guides/import.md#import-from-a-url)

</details>

## Share selected content

Create a read-only link with an optional label and expiry, or embed a file/folder
viewer in a website. Anyone holding a valid link can read its selected content.
[Create, edit and revoke links](guides/share.md#share-and-revoke) · [Embed guide](guides/share.md#embed-a-file-or-folder-in-a-website)

## Restore from Trash

**Deleted from** identifies the previous folder. Restore an item, or confirm its
permanent removal from the catalog. Telegram originals remain.
[Trash and permanent deletion](guides/files.md#trash-and-permanent-deletion)

## Preload and monitor

Choose **Preload file**, then open **Preloads**. Cached data is
disposable and is not a backup. These **local demo screens** show illustrative
metrics, not deployment performance.
[Preload guide](guides/transfers.md#preload-a-file-for-smoother-playback-and-downloads) · [Performance guide](performance.md)

<details>
<summary>Preloads, traffic and server resources — local demo</summary>

![Preloads and cache coverage in the local demo](assets/preloads.jpg)

![Illustrative Performance Overview in the local demo](assets/performance-overview.jpg)

![Illustrative resource readings in the local demo](assets/performance-resources.jpg)

</details>

## Configure your drive

Choose playback preloading, file split size, bot uploads and timezone in
**Configuration**. Resource budgets are automatic and appear under
**Performance → Tuning → Automatic tuning**. [Settings and defaults](configuration.md)

<details>
<summary>Cache, transfers and thumbnail rebuild — local demo</summary>

![Cache configuration in the local demo](assets/cache-settings.jpg)

![Transfer limits in the local demo](assets/transfer-settings.jpg)

![Thumbnail rebuild confirmation in the local demo](assets/thumbnail-rebuild.jpg)

These settings captures show obsolete manual budgets; use the current
Configuration guide and Performance tuning cards. The rebuild was not started.
[Rebuild instructions and bandwidth limits](thumbnails.md#rebuild-existing-thumbnails)

</details>

## Workflows beyond these recordings

Use the written guides for [sharing](guides/share.md#share-and-revoke),
[Telegram bot uploads](guides/import.md#upload-through-your-telegram-bot), Premium sign-in,
[multiple devices](guides/share.md#use-several-devices) and [recovery](backup-recovery.md).
[Setup](setup.md) and [Operations](operations.md) cover installation and moving hosts.
The media illustrates the interface; it does not certify provider throughput,
physical-device compatibility or a recovery rehearsal.
