# Screenshots and demo videos

[Docs home](../README.md) · [Gallery and video chapters](../showcase.md) · [Project README](../../README.md)

How to replace a picture, and where each one comes from.

## Replace a picture or video

**Never show** passwords, tokens, keys, phone numbers, account or channel IDs, or private files. Take a
picture of the share dialog before it creates a link, and revoke test links. Keep raw recordings and logs
in the ignored `cache/` or `output/`.

1. Use samples that you made or may publish. The quickest source is the
   [sample server](../development.md#preview-with-sample-content).
2. Wait until the page has loaded, then capture it in the window size of the other pictures.
3. Say in this file what is real and what is made up: a stand-in for Telegram, a dialog that was only
   opened, a cut, or a caption that was added later.
4. Save the file here under a name that describes it. Look at it once more in full size.
5. Update its caption in the [gallery](../showcase.md), the guides and the README, and delete the old file
   together with its links.

GitHub may offer an MP4 as a download and not play it. To play it in a README, upload the video through
GitHub's Markdown editor and use that address.

## Gallery

The gallery was captured on **28 December 2026** in Chromium with a window of 1440 × 760.
The phone picture uses an emulated window of 390 × 844. They explain features, and
prove no speed, no working phone and no successful recovery.

| Pictures | Source |
| --- | --- |
| `drive-overview`, `drive-list`, `drive-light`, `mobile-drive`, `new-menu`, `create-zip`, `extract-archive`, `url-import`, `torrent-import`, `image-preview`, `pdf-reader`, `media-preview`, `video-settings` | Public demo with its sample files. The dialogs were opened and not submitted. |
| All others | Local browser fixture with extra sample files. All names and numbers are made up. [How these states were made](#fixture-states) |

The public demo names the sources of its samples in **Start-here.txt**: photos and videos
from the [NASA Scientific Visualization Studio](https://svs.gsfc.nasa.gov/30623/), music
from [Samplelib](https://samplelib.com/sample-mp3.html), a document from the
[Library of Congress](https://data.labs.loc.gov/digitized-books/), and small files made
for the demo.

<a id="fixture-states"></a>

### Fixture states

The fixture runs the real TGDrive app and web page. Telegram and MongoDB are stand-ins.
The mountain pictures, videos, sounds and documents were drawn or generated for this
gallery. No page was edited.

| Pictures | What is real, and what is made up |
| --- | --- |
| `player-seek-preview`, `player-chapters`, `video-not-smooth`, `video-no-sound` | The real player, with chapters from the file and pictures made by TGDrive's own preview code. The "too slow" video is HEVC at 1080p. The "no sound" video has a TTA track and an AAC track. |
| `transfers`, `logs`, `extraction-results` | The jobs and events were put into the real transfer list and the real log. No file was transferred and no archive was extracted. |
| `file-actions`, `copy-dialog` | The menu and the dialog were opened. Nothing was copied. |
| `shared-links`, `download-link` | Real links of the fixture. Their dates and the number of opens were set. |
| `performance-overview`, `performance-server`, `performance-telegram`, `preloads` | The readings are made up: a server with 4 cores and 4 GiB, 11 bots, traffic, and cached files. TGDrive's own rules chose the limits for that server. |
| `cache-settings`, `transfer-settings` | The real pages and the limits for the same made-up server. Nothing was saved. |
| `speed-check`, `speed-check-parts` | The readings are made up and nothing was measured. TGDrive's own rules judged them and wrote the text. |
| `backups`, `storage-recovery` | The status was set in the fixture. No backup was sent and nothing was restored. |

<a id="readme-banner"></a>

## README pictures

The WebP pictures in [readme/](readme/) are drawn from one page, [design.html](readme/design.html): the
lead picture, the cards, the diagram and the buttons. Their texts are in that page, so a card and its
`alt` text in the README must change together.

To draw them again, open the page in Chromium from this folder, take a picture of each element with
`data-out` with a transparent background, and save it as WebP under that name. With Playwright:
`page.locator('[data-out="hero"]').screenshot(path="hero.png", omit_background=True)`.

Three cards are drawings and no screenshots: the split file, the encrypted names and the terminal. The
numbers on the speed banner and the bot card come from the [benchmark results](../benchmarks/README.md).
The banner shows only what held in every run. Change them together.

The screenshots inside the others are the JPEGs next to it, and [new-menu](new-menu.jpg) from the gallery. They
were taken on 28 December 2026 in Chromium with the
[sample server](../development.md#preview-with-sample-content). The app and the web page are
real; Telegram and MongoDB are stand-ins. The **Local demo** note was turned off.

| Picture | Window | What it shows |
| --- | --- | --- |
| [my-files-dark](readme/my-files-dark.jpg) | 1440 × 760 | A made-up drive |
| [video](readme/video.jpg) | 1000 × 625 | The real player and TGDrive's own seek pictures. The film was cut from a NASA film; its chapters and its sound were added |
| [pdf](readme/pdf.jpg), [archive](readme/archive.jpg) | 1000 × 625 | The real viewers with sample files |
| [share](readme/share.jpg) | 1000 × 625 | The dialog was filled in and not submitted |
| [phone](readme/phone.jpg) | 390 × 760 each | Three emulated phone windows. The frames and the background were added afterwards |

The space photos, the PDF, the recipe and the map are samples of the public demo. The song and its
cover were generated. Credits: film from the
[NASA Scientific Visualization Studio](https://svs.gsfc.nasa.gov/30623/);
[Earthrise](https://www.nasa.gov/image-detail/apollo-8-earthrise/),
[Blue Marble](https://commons.wikimedia.org/wiki/File:The_Blue_Marble,_AS17-148-22727.jpg) and the
Apollo photos: NASA;
[Saturn](https://science.nasa.gov/resource/the-day-the-earth-smiled/): NASA/JPL-Caltech/SSI;
Pillars of Creation: NASA, ESA, CSA, STScI.

An [earlier capture](my-files-dev.jpg) stays for old links. Compare the README pictures with the final release.

## v2.3 guide screenshots

The JPEGs in [guides/](guides/) show the current UI in Chromium. The file actions and the URL
dialog are copies of the gallery pictures. The torrent picker uses fixture metadata, the
upload uses a test transfer, and the sharing dialog was captured before creating a link. The
two bot pictures show a made-up bot and user IDs.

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

Compare all of them with the release candidate.

## Feature tour

The tour is older than the gallery. It shows an earlier design of Performance, Logs, Shared
Links, Settings and Backups.

[**current-features.mp4**](current-features.mp4) is **67 seconds** and **1.74 MiB**. It is
silent, encoded as H.264 at **1440 × 840 / 24 fps**. The page is 1440 × 760, with a caption
band below it. [Chapter timestamps](../showcase.md#watch-the-feature-tour)

The page was recorded in Chromium on 28 December 2026 while a script used it, at normal
speed. Loading times and the way between the chapters were cut. The pointer, the ring at a
click and the captions were added to the video afterwards.
[feature-tour.jpg](feature-tour.jpg) is one of its frames.

| Shown | What actually happened |
| --- | --- |
| Upload | A file was chosen and sent to the fixture. Telegram is a stand-in, so the speed means nothing. The small preview was made beforehand with TGDrive's own preview code. |
| Photo, PDF, video and ZIP | The real viewers opened generated sample files. |
| Share link | A link for one day was created in the fixture. The step that shows its address was cut. |
| Performance | Example readings, and a finished speed check of the test container. |
| Backups | A made-up confirmed backup. |
