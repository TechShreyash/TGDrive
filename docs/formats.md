# Supported formats

[Docs home](README.md) · [Using TGDrive](README.md#use-tgdrive)

These formats describe v2.3. For v2.2.0, see the
[tagged file previews](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/usage.md#open-preview-and-download).

**On this page:** [File previews](#file-previews) ·
[TAR, 7z and RAR without extraction](#tar-7z-and-rar-without-extraction) ·
[Video and audio codecs](#video-and-audio-codecs) · [Archive extraction](#archive-extraction) ·
[Torrents and magnet links](#torrents-and-magnet-links)

## File previews

Download any stored file in its original format. Use the browser preview to
inspect supported files before downloading.

| File | Browser preview |
| --- | --- |
| PNG, JPEG, GIF, WebP, AVIF, BMP, ICO and SVG | Image viewer with [zoom](guides/files.md#look-closely-at-a-picture). Rendering depends on the browser. |
| HEIC, HEIF and TIFF | Original download. They can still have a [thumbnail](thumbnails.md) in My Files. |
| PDF | Page, zoom and fit controls, search in the text, and the outline if the PDF has one. Search stops counting at 10,000 matches. Up to 256 MiB and 10,000 pages. Page images up to 40 megapixels, or 16 on touch devices. |
| Video: MP4, M4V, MOV, MKV, WebM, OGV, AVI, MPEG, 3GP, M2TS, FLV, WMV, ASF and VOB | Original playback, without conversion. If the file has more than one audio track or has subtitles, the player lets you choose. Whether it plays depends on the [codecs inside](#video-and-audio-codecs). |
| Audio: MP3, M4A, AAC, FLAC, Ogg, Opus, WAV and WebA | The browser's own audio player, with the stored artwork if there is one. It goes on [where you stopped](guides/files.md#resume-playback-or-reading). There is no choice of audio track. |
| Markdown | Rendered headings, lists, task lists, tables, emphasis, strikethrough and code, with a source view. Shows the first 256 KiB. Files above 64 KiB, or with an unusual amount of markup, open as source first. Links can't be clicked, images appear as their captions, and HTML is left out, so opening a file never contacts another site. |
| Other supported text and code | Read-only preview of the first 256 KiB. Examples include plain text, CSV, JSON, YAML, HTML, JavaScript, Python, and shell scripts. Common programming languages, JSON, YAML, TOML, INI, CSS, HTML and XML get colours. In a very long file, the end stays without them. See the [extension map](../tgdrive/media/previews.py). |
| ZIP and ZIP64 | Browse the folders, and open or [download a single file](guides/files.md#open-one-file-from-an-archive) without extracting the ZIP. Single files work with Stored and Deflate, the usual compression. Pictures (PNG, JPEG, GIF, WebP and AVIF up to 32 MiB) and the first 256 KiB of text open in the viewer. Single-volume archives only, with up to 10,000 entries and a 2 MiB directory. An encrypted file can appear in the listing when its directory is readable. |
| TAR, 7z, RAR and RAR5 | The same viewer as for ZIP, with up to 10,000 entries. Files that are stored without compression open or download on their own: all in a plain TAR, and often pictures and videos in a RAR. For the others, extract the archive. See [what opens without extraction](#tar-7z-and-rar-without-extraction). |
| Compressed TAR, such as `.tar.gz` and `.tar.zst` | Lists the files. To open one, extract the archive. |
| Office, OpenDocument, ebooks and comics | Original download. |

[Open or download a file](guides/files.md#open-preview-and-download) ·
[Fix a playback problem](guides/files.md#video-wont-start-or-keeps-buffering) ·
[Preview API](api.md#previews-and-media)

### TAR, 7z and RAR without extraction

| Format | List of files | Open or download one file |
| --- | --- | --- |
| TAR | The start of a very long TAR | Yes |
| 7z | Complete, also for a solid archive | Only if it is stored without compression |
| RAR and RAR5 | The start of a very long RAR | Only if it is stored without compression |
| Compressed TAR | The start of a very long archive | No |

- **Long archives.** A TAR or RAR has no table of contents, so TGDrive goes from file
  to file. For one list it reads at most 32 MiB from Telegram, in blocks of 1 MiB, and
  stops after 30 seconds. That is about 30 large files, or thousands of small ones. The
  viewer says when the list is not complete.
- **Compressed files.** Reading one could mean unpacking everything before it. Extract
  the archive instead, or download it.
- **Not listed.** Split archives, a 7z or RAR with hidden file names, damaged archives,
  and archives that contain unsafe paths or the same file twice. The viewer says why.
- **Links and special files** are listed, but do not open.

A single compressed file, such as `notes.txt.gz`, has no preview. It can be extracted.

### Video and audio codecs

A video file is a container, such as MKV, that holds a video and an audio codec.
TGDrive sends the original file, and your browser or the player decodes it on your
device.

| Codec | Level | What to expect |
| --- | --- | --- |
| H.264 video | Supported | Plays on current browsers. |
| HEVC (H.265) video, 8-bit and 10-bit | Needs hardware decoding | Smooth at 1080p if your device has an HEVC decoder. Without one, the player decodes in software, which is often choppy, and says so. |
| AAC, AC-3 and E-AC-3 audio | Supported | |
| VP8, VP9, AV1, MPEG-1, MPEG-2, MPEG-4 and Theora video | Tested only | The player can decode them. |
| 4K and HDR video | Tested only | Needs hardware decoding to be smooth. HDR colors depend on the browser and the screen. |
| MP3, Opus, Vorbis, FLAC, DTS and TrueHD audio | Tested only | The player can decode them. |
| WMV, VC-1, Microsoft MPEG-4, RealVideo and ProRes video | Not supported | The player names the codec and offers the download. |
| WMA, WavPack and TTA audio | Not supported | The picture plays without sound, and the player says so. |

- **Supported** formats must play before a version is released, in MP4 and MKV files on
  Chrome for desktop, Chrome for Android and Safari on iPhone.
- **Tested only** formats are tried before a release, but a problem with one does not
  hold the release back.

[Fix a playback problem](guides/files.md#video-wont-start-or-keeps-buffering) ·
[Release checks](release.md#playback-preview-and-archive-checks)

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
