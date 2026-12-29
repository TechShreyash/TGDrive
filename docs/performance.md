# How TGDrive decides: caching, queues and limits

[Docs home](README.md) · [Find out why TGDrive is slow](performance-tuning.md) · [Architecture](architecture.md) · [How fast is TGDrive](speed.md)

The rules behind the speed of TGDrive, with their numbers. **Is your drive slow?** Start with a
[speed check](performance-tuning.md#run-a-speed-check): it names the slow part and the fix.

**On this page**

- [Find out what is slow](#find-out-what-is-slow)
- [Automatic tuning](#automatic-tuning)
- [Sizes for your server](#sizes-for-your-server)
- [Cache limits](#cache-limits)
- [Automatic read-ahead](#automatic-read-ahead)
- [Shared-download load and queues](#shared-download-load-and-queues)
- [URL import intake](#url-import-intake)
- [File transfer speed limits](#file-transfer-speed-limits)
- [Device uploads and the open page](#device-uploads-and-the-open-page)
- [Upload pipeline and smaller splits](#upload-pipeline-and-smaller-splits)
- [Archive work](#archive-work)
- [Video controls and startup](#video-controls-and-startup)
  - [Seek and chapter previews](#seek-and-chapter-previews)
  - [Browser playback buffer](#browser-playback-buffer)
  - [Diagnosing playback waits](#diagnosing-playback-waits)

| Word | Meaning |
| --- | --- |
| Cold / warm | The bytes must come from Telegram / are in the server's cache |
| Origin | Telegram, as the source of missing bytes |
| Read-ahead | Fetching the next bytes before somebody asks |
| Staging | Disk space for files that are not in Telegram yet |
| Block | 1 MiB of a file, the unit of the cache and of the queues |

<a name="follow-the-data-path"></a>
<a name="investigate-a-slowdown"></a>
<a name="read-the-performance-page"></a>

## Find out what is slow

`GET /api/v1/performance?include=timings` shows where the time went in the last five minutes. All values
are milliseconds, with a count, an average and a maximum.

| Field | Meaning | If it is high |
| --- | --- | --- |
| `database.startup_round_trip_ms` | One answer of MongoDB, measured at startup. TGDrive logs a warning above 10 ms | [Move the database closer](performance-tuning.md#database-distance) |
| `database.commands` | All MongoDB commands | The same, or the database server is too small |
| `database.ownership_valid_seconds` | Time until writes pause, without another renewal | Near **0** is the problem: MongoDB does not answer |
| `write_lock` | How long changes waited for each other, and took | A large import or move is running. A change above 5 seconds is logged |
| `event_loop_delay` | How late the server reacted | The CPU is overloaded, or a task blocks every request. Above 250 ms is logged |
| `threads` | Waiting for a worker thread: `io` (reads), `write`, `hash` (passwords), `cpu` (decryption, checksums) | `io` and `write`: a slow disk or database. `cpu`: too few cores |
| `routes` | For each route: time to the first byte, server errors, database work | Look at the database numbers of the slow route first |

Route names never contain file names, IDs or share tokens.

## Automatic tuning

The governor ([`core/governor.py`](../tgdrive/core/governor.py)) measures the server every five seconds
and changes these values while TGDrive runs. **Performance → Server → Limits TGDrive chose** shows each
value with its reason, and `tuning` in `GET /api/v1/performance` returns them.

| Value | Rule |
| --- | --- |
| Memory cache | A quarter of the available memory, up to its limit. Zero while a helper program waits for memory |
| Disk cache | Half of the free disk above the reserve, up to its limit |
| Staging, and the largest file | Free disk above the reserve plus what staging uses already, up to its limit |
| Free disk to keep | Your setting, or 1 GiB or 5 % of the disk, whichever is more |
| Preload jobs | As configured, but at most 4 for each CPU |
| Telegram requests | Never raised. [Each account slows down by itself](#upload-pipeline-and-smaller-splits) |

[The limits, and how to change them](reference.md#performance-and-cache-settings)

- **A lower value works at once. A higher one waits** until it is more than 10 % higher, so values do not
  jump up and down.
- Live values are not saved: after a restart, TGDrive measures again.
- A memory reading of the container contains files that Linux keeps in memory. TGDrive counts half of
  those that Linux can drop as free, so uploads do not shrink the memory cache.
- If memory can't be measured, the last value stays, and nothing grows.
- In a virtual machine, the disk can look larger than it is.
  [Check the real one](reference.md#deployment-variables-outside-application-settings).
- All uploads, imports and archive jobs share one staging budget. A job for an archive or torrent counts
  once, with its uploads. **Checks of free space are measurements and not reservations:** another program
  can still fill the disk.

These limits do not cover the whole process. Preview images have their own disk cache: 1 % of the disk,
512 MiB to 8 GiB.

## Sizes for your server

TGDrive chooses its sizes from the CPU cores and memory that it may use
([`core/sizing.py`](../tgdrive/core/sizing.py)). A container limit counts instead of the whole
server, and part of a core counts too. With a limit, the plan stays below 90% of it (95% below
1 GB). Without one, it stays below 65% of the server's memory: MongoDB and other programs need the
rest.

| Size | 1 core, 512 MB limit | 2 cores, 4 GB shared | 32 cores, 128 GB limit |
| --- | --- | --- | --- |
| Threads for database reads and other waiting | 16 | 32 | 96 |
| Threads for password checks. Sign-ins still take turns | 1 | 2 | 16 |
| Threads for decryption and checksums | 1 | 2 | 32 |
| Threads for each of media cache, staged reads and import writes | 4 | 4 | 32 |
| MongoDB connections | 24 | 40 | 104 |
| **Concurrent transfers**, when automatic | 2 | 2 | 32 |
| Upload chunks that arrive at once | 2 | 4 | 64 |
| Files checked at once | 1 | 2 | 16 |
| Previews at a time, for viewers and again in the background | 1 | 1 | 16 |
| Archive and PDF jobs | 1 | 2 | 16 |
| Preload jobs | 1 | 2 | 16 |
| Extra connections of URL imports | 4 | 16 | 128 |
| Reads that may wait for Telegram | 256 | 256 | 4,096 |
| Media memory cache | 8 MiB | 397 MiB | 21 GiB |
| Stream memory | 16 MiB | 397 MiB | 21 GiB |
| Memory for previews, archives and PDFs together | 136 MiB | 658 MiB | 28 GiB |
| Memory for torrents together | 34 MiB | 164 MiB | 7 GiB |

A saved setting wins over an automatic size. Telegram's limits for each account do not depend on the
server, so a larger server does not raise them.

**When memory runs low,** TGDrive first empties its media cache. Then new previews, archives, PDF jobs
and torrents wait, and Transfers shows **Waiting for free server memory**. A program that is alone
starts after 30 seconds anyway. On a small server it gets a smaller limit, so an extreme file fails with
a reason. If memory still runs out, Linux stops the helper program before TGDrive.

**After you change a container limit,** the media cache, stream memory, memory for helper programs and
torrents, and automatic transfers follow within seconds. Threads, connections, preview slots and the
small caches for images and ZIP contents need a restart.

## Cache limits

The cache is a copy. Clearing it never touches your files in Telegram. [How it
helps](performance-tuning.md#how-cache-helps)

| Cache | Size | A block leaves |
| --- | --- | --- |
| Memory | [Automatic tuning](#automatic-tuning) | After 10 minutes without use |
| Disk | [Automatic tuning](#automatic-tuning) | After the retention time without use, 24 hours by default |
| Stream memory: blocks on their way to viewers | Starts at a sixteenth of its limit, at least 32 MiB if the limit allows it. Never below 2 MiB | When the viewer has it |

- **Memory holds decrypted blocks,** so a popular file is decrypted once. **The disk holds the encrypted
  bytes.** A block can be in both, so do not add the two sizes.
- A new block must be used again before it is protected. Protected blocks fill at most 75 % of a cache,
  so one large download does not push out what people watch. No block is safe for ever.
- Every block on disk has a checksum. A damaged or half-written one is fetched again.
- The list of cached blocks is saved once a minute. A crash forgets the newest names, and the next read
  finds the blocks again.
- If the disk is too slow for the memory cache, a block stays in memory only.
- **Stream memory grows** only while a viewer waits or a cold download could use more, by one starting
  size every five seconds, and only with free memory. It shrinks under pressure.
- **A paused viewer keeps one block.** If paused viewers hold all stream memory and another one waits,
  TGDrive ends the answer that has read nothing for the longest time, at least 60 seconds. The player
  then asks for the rest.

In the API, `cache.scratch` is the stream memory. Its `fill_reserved_bytes` is contained in `bytes`: do
not add them.

<a name="prepare-a-file-before-sharing"></a>

**Preload file** starts only if the whole file fits into the memory or the disk cache. It ends as **Fully
cached** when all blocks are there and checked. **Poster cached** means only the picture. Look again before
a planned evening: a full cache, a restart or the retention time can remove blocks.

## Automatic read-ahead

| | Inside an answer | Beyond the answer |
| --- | --- | --- |
| For | Every download and preview | Only the original of audio and video, while it plays |
| How far | Up to 160 blocks for a download, 64 for playback and previews | 8 seconds of playback, or 16 if Telegram is slower than the video. 1–128 MiB, and at most a quarter of the cache |
| Starts | At once with two blocks, more if the viewer is fast | After about 4 seconds of playback (1–4 MiB; 4 MiB if the length is unknown) |
| Turn off | Not possible | **Preload during playback** |

- A paused or slow viewer gives its read-ahead back.
- The next part is fetched when the viewer is halfway through the last one. After a start, the same file
  waits 30 seconds.
- A jump, a closed player or an aborted answer stops the work ahead. Up to 5 seconds without a request
  are fine, because players ask in pieces.
- Reading information or repeating a request never starts a preload of the whole file.
- Work ahead and manual preloads [share their jobs](#sizes-for-your-server).

**How a cold block arrives.** These numbers are in `telegram/clients.py`, `telegram/client_pool.py` and
`media/stream_pipeline.py`:

| Step | Rule |
| --- | --- |
| Which account | The fastest one with the least load in the last minute. Idle ones without a measurement get work too. A normal download uses several bots |
| One request | 512 KiB; the two halves of a block together, or one after the other on a slow line |
| No progress | After 5 seconds the block goes to another account. On a slow line, up to a minute |
| Quick help | Four times a second, TGDrive looks at a needed block that is late. If another account is three times faster, it takes over after half a second or more, up to three times for each block. After a quiet minute no speed is known: then after 1.5 seconds |
| A slow account | While it is three times slower than most others, it gets one block at a time |
| A slow connection | It is replaced if it needs twice as long for a part as the best quarter of the others, or sends nothing while they deliver. The next try is after 2 seconds, then 4, 8 and so on, up to 10 minutes |
| Tries | Three for each block. A block that is too short is never kept |
| Information about a file | 8 seconds. Quick help works here too |

- **Why one account is suddenly slow:** mostly it is not the account but the way of its connection to Telegram. On
  one test server, connections of the same account to the same address had 1, 20 or 55 Mbps, because some ways lose
  packets. A new connection takes another way. After a few tries, most accounts have a good one and keep it.
  Connections are compared only if they lead to the same data center of Telegram.
- **On a slow line, nothing is replaced for its speed:** the best connections must reach 17 Mbps. With one account
  there is nobody to compare with, so its connection stays too.
- Two viewers of the same block cause one request. If one leaves, the other still gets it.
- **The right to read is checked before the cache,** and again for later blocks
  ([how](architecture.md#media-and-performance)). What was sent can't be taken back.

## Shared-download load and queues

A warm block needs no Telegram account, only the server's line and CPU. A cold one waits in this order:

1. The current and next block of an open preview or video. After eight of these, a normal download gets a
   turn.
2. Blocks that a download needs now. An upload that waited 5 seconds takes turns with them.
3. Read-ahead inside an answer.
4. Preloads and work ahead of playback.

- **Turns are for each session and file, or link and file.** Many parallel ranges of one download get no
  extra turns. All visitors of one link count as one, so this is no limit for each person.
- Work that runs is never stopped for something more important.
- **Uploads can block downloads:** each account does three things at once
  (`TELEGRAM_MEDIA_PER_BOT`), and one of them can be an upload. If you raise `TELEGRAM_UPLOADS_PER_BOT` to
  that number, downloads wait until a part is sent.
- A queue position counts blocks, not people. A time is shown only if there are enough measurements. The
  queue is lost with a restart.
- A full queue refuses work with `503`. Respect `Retry-After`.

Previews, archives and imports share background places. The governor adds places while the CPU, memory,
disk and Telegram have room, and lets running work finish when they don't.

## URL import intake

The file goes to the server first, then to Telegram. **An unfinished URL import does not survive a
restart.** The browser can close.

**Several connections.** A file from 16 MiB is loaded with two connections, then four, then eight, while
that makes it faster. TGDrive tries again about every 45 seconds. This needs a known size and a version of
the file: a strong `ETag`, or a `Last-Modified` at least a minute old together with
`Accept-Ranges: bytes`. Otherwise, and in **Compatibility Mode**, one connection is used. Bytes of two
versions are never mixed.

| Problem | What TGDrive does |
| --- | --- |
| A connection breaks | Asks again for its part. The others go on |
| The source refuses a connection (HTTP 429, 503) | Goes on with fewer, and tries one more every two minutes |
| The final address has expired | Follows your link again. It goes on only with the same address and version |
| The file changed, or ranges do not work | Starts again once with one connection |
| No connection is left: network errors, timeouts, HTTP 408, 429, 500, 502, 503, 504 | Four tries, with waits of 2, 4 and 8 seconds or longer if `Retry-After` says so. 1 MiB of new data starts the count again |
| No new byte for `REMOTE_READ_TIMEOUT` (120 seconds) | Counts as a broken connection |
| Bad certificate, forbidden address, another HTTP error, too large, disk error | Fails at once |

While it waits, it gives its place to another import. It keeps the received bytes if the source names its
version and the wait is at most 10 minutes. There is **no overall time limit**.

**More imports than places.** The number of imports at full speed is **Concurrent transfers**. Up to 8
more are open and load slowly, with 64 KiB/s: **Queued · receiving slowly**. The rest shows **Waiting for a
source connection**. Slow loading keeps many links alive, but not one that expires at a fixed time, so
send such links when there is a free place.

| Import | Disk space that it claims |
| --- | --- |
| At full speed, size known | All of it at the start. If that does not fit, it stays slow and another import can run |
| Size unknown | 256 MiB at a time, or 32 MiB if that does not fit |
| Slow | 32 MiB at a time |

If all imports with space wait for more, one of unknown size fails after 10 minutes, so that the others can
go on.

A file is named after your link if a redirect ends in a name without an extension. If the source packs the
file with gzip for the way, TGDrive unpacks it; a file that is a gzip itself stays as it is. Imports send
the name TGDrive and its version, and no cookies.

## File transfer speed limits

**Upload from server** covers all file bytes that leave the server: to Telegram and to viewers. **Download
to server** covers all that arrive: from devices, URLs and Telegram. So one browser upload counts in both,
one after the other. Files that Telegram copies itself count in none.

- One limit is shared by all files and accounts.
- **Your real traffic is higher.** Protocol data, repeated packets, MongoDB, page requests and other
  programs are not counted.
- **Torrents can get only half of the limit,** even when nothing else runs: each torrent program and the
  rest of TGDrive have fixed shares. With no limit, there are no shares.
- **Do not set very low limits.** TGDrive sends pieces of 512 KiB. With 1 KiB/s, the first one starts after
  about 512 seconds.

<a name="device-upload-receipts"></a>
<a name="browser-progress-and-health-checks"></a>

## Device uploads and the open page

A browser sends chunks of 8 MiB, and the next one while the server saves the last one. A chunk counts only
after it is on disk and in the checksum. More bots do not make this part faster.
[All steps](architecture.md#transfer-pipeline)

How often an open page asks the server, counted from the last answer:

| Check | Work is running | Nothing to do | Nothing to do, hidden tab |
| --- | --- | --- | --- |
| Transfers | 1.5 seconds; 5 in a hidden tab | 30 seconds | 60 seconds |
| State of the server | 5 seconds | 30 seconds | 60 seconds |

- Coming back to the tab asks at once. Work that was started on another device can take one interval to
  appear.
- After two failed checks, the page shows **Reconnecting…** and keeps the files on screen. It tries again
  after 3 seconds, then after longer waits up to 60 seconds, and at once when the browser is online again.
- The numbers of a running upload change every 250 ms. This does not slow the upload.
- The browser remembers the last **20** lists of files, shows them at once and then asks the server. A
  pointer that rests on a folder for 100 ms loads it in advance. A change to your files, or signing out,
  forgets all of them.

<a name="remembered-folders"></a>
<a name="navigation-during-uploads"></a>

## Upload pipeline and smaller splits

| Limit | At the start | Setting |
| --- | --- | --- |
| Uploads at once for each bot | 1 | `TELEGRAM_UPLOADS_PER_BOT` |
| Uploads and downloads together for each account | 3 | `TELEGRAM_MEDIA_PER_BOT` |
| Pieces of 512 KiB on their way for one document | 4, up to 6 while it goes well. Two requests of the account stay free for reads | `TELEGRAM_UPLOAD_PIPELINE` |
| Requests at once for each account | 8 | `TELEGRAM_REQUEST_LIMIT` |
| Requests each second for each account | 48 | `TELEGRAM_PARTS_PER_SECOND` |
| Extra connections for documents above 10 MiB | Up to 2 for each account, closed after a minute | |
| Time between two messages in the channel | 1 second, then [it adapts](architecture.md#account-identity-and-selection) | |
| Reads that may wait for Telegram | [256–4,096](#sizes-for-your-server) | `TELEGRAM_MAX_QUEUE` |
| Largest document | 2000 MiB | `UPLOAD_SPLIT_MIB` |

These numbers protect your accounts; Telegram promises none of them. **If Telegram asks an account to wait,
TGDrive waits,** halves the speed and the requests of that account, and after every 32 good requests raises
them by half of the current value. Never change accounts to get around a wait.

<a name="automatic-parts"></a>

**Large files go through several bots.** One bot sends much slower than a server can. With a split size of
2000 MiB, TGDrive divides a file from 256 MiB into two to four parts of at least 128 MiB, one for each healthy
storage account. [Measured with 1 to 11 bots](speed.md#more-bots)

With one account, a file stays whole. More parts did not help. Three runs each with 1 GiB, 11 bots and 4 CPUs:

| Parts | To Telegram | First download |
| --- | --- | --- |
| 4 | 18 to 19 s | 380 to 465 Mbps |
| 6 | 23 to 27 s | 232 to 329 Mbps |
| 8 | 20 to 22 s | 326 to 342 Mbps |

Each part is a message, and messages go out up to a second apart, so many parts wait for their turn. One of
these bots lives in another Telegram data center and sends at half the speed; six and eight parts always
needed it.

- **A smaller split size turns this off** and makes more messages, records and retries. Uploads that already
  started keep their parts.
- Premium accounts are used first when they are ready, and bots when they are busy. The largest document is
  the same. [Telegram's rules](https://core.telegram.org/api/files); TGDrive has not measured the gain.
- A part that was sent keeps its account when it is tried again.

## Archive work

Creating a ZIP does not compress, to save CPU. Extracting needs disk space for the archive and its files, and
then uploads them. Archive and PDF jobs have [their own places](#sizes-for-your-server), so they do not hold
up uploads. A single compressed file does not say how large it gets, so its space grows by 8 MiB at a time.
Limits on memory, time and size also refuse some valid archives that need very much memory.
[Exact limits](api.md#archive-jobs)

<a name="fonts"></a>

## Video controls and startup

TGDrive has its own player (Movi) that decodes with WebCodecs or WebAssembly. **A file that plays in the
browser itself does not have to play smoothly here,** and the other way round.
[What to do when a video does not start](guides/files.md#video-wont-start-or-keeps-buffering)

**Start.** The player, the Poster and the first 1 MiB of the video load at the same time. If that first piece
does not come within 5 seconds, the player asks again by itself. The video never waits for the Poster.

**Waiting.** The message names the phase and shows received bytes and speed. The bytes include repeated reads,
so they are not a percentage. **Retry** appears after an error, or after 15 seconds without new bytes or
pictures (60 seconds in one phase).

**The picture is stuck.** TGDrive looks after 1.25 seconds, or after the normal time between two pictures if
that is longer. Then it holds the sound until both can go on together. A desktop tab in the background keeps
playing sound; a phone pauses, unless picture-in-picture is open.

**The picture is behind the sound** by more than half a second for two seconds, at normal speed:

1. The picture jumps to the sound.
2. If it happens again within 30 seconds of steady playback, both stop until they line up.
3. After that, TGDrive says that the device can't play this video smoothly. For HEVC from 1080p without
   hardware decoding, it says so at once.

**No decoder for the sound:** the video plays without it, and a notice names the codec. Another track starts
sound and picture together again.

### Seek and chapter previews

The pictures on the seek bar and the chapter cards come from the **Storyboard**: one JPEG of at most 1 MiB with
up to 100 small pictures, made at the upload. So pointing at the bar loads and decodes no video. The browser
asks for it once, after the start or when somebody first points at the bar, and needs about 14 MB of memory for
it.

Without a Storyboard there is only the time and the chapter title: videos under 15 seconds, a failed picture, or
files that need a [regeneration](thumbnails.md#rebuild-existing-thumbnails).

### Browser playback buffer

The player loads **90 seconds ahead at the average rate of the file**, as far as memory allows. This is memory
of the browser, not the server's cache. It stops loading when the buffer is full and goes on below 75 %.

| `navigator.deviceMemory` | Most compressed bytes in memory |
| --- | --- |
| 1 GiB | 64 MiB |
| 2 GiB | 128 MiB |
| 4 GiB | 256 MiB |
| 8 GiB or more | 512 MiB |
| Unknown | 128 MiB |

- It starts with at most 32 MiB and grows. If the browser refuses more memory, it keeps what works.
- **A video with a very high rate gets less than 90 seconds** on a small device. A video up to two minutes can
  load completely.
- Decoded pictures have their own limit: 64 MiB on phones and small devices, 128 MiB elsewhere. Decoder, graphics
  and sound need more on top.
- While paused, the player decodes only 5 seconds of sound and 60 pictures ahead (at most 16 MiB), and goes on
  loading bytes.
- **A jump** inside the loaded part uses it. A jump outside ends the old request first. If the first byte of a
  small search request takes more than 6 seconds, or nothing comes for 15 seconds, the player uses a normal
  request.
- After a lost connection it asks for the missing bytes. After HTTP 429 or 503 it waits as long as
  `Retry-After` says.
- The grey part of the seek bar is an estimate of the loaded bytes. It does not mean that they are decoded.

<a name="delivery-edge-cases"></a>
<a name="distant-video-seeks"></a>
<a name="browser-transport-with-a-full-cache"></a>

### Diagnosing playback waits

**Playback Diagnostics** and **Copy Report** say what the player waited for: the connection of the browser, a
queue at Telegram, an HTTP error, missing video data, the decoder, or the browser's drawing. A report has the
times of the start, the last two waits, the state of the buffer at the last wait, how far the picture was
behind, and if the video is decoded in software. It contains no file names.

- **Slow although the file is fully cached?** Then it is not Telegram. Browsers may use HTTP/3 where `curl` does
  not; TGDrive turns the offer off, but a proxy can add it again.
  [Check the proxy](operations.md#http-delivery-and-proxy-configuration)
- **Many small pictures at once:** the file grid asks for six at a time, and the server loads 4–32 from Telegram,
  two for each CPU core. A picture that has not changed is answered with `304`.
