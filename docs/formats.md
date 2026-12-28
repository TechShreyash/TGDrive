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
| PDF | Page, zoom and fit controls. Up to 256 MiB and 10,000 pages. Page images up to 40 megapixels, or 16 on touch devices. |
| Video or audio | Original playback with track and subtitle choices where available. Support depends on the container, codecs and browser. |
| Markdown | Rendered headings, lists, emphasis and code, with a source view. Files above 64 KiB, or with an unusual amount of markup, open as source first. Image captions and link text appear without loading external resources. |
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

Extraction supports password-protected ZIPs only. An encrypted 7z or RAR archive
can't be extracted.

TGDrive skips empty files, links, and special files such as pipes. **Transfers** shows
how many were skipped. An archive that holds nothing else is refused.

TGDrive refuses the whole archive if it is split or damaged, has unsafe or duplicate
paths, or is over a [limit](api.md#archive-jobs). Some RAR features and large
dictionaries are unsupported. Docker includes libarchive, the reader used for
extraction.

Names in ZIPs from Windows and older programs are converted: backslashes become
folders, spaces around a name are removed, and names that are not Unicode are read
as Japanese (CP932) or Western (CP437) text. Drive names ignore case, so a second
name that only differs in case gets ` (1)`.

[Create or extract an archive](guides/files.md#create-zips-and-extract-archives) ·
[Archive job limits](api.md#archive-jobs)

## Torrents and magnet links

Use a public HTTP(S) `.torrent` URL or a `magnet:?` link. TGDrive supports
BitTorrent v1 and uses the v1 data in hybrid torrents. Local `.torrent` file
uploads, bare infohashes, v2-only torrents, and IPv6 are unsupported.

| Feature | Support |
| --- | --- |
| Trackers | IP-pinned UDP trackers (direct) and HTTP/HTTPS trackers via TGDrive's loopback validating proxy. Mixed tracker lists skip unsafe or unreachable entries and proceed. |
| Web seeds | HTTP/HTTPS `url-list` and magnet `ws=` via the loopback validating proxy (post-DNS and redirect-safe private-IP blocking). The server does not need to host padding files. |
| Peer discovery | IPv4 DHT (direct) plus supported trackers. Imports need reachable peers or web seeds. |
| Long names | A name over 255 bytes is stored on the server under a shorter one. The file keeps its full name in your drive. |
| Padding & 0-byte files | BitTorrent padding files (`attr` containing `p`) and 0-byte files are omitted from the manifest and file picker. Torrents with zero non-empty, non-pad files fail clearly. |

[Import a torrent](guides/import.md#import-a-torrent-or-magnet-link) ·
[Torrent limits and API](api.md#torrent-imports)
