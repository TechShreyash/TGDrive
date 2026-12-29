# Missing thumbnails

[Docs home](README.md) · [Browse files](guides/files.md#browse-and-organize)

A thumbnail is the small picture of a file in **My Files**. **A file shows only an icon?** It has no
picture yet, or [none is possible](#what-gets-an-image). The file itself is fine. For files uploaded before
v2.3, [make the pictures once](#rebuild-existing-thumbnails). New uploads get theirs by themselves.

**On this page:** [Rebuild existing thumbnails](#rebuild-existing-thumbnails) ·
[What gets an image](#what-gets-an-image) · [Video posters](#video-posters) ·
[Bandwidth and storage](#bandwidth-and-storage)

## Rebuild existing thumbnails

1. Open **Settings → Cache → Thumbnails, posters, and storyboards**.
2. Choose **Regenerate**.
3. Choose what to make:
   - **Missing or failed only** *(default)* fills the gaps.
   - **Everything (force)** also replaces good images. The old ones stay in Telegram.
4. Read the note about traffic, then choose **Start Regeneration**. You can close the browser.

It takes one file at a time and lets transfers and playback go first, so a large drive needs
many hours. **Pause** and **Resume** keep the progress. After a server restart the run is
paused: choose **Resume**. If an image fails, the old one stays.

Some files are left out: music without a cover, PDFs above 256 MiB, and files that would need
too much reading. A video above 64 MiB gets a picture this way, but no Storyboard. Storyboards
are made during the upload.

## What gets an image

| File | Image |
| --- | --- |
| JPEG, PNG, WebP, GIF, BMP, TIFF, HEIC, HEIF, SVG, often AVIF | A small picture |
| MP4, M4V, MOV, MKV, WebM, AVI, WMV, ASF, MPEG | A small picture, a Poster and, from 15 seconds, a Storyboard |
| PDF | The first page |
| MP3, FLAC, M4A, Ogg, Opus, WAV, AAC | The cover, if the file has one |

<a name="existing-files-and-fallback"></a>

Files that your bot saves [without encryption](configuration.md#telegram-bot-access) show
Telegram's own small picture until you rebuild.

## Video posters

- The **Thumbnail** is the small picture in **My Files**.
- The **Poster** is the large picture that the player shows before you press **Play**. It is at
  most 1920 × 1080 and 1 MiB.
- The **Storyboard** has up to 100 small pictures for the timeline. Without it, the timeline
  shows only the time.

A failed image never stops an upload. TGDrive tries it again later.

## Bandwidth and storage

Each image is a small encrypted message in your Telegram channel, also in the
[backup channel](backup-recovery.md#add-a-backup-channel). It moves, goes to Trash and comes
back together with its file. Deleting a file for good
[leaves its messages in Telegram](guides/files.md#why-permanent-deletion-keeps-the-telegram-files).

The server keeps images in a cache of 1 % of the disk, between 512 MiB and 8 GiB. Opening a
folder never loads the original files. When you revoke a share link, its images stop loading
too. [How it works inside](architecture.md#thumbnail-rendering-internals)

<a name="container-dependencies"></a>
