# Store Thumbnails, Posters, and Storyboards as encrypted Telegram documents

Every file is encrypted before upload, so Telegram's built-in message thumbnail can't be used, covers kept only in the local cache were lost when the cache was wiped or full, and live browser decoding of video timeline previews was slow and wasted bandwidth. TGDrive now generates a **Thumbnail** for each supported file, plus a **Poster** and **Storyboard** (up to 100 frames on a single JPEG sprite sheet for videos ≥ 15 s) for each video, from the local staged copy during upload. It stores each as its own encrypted Telegram document (copied to the Channel Replica too), so serving tiles and player previews only reads from the 512 MiB disk LRU cache or downloads the stored document from Telegram — with zero live rendering on the request path and no live frame decoding in the player.

## Considered Options

- Local disk cache only (the v2.2 behaviour): lost on cache wipes or eviction, and PDFs had no way to recover.
- Live rendering on tile request or live keyframe decoding in the player: contended on one renderer slot, caused random missing icons, and spent bandwidth on hover.
- Store small images in MongoDB: no extra Telegram messages, but they're missing after recovery and Posters/Storyboards are too large.
- Automatic backfill on upgrade: avoided to prevent surprise bandwidth spikes; owners run manual regeneration ("Missing or failed only" or "Everything") when ready.
- Storyboard tiles in the video's own shape: shows the whole picture, but hover and chapter cards would change shape per video and stop matching Grid. Tiles use Grid's 16:10 frame instead, filled and cropped.

## Consequences

- Each supported file sends one extra Telegram message, and videos ≥ 15 s send up to three (Thumbnail, Poster, Storyboard).
- Storyboard generation is capped at ~60 s during upload so large 4K files never stall uploads; failed assets are recorded for manual regeneration.
- Storyboard tiles are 240 × 150 in a sheet capped at 1 MiB. Cropping happens before the sheet is stored, so changing the shape or size means regenerating every Storyboard. Widescreen video loses about 10% of its width, and portrait video shows only the middle of the picture. The Poster keeps the video's own shape.
- Videos without a Storyboard show only the time and chapter title on hover and chapter cards.
- Bot-mode uploads with encryption off skip local staging and never download just for previews; they use Telegram's own thumbnail until manual regeneration.
- Bots can't delete replaced documents, so forced regeneration only changes which document the catalog points to.
- Old v2.2 files without stored previews show their existing disk cache or an icon/timestamp until manual regeneration is run once.

## Update: the disk cache grows with the disk

The preview cache is no longer fixed at 512 MiB. It takes 1% of the disk, at least 512 MiB and at most 8 GiB (`preview_disk_bytes` in `tgdrive/core/sizing.py`).
