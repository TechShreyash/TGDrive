# How fast is TGDrive, and what makes it faster

[Docs home](README.md) · [Find out why your TGDrive is slow](performance-tuning.md) · [Choose a server](hosting.md#choose-a-server-size) · [Raw results and method](benchmarks/README.md)

Measured with TGDrive limited to **4 CPU and 8 GB** on a rented cloud server, with **11 bots** and
MongoDB on the same server. Telegram's data center was 55 ms away. The version was v2.3 shortly before
its release (revision `7e88039b`, December 2026).

<!-- headline:start -->

| What | Measured |
| --- | --- |
| 100 people click around in a small drive. 95 % of the answers come within | 28 ms |
| People who watch the same popular video at 6 Mbps, almost without a stop | 300 |
| From Telegram, one file of 1 GiB | 495 Mbps |
| From the server to Telegram, one file of 1 GiB | 472 Mbps |
| Jump to a part of a video that is still in Telegram | 119 ms |
| Open a folder with 200,000 of the 1,000,000 items in a drive | 160 ms |

<!-- headline:end -->

**These speeds are what TGDrive itself can do.** They were measured inside the server, without the
internet between the server and a person. Your download can't be faster than the slowest part of the
way: Telegram → server → your connection. On a line of 100 Mbps, you get at most 100 Mbps, also for a
file in the cache.

Three things that surprise most people:

- **A larger server does not send files to Telegram faster.** One core was as fast as twelve.
  [More bots](#more-bots) make the difference.
- **Four bots are enough for one large file.** More bots help only with many small files.
- **More than 4 CPU and 8 GB changed nothing** in these tests. [Why](#a-better-server)

**On this page:** [What to change for more speed](#what-to-change-for-more-speed) ·
[A better server](#a-better-server) · [More bots](#more-bots) ·
[A close database](#a-close-database) · [The cache](#the-cache) ·
[The server's connection](#the-servers-connection) · [A larger drive](#a-larger-drive) ·
[What does not help](#what-does-not-help) · [Which setup for whom](#which-setup-for-whom) ·
[Version 2.2 and 2.3](#version-22-and-23) · [Limits of these numbers](#limits-of-these-numbers) ·
[Measure your own drive](#measure-your-own-drive)

## What to change for more speed

<!-- gains:start -->

| I want… | Do this | Measured |
| --- | --- | --- |
| One large file to go up faster | [Four bots](#more-bots) instead of one | 135 → 425 Mbps (3.2 times) |
| Files to come down faster the first time | [Four bots](#more-bots) instead of one | 144 → 461 Mbps (3.2 times) |
| Many small files to go up faster | [Eight bots](#more-bots) instead of one | 19 → 125 files a minute (6.6 times) |
| Clicks that react faster | [MongoDB on the same server](#a-close-database) instead of 40 ms away | 105 → 10.7 ms (9.8 times) |
| A video that jumps at once | [Preload it](#the-cache) into the cache | 119 → 2.4 ms (50 times) |
| More viewers of one popular video | [Two CPU cores](#a-better-server) instead of one | 120 → 200 viewers (1.7 times) |
| More viewers of videos that nobody opened before | [Four bots](#more-bots) instead of one | 10 → 40 viewers (4 times) |
| Quick clicks while others download | [Limit the transfers](#the-servers-connection) to 80 % of the line | 906 → 75 ms (12.1 times) |

<!-- gains:end -->

Not sure what slows down your drive? The
[speed check](performance-tuning.md#run-a-speed-check) names it.

## A better server

<!-- server:start -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/charts/server-dark.svg">
  <img src="benchmarks/charts/server-light.svg" width="600" alt="Viewers of one popular video (6 Mbps each, at most 1 stop for 100 people, more is better). 1 CPU, 512 MB: 120; 1 CPU, 1 GB: 120; 2 CPU, 4 GB: 200; 4 CPU, 8 GB: 300; 8 CPU, 12 GB: 300; 12 CPU, 16 GB: 300. Downloading a cached file of 1 GiB (Mbps, more is better). 1 CPU, 512 MB: 585; 1 CPU, 1 GB: 1,006; 2 CPU, 4 GB: 1,537; 4 CPU, 8 GB: 5,223; 8 CPU, 12 GB: 5,229; 12 CPU, 16 GB: 5,109. Pages for 600 people who browse at once (pages each second, more is better). 1 CPU, 512 MB: 457; 1 CPU, 1 GB: 476; 2 CPU, 4 GB: 432; 4 CPU, 8 GB: 420; 8 CPU, 12 GB: 421; 12 CPU, 16 GB: 425.">
</picture>

| TGDrive may use | Viewers, cached video | Cached download Mbps | Download from Telegram Mbps | Upload to Telegram Mbps | 100 people browse ms | Most pages each second |
| --- | --- | --- | --- | --- | --- | --- |
| 1 CPU, 512 MB | 120 | 585 | 368 | 438 | 34 | 457 |
| 1 CPU, 1 GB | 120 | 1,006 | 394 | 434 | 27 | 476 |
| 2 CPU, 4 GB | 200 | 1,537 | 306 | 447 | 27 | 432 |
| 4 CPU, 8 GB | 300 | 5,223 | 495 | 472 | 28 | 420 |
| 8 CPU, 12 GB | 300 | 5,229 | 427 | 438 | 23 | 421 |
| 12 CPU, 16 GB | 300 | 5,109 | 477 | 436 | 24 | 425 |

<!-- server:end -->

**The number of viewers is not a promise.** It is for one cached video of 6 Mbps and a line that never
fills up. A better quality, [a slower line](#the-servers-connection) or a video that is
[not cached](#the-cache) means fewer people.

**What gets better:** how many people can watch the same video, and how fast files leave the cache.
The big step at 8 GB comes from memory: from there on, TGDrive's memory cache holds the whole test
file. Below that, the file comes from the disk.

**Where it stops:** at 4 CPU. TGDrive is one program, and one core does most of the work for web
pages. That core was full at 420 to 480 pages a second on every size.

**A larger server is never slower.** In the columns about Telegram, clicks and pages, some larger sizes
have a worse number than a smaller one. That is chance: one size differed as much from one run to the
next. With 8 CPU, the three downloads from Telegram ran at 479, 423 and 380 Mbps.

**What to do:** for one person or a family, the smallest server is enough. Take 4 CPU and 8 GB for
hundreds of viewers. These sizes are for TGDrive alone: MongoDB had its own 2 GB.

## More bots

<!-- bots:start -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/charts/bots-dark.svg">
  <img src="benchmarks/charts/bots-light.svg" width="600" alt="One file of 1 GiB (Mbps, more is better). 1 bot: Upload to Telegram 135, Download from Telegram 144; 2 bots: Upload to Telegram 248, Download from Telegram 268; 4 bots: Upload to Telegram 425, Download from Telegram 461; 8 bots: Upload to Telegram 441, Download from Telegram 480; 11 bots: Upload to Telegram 472, Download from Telegram 495. 8 files of 128 MiB at once (Mbps for all together, more is better). 1 bot: Upload to Telegram 131, Download from Telegram 139; 2 bots: Upload to Telegram 216, Download from Telegram 283; 4 bots: Upload to Telegram 300, Download from Telegram 372; 8 bots: Upload to Telegram 245, Download from Telegram 328; 11 bots: Upload to Telegram 321, Download from Telegram 346.">
</picture>

| Bots | 1 GiB up Mbps | 1 GiB down Mbps | 8 files up Mbps | 8 files down Mbps | Viewers, nothing cached | Jump in a video ms | Small files each minute |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 bot | 135 | 144 | 131 | 139 | 10 | 127 | 19 |
| 2 bots | 248 | 268 | 216 | 283 | 20 | 118 | 37 |
| 4 bots | 425 | 461 | 300 | 372 | 40 | 112 | 61 |
| 8 bots | 441 | 480 | 245 | 328 | 40 | 115 | 125 |
| 11 bots | 472 | 495 | 321 | 346 | 40 | 119 | 124 |

<!-- bots:end -->

**What gets better:** everything that goes to or comes from Telegram. Two bots are almost twice as
fast as one, four are three times as fast.

**Where it stops:** at four bots for one large file, because TGDrive divides it into
[up to four parts](guides/upload.md#upload-a-large-file). Small files gain up to eight bots,
because Telegram allows each bot only about 20 messages a minute. A jump in a video takes two trips
to Telegram, so it does not get faster.

**Does it last?** Yes. After almost three minutes of transfers without a pause, 11 bots still sent
600 Mbps and received 404 Mbps. That is more than eight files at once in the table, where the start and
the end of each group count too.

**What to do:** [add three more bots](setup.md#additional-bots-and-premium-accounts). Add up to eight
if you upload thousands of small files.

### Many files at once

**Concurrent transfers** is the number of uploads that the server receives together. It does not decide how
many files go to Telegram at once: that depends on the bots, and each bot sends one document at a time.

<!-- transfers:start -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/charts/transfers-dark.svg">
  <img src="benchmarks/charts/transfers-light.svg" width="600" alt="8 files of 128 MiB at once, 11 bots (Mbps to Telegram for all together, more is better). 4 (automatic): 321; 8: 212; 16: 218.">
</picture>

| Concurrent transfers | 8 files up Mbps | Small files each minute |
| --- | --- | --- |
| 4 (automatic) | 321 | 124 |
| 8 | 212 | 142 |
| 16 | 218 | 142 |

<!-- transfers:end -->

**This table does not compare the setting.** The runs with 8 and 16 were the first uploads after a start of
TGDrive, and the runs with 4 were not. After a start, that version sent one file at a time and
allowed one more every five seconds.

**Newer than the table:** since the version after revision `7e88039b`, TGDrive uses all bots at once from
the start. The first 8 files after a start took 25 seconds instead of 36 to 41: two runs with 334 and 347 Mbps, after
three with 208 to 240, on 29 December 2026. Leave the setting on automatic.

## A close database

<!-- database:start -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/charts/database-dark.svg">
  <img src="benchmarks/charts/database-light.svg" width="600" alt="Open a folder (ms, 95 % are at least this fast, less is better). Same server: First time 10.7, Opened before 2; 10 ms away: First time 37, Opened before 2.4; 40 ms away: First time 105, Opened before 2; 100 ms away: First time 260, Opened before 2.5. Rename a folder (ms, 95 % are at least this fast, less is better). Same server: 11.3; 10 ms away: 67; 40 ms away: 218; 100 ms away: 518.">
</picture>

| MongoDB | Open a folder, first time ms | Open it again ms | Search ms | Rename ms | To the Trash ms | 100 people browse ms |
| --- | --- | --- | --- | --- | --- | --- |
| Same server | 10.7 | 2 | 5.8 | 11.3 | 12.6 | 27 |
| 10 ms away | 37 | 2.4 | 21 | 67 | 79 | 32 |
| 40 ms away | 105 | 2 | 57 | 218 | 260 | 54 |
| 100 ms away | 260 | 2.5 | 144 | 518 | 620 | 124 |

<!-- database:end -->

**What gets better:** every click that needs the database. Opening a folder for the first time needs
two to three trips to MongoDB, a rename about five, and moving something to the Trash about six.

**What stays fast anyway:** a folder that somebody opened before. TGDrive answers from memory until
something in the drive changes. File speeds do not depend on the database, but with 100 ms to it,
small files went up more slowly: 95 instead of 124 a minute.

**What to do:** run [MongoDB on the same server](setup-server.md#mongodb-on-the-same-server), or choose the
Atlas region nearest to it.

## The cache

<!-- cache:start -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/charts/cache-dark.svg">
  <img src="benchmarks/charts/cache-light.svg" width="600" alt="Download a file of 1 GiB (Mbps, more is better). From Telegram: 495; From the cache: 5,223. Jump to another place in a video (ms until the first byte, half are at least this fast). From Telegram: 119; From the cache: 2.4.">
</picture>

| The file comes | Download Mbps | Jump ms | Viewers at 6 Mbps |
| --- | --- | --- | --- |
| From Telegram | 495 | 119 | 40 |
| From the cache | 5,223 | 2.4 | 300 |

<!-- cache:end -->

TGDrive keeps files that somebody opened on the server. The first viewer waits for Telegram, the next
ones do not. A speed of 5,223 Mbps is what the server can do inside itself: your connection will be
the limit long before.

**What to do:** [preload](guides/transfers.md#preload-a-file-for-smoother-playback-and-downloads) a
video before you share it with many people.

## The server's connection

<!-- connection:start -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/charts/connection-dark.svg">
  <img src="benchmarks/charts/connection-light.svg" width="600" alt="Viewers of one cached video (6 Mbps each, at most 1 stop for 100 people, more is better). 100 Mbps: 5; 500 Mbps: 40; No limit: 300. 25 people browse, line of 100 Mbps (ms until 95 % of the answers are there, less is better). No downloads: 69; Downloads: 906; Limited to 80 %: 75.">
</picture>

| Line of the server | Viewers, cached video | 25 people browse ms | The same during 4 downloads ms | With a limit of 80 % ms |
| --- | --- | --- | --- | --- |
| 100 Mbps | 5 | 69 | 906 | 75 |
| 500 Mbps | 40 | 31 | 43 | 30 |

<!-- connection:end -->

**More viewers need a faster line, not more CPU.** On a line of 500 Mbps, 40 people could watch and 60
could not. Plan about 12 Mbps for each viewer of a video with 6 Mbps, because players load ahead.

**Four downloads can make the whole drive feel slow.** On a line of 100 Mbps, clicks took almost a
second instead of 69 ms.

**What to do:** set **Upload from server** to about
[80 % of your line](performance-tuning.md#leave-network-headroom). Clicks are quick again. The price:
a single download runs at 70 instead of 95 Mbps. A line of 500 Mbps did not need the limit.

## A larger drive

<!-- drive:start -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/charts/drive-dark.svg">
  <img src="benchmarks/charts/drive-light.svg" width="600" alt="Open the largest folder, first time (ms, 95 % are at least this fast, less is better). 1,000 items: 15.1; 100,000 items: 36; 1,000,000 items: 160. Search for a common word (ms, 95 % are at least this fast, less is better). 1,000 items: 11; 100,000 items: 103; 1,000,000 items: 166. 100 people browse at once (ms, 95 % are at least this fast, less is better). 1,000 items: 10.7; 100,000 items: 335; 1,000,000 items: 1,046.">
</picture>

| Drive | Open the largest folder, first time ms | Open it again ms | Search, common word ms | Search, no match ms | Rename ms | 100 people browse ms | Memory of TGDrive MiB |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1,000 items | 15.1 | 2.6 | 11 | 3.6 | 15.3 | 10.7 | 114 |
| 100,000 items | 36 | 2.9 | 103 | 4.7 | 13.8 | 335 | 142 |
| 1,000,000 items | 160 | 2.5 | 166 | 4.7 | 15.7 | 1,046 | 330 |

<!-- drive:end -->

The largest folder held a fifth of all items: 200,000 in the drive with a million.

**What stays fast:** renaming, moving to the Trash, the page with recent files, and a folder that somebody
opened before. A large folder opens in a sixth of a second the first time.

**What gets slow:** many people at once. In a drive with a million items, 100 people opened folders and
searched for single letters. One answer in a hundred took more than ten seconds. One person alone does not
notice this.

**Newer than the table:** since the version after revision `7e88039b`, a search reads each folder above its
results once, and no longer once for each result. With 100 people right after a start, half of the searches took
0.2 seconds instead of 15, and 99 % of all answers came within 1.3 seconds instead of 15.8 (one run each,
29 December 2026). The folders of this test drive are nested 200 deep on average, which made the old way very
slow. In a drive with fewer levels, the difference is smaller.

**What to do:** nothing for one person or a family. MongoDB used about 800 MB of memory with a million
items.

## What does not help

- **More CPU for uploads and downloads from Telegram.** One core sent 438 Mbps, twelve sent 436.
- **More than four bots for one large file,** or for people who watch videos from Telegram.
- **More concurrent transfers for large files.** The bots [decide](#many-files-at-once).
- **More bots for files that are cached.** Telegram has nothing to do there.
- **A stronger server for 1,000 people who all browse at the same moment.** The slowest 5 % of their
  clicks took about 15 seconds on every size. With 100 people it was 34 ms or less. The 15 seconds were a
  mistake in TGDrive: it let new connections in too slowly. Since the version after revision `7e88039b` it is
  2.7 seconds, and everybody waits about equally long (one run, 29 December 2026).
- **More bots against a slow first byte.** In these measurements, the first download with 8 or 11 bots
  sometimes started after almost 3 seconds instead of half a second. One of the bots lives in another
  Telegram data center, and TGDrive waited while it connected. Now it asks a bot that is connected already.

## Which setup for whom

| You are… | TGDrive gets | Bots | That is enough for |
| --- | --- | --- | --- |
| One person | 1 CPU, 512 MB | 1 | 1 GiB to Telegram in about a minute, and 19 small files a minute |
| A family or a team | 1 CPU, 1 GB | 4 | 1 GiB to Telegram in 20 seconds, and 40 people who watch different parts of a video for the first time |
| Sharing videos with many people | 4 CPU, 8 GB | 4 to 8 | 300 viewers of a cached video, if your line can carry them: 40 need 500 Mbps |

The bots were tested with 4 CPU and 8 GB. With 11 bots, the smaller servers were about as fast.
Put MongoDB on the same server in all three cases, and add its memory: it had 2 GB here. How much disk
space you need is in [Choose a server size](hosting.md#choose-a-server-size).

## Version 2.2 and 2.3

This test ran on another, smaller server: 2 CPU, 2 GB, one bot, a drive of 1,054 items, one run each.
Do not compare it with the tables above.

| What | v2.2 | v2.3 |
| --- | --- | --- |
| Open a folder | 2.5 ms | 1.5 ms |
| Folder pages each second, 24 at once | 400 | 700 |
| Send a file of 1 GiB to Telegram | 76 Mbps | 129 Mbps |
| Download it the first time | 113 Mbps | 147 Mbps |
| Download it from the cache | 1,288 Mbps | 1,390 Mbps |
| Upload 60 small files | 184 s | 183 s |

Small files are not faster, because Telegram's limit of about 20 messages a minute for one bot decides.
Only v2.3 divides a large file between several bots.

## Limits of these numbers

- **Your speed will be different.** The way to Telegram matters most, and here it took 55 ms.
- **The people were a program** on the same server, so the way over the internet is missing. Only the
  part about [the server's connection](#the-servers-connection) includes a slow line.
- **MongoDB and the test program had four cores for themselves,** except with 12 CPU, where all shared.
- **All tables except [A larger drive](#a-larger-drive)** come from a small drive with about 100 items.
- **Small differences mean nothing.** Most numbers are the average of three runs, and Telegram's speed
  changes from hour to hour. [How each run was made](benchmarks/README.md#how-the-published-runs-were-made)
- **Nothing got lost.** The server was stopped twice while 100 uploads were running: each file arrived
  exactly once.

## Measure your own drive

- **What is slow?** Run a [speed check](performance-tuning.md#run-a-speed-check). It is safe on the
  drive that you use every day.
- **The same tests as here:** use the [benchmark](benchmarks/README.md#repeat-the-measurement), but only
  on a separate test drive.
