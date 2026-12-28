# Screenshots and demo videos

[Docs home](../README.md) · [Gallery and video chapters](../showcase.md) · [Project README](../../README.md)

The historical gallery and video were captured on **28 October 2026**.
The historical collection contains **23 JPEG screenshots** and one
**62-second silent tour**.
It illustrates features, not throughput, physical-device compatibility or
successful recovery. Some sample files show an earlier **Added** date; that is
not the screenshot date.

> [!NOTE]
> These captures predate the 2.3 interface redesign. Layout, colors and the
> reader toolbar have changed. Recovery and configuration controls also differ;
> use the written guides for current steps. The recovery-file/key form and
> manual-budget controls are obsolete illustrations.

| Status | Files |
| --- | --- |
| Outdated (whole interface changed) | `drive-overview`, `drive-list`, `mobile-drive`, `new-menu`, `file-actions`, `create-zip`, `extract-archive`, `archive-result`, `url-import`, `torrent-import`, `image-preview`, `audio-preview`, `pdf-reader`, `cache-settings`, `transfer-settings`, `performance-overview`, `performance-resources`, `preloads`, `recovery-file`, `thumbnail-rebuild`, `current-features.mp4` |
| Header only changed | `media-preview`, `video-settings`, `video-continue` |

New pictures needed for v2.3, none taken yet:

- The player with a picture at the seek bar, and its open chapter cards.
- The messages for a video that can't play smoothly and for audio that can't be played.
- A finished extraction with skipped items, and a failed one with its saved files.
- The audio viewer with artwork, and a Markdown file with a table and a task list.
- **Shared Links** with its **Share Links** and **Download Links** tabs, and the **Copy
  Download Link** dialog with the time left on an active link, for the
  [sharing guide](../guides/share.md).
- **Settings → Cache** and **Settings → Transfer limits** with **Automatic** sizes,
  **Performance → Overview** with a finished **Speed check**, and **Performance → Tuning**.
- **Logs** with an open **Details** row.
- **Backups** with a confirmed backup, **Storage recovery** with **Backup found**, and
  **Connections** with the Main Bot and Storage Bots.
- My Files in **List** and on a phone, and **Recent**.
- An open demo with **Owner sign-in** in the sidebar.

<a id="readme-banner"></a>

## README lead image

The README uses [my-files-space-atlas.jpg](my-files-space-atlas.jpg), a
1440 × 620 Chromium capture of My Files in the local v2.3 demo at `8ff8075`.
The Space atlas folder combines sample folders and a synthetic PDF with three
NASA images. [Earthrise](https://www.nasa.gov/image-detail/apollo-8-earthrise/) ·
[Blue Marble](https://commons.wikimedia.org/wiki/File:The_Blue_Marble,_AS17-148-22727.jpg) ·
[Saturn and its rings](https://science.nasa.gov/resource/the-day-the-earth-smiled/)
(NASA/JPL-Caltech/SSI).

The [earlier v2.3 capture](my-files-dev.jpg) shows the original thumbnail test
folder.

Recheck the lead image with the final release interface. Keep public captures
free of credentials and private files. When replacing it, update the README
caption and link together. Older links to the historical image remain available
through the [gallery](../showcase.md).

## v2.3 guide screenshots

The JPEGs in [guides/](guides/) show the current UI in Chromium at `f095631`.
The Space atlas drive uses the sample files listed above. The URL dialog
was opened without a download, the torrent picker uses fixture metadata,
the upload uses a test transfer, and the sharing dialog was captured before creating a link.

| Screenshot | Guide |
| --- | --- |
| [File actions](guides/file-actions.jpg) | [Organize files](../guides/files.md#browse-and-organize) |
| [New menu](guides/upload-menu.jpg) | [Upload a file or folder](../guides/upload.md) |
| [Upload progress](guides/upload-progress.jpg) | [When you can close the tab](../guides/upload.md#can-i-close-the-tab) |
| [Upload from URL](guides/url-import.jpg) | [Import a direct link](../guides/import.md#import-from-a-url) |
| [Torrent file picker](guides/torrent-files.jpg) | [Choose files to import](../guides/import.md#import-a-torrent-or-magnet-link) |
| [Share link](guides/share-link.jpg) | [Share a file or folder](../guides/share.md#share-and-revoke) |
| [Main Bot card](guides/main-bot.jpg) | [Telegram bot access](../configuration.md#telegram-bot-access) |
| [Bot imports page](guides/bot-imports.jpg) | [Telegram bot access](../configuration.md#telegram-bot-access) |

The two bot screenshots show a synthetic bot and made-up user IDs. They were
captured with the change that added them, not at `f095631`.

Recheck the screenshots against the release candidate.

## What is included

| JPEG basenames | Coverage |
| --- | --- |
| `drive-overview`, `drive-list`, `new-menu`, `file-actions`, `mobile-drive` | Browsing, upload/import entry points, actions and emulated phone layout |
| `torrent-import`, `create-zip`, `extract-archive`, `archive-result`, `url-import` | Import/archive dialogs and the completed Notes.zip |
| `media-preview`, `video-continue`, `video-settings`, `image-preview`, `audio-preview` | Player at capture time, Continue, built-in settings, images and audio |
| `pdf-reader` | PDF reader |
| `preloads`, `performance-overview`, `performance-resources` | Local demo cache coverage and illustrative resource/traffic readings |
| `cache-settings`, `transfer-settings`, `thumbnail-rebuild` | Local demo configuration and rebuild confirmation |
| `recovery-file` | Obsolete local demo recovery-file/key form; not current restore instructions |

The file-browser, import/archive, player and reader captures use disposable
original samples in the public demo's **Showcase** workspace. Configuration,
monitoring and recovery captures use a **local synthetic fixture**, labelled
**Demo**. Its data and metrics are illustrative. The phone screenshot uses an
emulated viewport.

## Feature tour

[**current-features.mp4**](current-features.mp4) is **62 seconds**, approximately
**0.94 MiB**, encoded as H.264 at **1536 × 760 / 30 fps**. The original
1536 × 639 app view is preserved above a caption band.
[Chapter timestamps](../showcase.md#watch-the-feature-tour)

The recording uses actual browser screenshots sampled at **2 fps**, assembled
with edited cuts and captions, plus a four-second hold of the actual extraction
screenshot and five seconds of intro/closing stills. It is not continuous real-time
footage; encoding at 30 fps does not add captured motion. No simulated cursor was added.

| Shown | What actually happened |
| --- | --- |
| ZIP creation | Notes.zip was created from disposable public-demo samples; the job completed and the ZIP appeared in the drive. |
| Torrent and extraction dialogs | Their setup/options were opened; neither operation was submitted. |
| Continue and player settings | The sample video was played, paused and reopened; Continue was chosen. Settings show the built-in menu at capture time. |
| Recovery, configuration and monitoring | Local demo screens only. No recovery began, no key was exported and no thumbnail rebuild started. |

## Replace or extend a capture

1. Use disposable, original or redistributable samples. Prefer an isolated
   collection; keep recovery rehearsals and provider tests separate from a UI tour.
2. Show the current feature in a settled, legible state. Preserve the app view;
   restore viewport/appearance changes afterwards. Label local fixtures and
   emulated devices, and distinguish completed actions from dialogs only.
3. Exclude passwords, tokens, recovery keys, phone/account/channel identifiers and
   unrelated files. Capture share options before generating a URL; revoke any
   disposable links afterward. Keep raw frames, logs and session data in ignored staging.
4. Save final images/video here with descriptive names and matching format
   extensions. Disclose cuts, frame sampling, captions and overlays. Inspect
   legibility, cropping and playback before replacing the public assets.
5. Update captions and links in the [gallery](../showcase.md) and README.
   Remove obsolete media and references together.

GitHub includes these checked-in assets in each tagged source archive and may open an
MP4 download page instead of playing it inline. Use a GitHub attachment URL only
after uploading the real video through its Markdown editor.
