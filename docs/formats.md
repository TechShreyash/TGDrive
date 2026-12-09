# Supported formats

[Docs home](README.md) · [Using TGDrive](README.md#use-tgdrive)

These formats describe v2.3. For v2.2.0, see the
[tagged file previews](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/usage.md#open-preview-and-download).

## File previews

Download any stored file in its original format. Use the browser preview to
inspect supported files before downloading.

| File | Browser preview |
| --- | --- |
| Images, including SVG | Image viewer. Rendering depends on the browser. |
| PDF | Page, zoom and fit controls. Up to 256 MiB and 10,000 pages. |
| Video or audio | Original playback with track and subtitle choices where available. Support depends on the container, codecs and browser. |
| Markdown | Rendered headings, lists, emphasis and code, with a source view. Image captions and link text appear without loading external resources. |
| Other supported text and code | Read-only preview of the first 256 KiB. Examples include plain text, CSV, JSON, YAML, HTML, JavaScript, Python, and shell scripts. See the [extension map](../tgdrive/media/previews.py). |
| ZIP and ZIP64 | Browse the directory without extracting it. Single-volume archives only, with up to 10,000 entries and a 2 MiB directory. An encrypted file can appear in the listing when its directory is readable. |
| Office, OpenDocument, ebooks and comics | Original download. |

[Open or download a file](guides/files.md#open-preview-and-download) ·
[Fix a playback problem](guides/files.md#video-wont-start-or-keeps-buffering) ·
[Preview API](api.md#previews-and-media)

## Archive extraction

| Format | Extensions |
| --- | --- |
| ZIP (Stored, Deflate, BZIP2 or LZMA) | `.zip` |
| 7z, RAR and RAR5 | `.7z`, `.rar` |
| TAR | `.tar` |
| Compressed TAR | `.tar.gz`, `.tgz`, `.tar.bz2`, `.tbz`, `.tbz2`, `.tar.xz`, `.txz`, `.tar.zst`, `.tzst` |
| Single compressed file | `.gz`, `.bz2`, `.xz`, `.zst` |

Extraction supports password-protected ZIPs. TGDrive rejects split archives,
other encrypted archives, unsafe or duplicate paths, links, and empty regular
files. Some RAR features and large dictionaries are unsupported. Docker
includes libarchive, the reader used for extraction.

[Create or extract an archive](guides/files.md#create-zips-and-extract-archives) ·
[Archive job limits](api.md#archive-jobs)

## Torrents and magnet links

Use a public HTTP(S) `.torrent` URL or a magnet link. TGDrive supports
BitTorrent v1 and uses the v1 data in hybrid torrents. A v2-only torrent
cannot be imported.

TGDrive discovers peers through IPv4 DHT and public UDP trackers. It ignores
HTTP trackers and web seeds. Imports need reachable peers.

[Import a torrent](guides/import.md#import-a-torrent-or-magnet-link) ·
[Torrent limits and API](api.md#torrent-imports)
