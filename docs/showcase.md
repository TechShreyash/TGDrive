# See TGDrive in action

[Docs home](README.md) · [Use your drive](README.md#use-your-drive) · [Install TGDrive](setup.md)

Look around before you install anything. You can also [play the 67-second
tour](assets/current-features.mp4) or [try the demo yourself](faq.md#can-i-try-tgdrive-before-installing-it).

**On this page**

- [Browse and organize](#browse-and-organize)
- [Upload and import](#upload-and-import)
- [Follow transfers](#follow-transfers)
- [Watch, listen and read](#watch-listen-and-read)
- [Work with archives](#work-with-archives)
- [Share selected content](#share-selected-content)
- [Preload and monitor](#preload-and-monitor)
- [Back up and recover](#back-up-and-recover)
- [Configure your drive](#configure-your-drive)
- [Watch the feature tour](#watch-the-feature-tour)

## Browse and organize

Open folders in **List** or **Grid**, filter by type, and use the menu of an item. **Copy**
puts the same file into another folder without uploading it again.
[Browse, search and organize](guides/files.md#browse-and-organize) · [What a copy keeps](guides/files.md#what-a-copy-keeps)

![My Files in Grid view with folders, a PDF preview and a photo](assets/drive-overview.jpg)

| List view | Item menu |
| --- | --- |
| ![My Files in List view](assets/drive-list.jpg) | ![The menu of an archive with Download, Extract archive, Move, Copy and Share Link](assets/file-actions.jpg) |

<details>
<summary>Copy to another folder</summary>

Choose the folder, or make a new one, then **Copy Here**.

![The Copy dialog with a list of folders, New Folder and Copy Here](assets/copy-dialog.jpg)

</details>

<details>
<summary>Light appearance and phone</summary>

![My Files in the light appearance](assets/drive-light.jpg)

The phone view is an emulated window, not a check on a real phone.

<img src="assets/mobile-drive.jpg" alt="My Files in an emulated phone window" width="360">

</details>

## Upload and import

Choose **New** to upload from your device, from a URL or from a torrent. Keep the tab open
until **You can close this tab** appears, and keep the originals until **Completed**.
[Upload and resume](guides/upload.md) · [Import](guides/import.md)

| New menu | Upload from URL | Import torrent |
| --- | --- | --- |
| ![New menu with upload and import actions](assets/new-menu.jpg) | ![Upload from URL dialog for several links](assets/url-import.jpg) | ![Import torrent dialog for several links](assets/torrent-import.jpg) |

## Follow transfers

**Transfers** shows running, queued and finished work, with **Retry** for what failed.
[Transfers](guides/transfers.md)

![Transfers with two running, two queued and several finished items](assets/transfers.jpg)

<details>
<summary>Logs</summary>

**Logs** keeps the history for the owner, newest first. A problem says why it happened and
what to do. Choose a row for its details, or **Problems** to hide the rest.
[Find out what went wrong](guides/transfers.md#read-logs)

![Logs of today with uploads, a backup, a sign-in and an import that failed because its link returned HTTP 404](assets/logs.jpg)

</details>

## Watch, listen and read

Videos continue where you stopped, and offer audio tracks, subtitles and speed. Seek
pictures and chapters depend on the file. PDFs have their own reader.
[Player controls](guides/files.md#open-preview-and-download) · [Reader guide](guides/files.md#read-a-pdf)

| Video | Player settings |
| --- | --- |
| ![A video open in the player](assets/media-preview.jpg) | ![Player settings with speed, subtitles and aspect](assets/video-settings.jpg) |

| Pictures on the seek bar | Chapters |
| --- | --- |
| ![A small picture and the chapter name above the seek bar of a video](assets/player-seek-preview.jpg) | ![Five chapter cards with pictures above the player controls](assets/player-chapters.jpg) |

<details>
<summary>When a video can't play normally</summary>

The player says what is wrong and offers the original file.
[What to do](guides/files.md#video-wont-start-or-keeps-buffering)

| The device is too slow | The sound can't be played |
| --- | --- |
| ![The message This device can't play this video smoothly, with Download Original](assets/video-not-smooth.jpg) | ![The message that the audio can't be played here, with another audio track to choose](assets/video-no-sound.jpg) |

</details>

<details>
<summary>Image, audio, PDF and Markdown viewers</summary>

| Image | Audio |
| --- | --- |
| ![A photo in the image viewer](assets/image-preview.jpg) | ![A song with its cover picture in the audio viewer](assets/audio-preview.jpg) |

| PDF | Markdown |
| --- | --- |
| ![PDF reader with page and zoom controls](assets/pdf-reader.jpg) | ![A Markdown file with a table and a task list](assets/markdown-preview.jpg) |

What a viewer can open depends on the file and the browser. You can always download the
original.

</details>

## Work with archives

Open a ZIP, TAR, 7z or RAR like a folder, without extracting it. You can also create a ZIP,
or extract an archive into your drive. That work goes on when you close the tab.
[Open one file](guides/files.md#open-one-file-from-an-archive) · [Create and extract](guides/files.md#create-zips-and-extract-archives)

![A ZIP open in the viewer, with its folders and a download button for each file](assets/archive-viewer.jpg)

| Create a ZIP | Extract an archive |
| --- | --- |
| ![Create ZIP dialog](assets/create-zip.jpg) | ![Extract archive dialog](assets/extract-archive.jpg) |

<details>
<summary>After an extraction</summary>

**Transfers** says how many items were skipped. If an extraction stops early, the saved
files stay, and **Retry** adds the missing ones.

![Transfers with a finished extraction that skipped three items, and a failed one that saved 12 of 40 files](assets/extraction-results.jpg)

</details>

## Share selected content

Create read-only **Share Links** with a label, a password or an expiry, or a **Download
Link** for one file. Anyone with an active link can read what it opens.
[Create, edit and revoke links](guides/share.md#share-and-revoke) · [Embed guide](guides/share.md#embed-a-file-or-folder-in-a-website)

**Shared Links** lists every link with its expiry and how often it was opened. Copy, edit or
revoke it there.

![Shared Links with five active Share Links, their expiry dates and opens](assets/shared-links.jpg)

<details>
<summary>An active Download Link</summary>

**Copy Download Link** shows how long the link still works. **Extend** keeps its address.

![The Copy Download Link dialog with 7 days left and the buttons New Link, Extend and Copy Link](assets/download-link.jpg)

</details>

## Preload and monitor

Choose **Preload file** to keep a file ready on the server, then open **Preloads**. The bar
shows which parts are there. Cached data can be removed at any time and is not a backup.
[Preload guide](guides/transfers.md#preload-a-file-for-smoother-playback-and-downloads)

![Preloads with files that are fully cached and files that are cached in part](assets/preloads.jpg)

**Performance** has four tabs. **Overview** says what is going on now, and shows the traffic
of the last five minutes or up to 31 days. [Read the page](performance-tuning.md#read-the-performance-page)

![The Performance overview with the speeds now, processor, memory and a chart of the network](assets/performance-overview.jpg)

**Speed check** measures Telegram, the server, the database and your own connection. It says
how long a 1 GB file takes and which video quality plays without waiting, then names the
part to improve. [Run a speed check](performance-tuning.md#run-a-speed-check)

![A speed check that names the MongoDB answer as the slowest part, with the times for a 1 GB file and what to improve](assets/speed-check.jpg)

Further down, it compares one Telegram account with all of them, so you see what more bots
bring.

![The parts of the speed check: one account sends 43.8 Mbps to Telegram, all 11 accounts send 312 Mbps](assets/speed-check-parts.jpg)

| Server | Telegram |
| --- | --- |
| ![The Server tab with processor, memory, disk, the space TGDrive uses and the limits it chose](assets/performance-server.jpg) | ![The Telegram tab with 11 bots and what each one is doing](assets/performance-telegram.jpg) |

## Back up and recover

Backups are encrypted. A second channel also keeps copies of your files. If the database
is lost, TGDrive finds the backup in your storage channel, and **Restore drive** brings
your files back. [Backup and recovery](backup-recovery.md)

| Backup confirmed | Backup found after losing the database |
| --- | --- |
| ![Backups with a confirmed backup and two channels](assets/backups.jpg) | ![Storage recovery with Backup found and the Restore drive button](assets/storage-recovery.jpg) |

## Configure your drive

Sizes and limits are **Automatic** and follow the server. Each one shows the most it may use.
Change them in **Settings** only when you need to. [Settings and defaults](configuration.md)

| Cache | Transfer limits |
| --- | --- |
| ![Cache settings with Automatic sizes](assets/cache-settings.jpg) | ![Transfer limits with Automatic sizes](assets/transfer-settings.jpg) |

## Watch the feature tour

[![A frame of the tour: a photo has just been uploaded to the Photos folder](assets/feature-tour.jpg)](assets/current-features.mp4)

**[Play the 67-second tour](assets/current-features.mp4)** · Silent, with captions.

It shows version 2.3 on 28 December 2026, in a local test drive with made-up files. It still
has an earlier design of Performance, Logs, Shared Links, Settings and Backups.

| Time | Feature |
| --- | --- |
| 0:00 | Your files in one place |
| 0:06 | Upload from your device |
| 0:13 | Look at photos |
| 0:19 | Read a PDF and search in it |
| 0:25 | Watch videos without a download |
| 0:39 | Open an archive like a folder |
| 0:46 | Share with a time limit |
| 0:54 | See how your server is doing |
| 1:03 | Keep a second copy |

---

These pictures show version 2.3 on 28 December 2026. They come from the public demo with sample files, or
from a local test drive with made-up files and data, which carries a **Local demo** note where the page has
a menu. Its numbers are examples. For measured numbers, see [How fast is TGDrive](speed.md).
[Where each picture comes from](assets/README.md)
