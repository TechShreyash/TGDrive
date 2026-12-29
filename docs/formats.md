# Which files can I open?

[Docs home](README.md) · [Find and open files](guides/files.md) · [Missing thumbnails](thumbnails.md)

**You can store and download every kind of file, except empty ones.** This page tells you which files also
open in the browser, so that you can look at them without downloading. It is for v2.3. For v2.2.0, see [its
own list](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/usage.md#open-preview-and-download).

**On this page:** [File previews](#file-previews) ·
[TAR, 7z and RAR without extraction](#tar-7z-and-rar-without-extraction) ·
[Video and audio codecs](#video-and-audio-codecs) · [Archive extraction](#archive-extraction) ·
[Torrents and magnet links](#torrents-and-magnet-links)

## File previews

- **Pictures:** PNG, JPEG, GIF, WebP, AVIF, BMP, ICO and SVG open in the viewer with
  [zoom](guides/files.md#look-closely-at-a-picture), if your browser knows the format. HEIC, HEIF and TIFF
  only download, but they can have a [thumbnail](thumbnails.md).
- **Videos:** MP4, M4V, MOV, MKV, WebM, OGV, AVI, MPEG, 3GP, M2TS, FLV, WMV, ASF and VOB play as they are,
  without conversion. If the file has several audio tracks or subtitles, you can choose. Whether it plays
  depends on [what is inside](#video-and-audio-codecs).
- **Music:** MP3, M4A, AAC, FLAC, Ogg, Opus, WAV and WebA play with their cover picture, and go on [where
  you stopped](guides/files.md#resume-playback-or-reading). You can't choose an audio track.
- **PDFs:** with zoom, search and the outline, up to 256 MiB and 10,000 pages.
- **Archives:** ZIP, TAR, 7z and RAR [open like a folder](guides/files.md#open-one-file-from-an-archive).
  Some files inside must be [extracted first](#tar-7z-and-rar-without-extraction).
- **Text and code:** plain text, CSV, JSON, YAML, HTML, JavaScript, Python, shell scripts and many more,
  with colours for common languages. You see the first 256 KiB.
- **Markdown** looks like a finished page, and you can switch to the source.
- **Office files, ebooks and comics** only download.

[Open or download a file](guides/files.md#open-preview-and-download) ·
[Fix a playback problem](guides/files.md#video-wont-start-or-keeps-buffering)

<a name="very-large-pictures"></a>

**Very large pictures:** a thumbnail of a HEIC, PNG, TIFF or usual JPEG with 100 megapixels works even on
a server with 512 MB. A few other kinds must be in memory as a whole. If they don't fit, the file keeps its
icon, and you can still open and download it:

| Picture | Memory it needs | Server with 512 MB | Server with 1 GB |
| --- | --- | --- | --- |
| WebP without loss, 24 megapixels; AVIF or progressive JPEG, 48 megapixels | 190 MB | Only if enough is free | Works |
| WebP without loss, 48 megapixels | 300 MB | No thumbnail | Works |
| BMP, or progressive JPEG in full colour (4:4:4), 48 megapixels | 330 MB | No thumbnail | Works |
| WebP without loss or BMP, 100 megapixels | 570 MB | No thumbnail | No thumbnail |

After you give the server more memory, [make the missing pictures](thumbnails.md#rebuild-existing-thumbnails).

<details>
<summary>Exact limits of the previews</summary>

- **PDF:** search stops counting at 10,000 matches. Page images up to 40 megapixels, or 16 on touch
  devices.
- **Markdown:** headings, lists, task lists, tables, emphasis, strikethrough and code. Files above 64 KiB,
  or with an unusual amount of markup, open as source first. Links can't be clicked, images appear as
  their captions, and HTML is left out, so opening a file never contacts another site.
- **Code:** in a very long file, the end stays without colours. [All file
  endings](../tgdrive/media/previews.py)
- **ZIP and ZIP64:** one file only, not split, with up to 10,000 entries and a directory of up to 2 MiB.
  Single files open with the usual compression, Stored and Deflate. Pictures inside (PNG, JPEG, GIF, WebP
  and AVIF) open up to 32 MiB, text with its first 256 KiB. An encrypted file can appear in the list if the
  directory is readable.
- **TAR, 7z, RAR and RAR5:** up to 10,000 entries.

[Preview API](api.md#previews-and-media)

</details>

### TAR, 7z and RAR without extraction

- **TAR:** you can open or download each file.
- **7z, RAR and RAR5:** you can open a file only if it is stored without compression, as pictures and videos
  in a RAR often are. For the others, extract the archive.
- **Compressed TAR, such as `.tar.gz` and `.tar.zst`:** you see the list. To open a file, extract the
  archive.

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

A video file, such as an MKV, is a box. The picture and the sound inside are packed with a method that is
called a codec. TGDrive sends the original file, and your device must know its codecs.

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

You can import a `magnet:?` link, or a public web address of a `.torrent` file. A `.torrent` file from your
device does not work, and neither do torrents that exist only in the newer version 2 (v2) of BitTorrent.
Empty files in a torrent are left out. [Trackers, peers and other details](reference.md#torrents)

[Import a torrent](guides/import.md#import-a-torrent-or-magnet-link) ·
[Torrent limits and API](api.md#torrent-imports)
