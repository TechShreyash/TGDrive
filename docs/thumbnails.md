# Thumbnails, Posters, and Storyboards

[Docs home](README.md) · [User guide](README.md#use-tgdrive) · [Browse files](guides/files.md#browse-and-organize)

TGDrive generates **Thumbnails**, **Posters**, and **Storyboards** from the
local staged copy during upload and stores each as its own encrypted Telegram
document, without changing the original file. A file-type icon usually means no
usable **Thumbnail** is stored yet; it does not prove the file is damaged. For
files uploaded before v2.3, run
[manual regeneration](#rebuild-existing-thumbnails).

**Contents**

- [Video posters](#video-posters)
- [Bandwidth and storage](#bandwidth-and-storage)
- [Rebuild existing thumbnails](#rebuild-existing-thumbnails)
- [Existing files and fallback](#existing-files-and-fallback)
- [Container dependencies](#container-dependencies)

<details>
<summary>Supported sources by file type</summary>

| File | Generated assets |
| --- | --- |
| JPEG, PNG, WebP, GIF, BMP, TIFF, HEIC, HEIF, SVG | **Thumbnail** (first frame for animations; rasterized SVG; transparent areas become white) |
| MP4/M4V/MOV, MKV/WebM, AVI, WMV/ASF, MPEG | **Thumbnail**, **Poster**, and (for videos ≥ 15 s) **Storyboard** |
| PDF | **Thumbnail** (first page) |
| MP3, FLAC, M4A, Ogg/Opus, WAV, AAC | **Thumbnail** from embedded artwork when available; otherwise an icon |
| AVIF | **Thumbnail** when the installed decoder supports it |

</details>

## Video posters

Supported videos staged by TGDrive for device, URL, or torrent uploads generate:

- a **Thumbnail** for Grid, List, and search,
- a **Poster** (JPEG up to **1920 × 1080**, capped at **1 MiB**, preserving
  aspect ratio without enlarging smaller videos), and
- a **Storyboard** for videos **≥ 15 s** (a single JPEG sheet of up to 100
  pictures, shown when you point at the seek bar and on chapter cards). Each
  picture is **240 × 150**, the 16:10 shape of Grid: it is filled and cropped,
  so portrait video shows the middle of the picture. A sheet is at most
  **1 MiB**. **Storyboard** rendering is capped at ~60 s during upload so large
  4K files never stall uploads. Waiting for another upload's previews does not
  count toward that cap.

Each asset is stored as its own encrypted Telegram document (and copied to the
**Channel Replica** when enabled), so MKVs and other document uploads do not
depend on Telegram's native video preview support. Original video bytes stay
unchanged.

The catalog links each file to its **Thumbnail**, **Poster**, and **Storyboard**.
They follow files through renames, moves, Trash, and restoration. Permanent
deletion removes their catalog references under the
[same Telegram-retention policy](guides/files.md#why-permanent-deletion-keeps-the-telegram-files)
as originals. **Primary Backup** snapshots retain the references, and the
**Channel Replica** copies and remaps them with the file. Restore backups with
a TGDrive version that supports these references; older versions can omit or
reject them.

The player opens paused with the stored **Poster** and does not autoplay.
**Play** resumes a known saved position; the timeline lets you scrub using the
stored **Storyboard** or jump back to the beginning. Without a **Storyboard**,
the seek bar and the chapters show only the time and the title. Seeking and
decoding can still produce a black frame on some videos.

Preview failures never fail the upload. If Telegram interrupts or delays a
preview, TGDrive retries it for up to about a minute, then finishes the file
without it. Failed assets are recorded for
[manual regeneration](#rebuild-existing-thumbnails). Accepted
server uploads can finish with the browser closed.

## Bandwidth and storage

All **Thumbnails**, **Posters**, and **Storyboards** share one **disk cache**. It uses
1% of the disk, at least 512 MiB and at most 8 GiB. After an eviction or a wipe, TGDrive
downloads the stored Telegram document again. It never decodes the original file again.

- **Zero live rendering on tile requests:** Serving Grid, List, search, and
  player previews only reads from this disk cache or downloads the
  stored Telegram document. Neither view renders a file on demand or downloads
  an original from Telegram just to make a **Thumbnail**.
- **Viewport-ordered loading:** List and Grid views queue nearby **Thumbnails**
  in viewport order and retry transient failures with bounded backoff.
  Unfinished requests cancel offscreen and retry when visible.
- **Reuse and access control:** The owner's browser keeps a stored
  **Thumbnail** and shows it again without a request. Regenerating it changes
  its address, so the new image appears. Share visitors always ask again (`304`
  reuses image bytes), so a revoked share stops showing images. Every request
  checks access, including cache hits and `304`s. Data-saving browsers show
  icons.
- **Leaving early:** If you close a video or folder while a preview image is
  arriving from Telegram, the server finishes loading it for your next visit.
- **Paused during playback:** While a file preview is open, the file list pauses
  pending **Thumbnail** requests and resumes them when you close the preview.
- **Missing assets return `204 No Content`**, leaving the format icon or
  timestamp.

## Rebuild existing thumbnails

1. Open **Settings → Cache → Thumbnails, posters, and storyboards**.
2. Choose **Regenerate thumbnails, posters, and storyboards**.
3. Pick a mode:
   - **Missing or failed only** *(default)*: generates only missing or
     previously failed **Thumbnails**, **Posters**, and **Storyboards**. Reuses
     an existing **Poster** when only the **Thumbnail** is missing. Music without
     artwork, videos under 15 seconds, and videos too large for a **Storyboard**
     are checked once and then skipped.
   - **Everything (force)**: re-renders and replaces all **Thumbnails**,
     **Posters**, and **Storyboards**. On bots, replaced Telegram documents
     cannot be deleted, so forced regeneration updates which document the
     catalog points to.
4. Review the bandwidth/runtime warning, then choose **Start regeneration**.
5. Track checked files, separate counts for **Thumbnails**, **Posters**, and
   **Storyboards**, skipped/failed counts, elapsed time, ETA, and source bytes
   read. You can close the browser and return later.

Use **Pause** and **Resume** to suspend or continue a run without losing
progress, or **Cancel Rebuild** to stop further work while keeping already
generated assets. Progress is saved locally between files and during reads when
possible. After a server restart, or when the database stays unavailable for
about two minutes, the run is **paused**: use **Resume** to continue. Demo visitors cannot start, pause, resume, or cancel regeneration.

The worker processes one file at a time and yields to active transfers and
playback before fetching another source block. Per-file read budgets remain
**64 MiB for videos and images** (**256 MiB for PDFs**) and **960 seconds across
attempts**, excluding deliberate foreground waits. Reads use the lower-priority
queue, paced to 2 MiB/s before block/cache overhead. The source-byte counter
includes cache reads, so it is not a network meter.

When generation fails, existing **Thumbnails**, **Posters**, and **Storyboards**
stay in place. Changed or removed files are skipped. Videos over 64 MiB can get a
**Thumbnail** and **Poster** this way, but not a **Storyboard**; those are made
during upload.

Early v2.3 test versions made **Storyboards** with smaller 160 × 90 pictures.
TGDrive treats those as missing: **Missing or failed only** replaces just the
**Storyboard** and keeps a good **Thumbnail** and **Poster**.

## Existing files and fallback

Encrypted uploads no longer fall back to Telegram's built-in message thumbnail,
because encrypted bytes do not have a usable plaintext preview on Telegram.
Files checked and found to have no artwork also show an icon without asking
Telegram again.
Bot-mode uploads with encryption off skip local staging and never download just
for previews; they use Telegram's own thumbnail until you run manual
regeneration.

Old v2.2 files without stored **Thumbnails**, **Posters**, or **Storyboards**
show their existing disk cache, a format icon, or a timestamp until you run
manual regeneration once.

Exact cache sizes, render deadlines, and decoder limits are in
[thumbnail rendering internals](architecture.md#thumbnail-rendering-internals).

## Container dependencies

Docker includes FFmpeg and Poppler's `pdftoppm`; no host installation is needed.
Keep the deployment image updated. Resource limits are not an OS security sandbox.
On Linux, the renderers cannot read the server's environment or memory, which hold
the encryption key. They run as the same user, so they can still read files that
user can read.
