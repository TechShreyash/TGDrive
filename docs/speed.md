# How fast is TGDrive, and what makes it faster

[Docs home](README.md) · [Find out why your TGDrive is slow](performance-tuning.md) · [Choose a server](hosting.md#choose-a-server-size) · [Raw results and method](benchmarks/README.md)

Measured with TGDrive limited to **4 CPU and 8 GB** on a rented cloud server, with **11 bots** and
MongoDB on the same server. Telegram's data center was 55 ms away. The version was v2.3 shortly before
its release (end of December 2026).

<!-- headline:start -->

| What | Measured |
| --- | --- |
| 100 people click around in a small drive. 95 % of the answers come within | 48 ms |
| People who watch the same popular video at 6 Mbps, almost without a stop | 200 |
| From Telegram, one file of 1 GiB | 483 Mbps |
| From the server to Telegram, one file of 1 GiB | 472 Mbps |
| Jump to a part of a video that is still in Telegram | 121 ms |
| Open a folder with 200,000 of the 1,000,000 items in a drive | 130 ms |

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
[Is it stable](#is-it-stable) ·
[Measure your own drive](#measure-your-own-drive)

## What to change for more speed

<!-- gains:start -->

| I want… | Do this | Measured |
| --- | --- | --- |
| One large file to go up faster | [Four bots](#more-bots) instead of one | 144 → 452 Mbps (3.1 times) |
| Files to come down faster the first time | [Four bots](#more-bots) instead of one | 146 → 442 Mbps (3 times) |
| Many small files to go up faster | [Eight bots](#more-bots) instead of one | 18 → 123 files a minute (6.8 times) |
| Clicks that react faster | [MongoDB on the same server](#a-close-database) instead of 40 ms away | 107 → 12.5 ms (8.6 times) |
| A video that jumps at once | [Preload it](#the-cache) into the cache | 121 → 2.6 ms (47 times) |
| More viewers of one popular video | [Two CPU cores](#a-better-server) instead of one | 80 → 200 viewers (2.5 times) |
| More viewers of videos that nobody opened before | [Eleven bots](#more-bots) instead of four | 20 → 40 viewers (2 times) |
| Quick clicks while others download | [Limit the transfers](#the-servers-connection) to 80 % of the line | 129 → 108 ms (1.2 times) |

<!-- gains:end -->

Not sure what slows down your drive? The
[speed check](performance-tuning.md#run-a-speed-check) names it.

## A better server

<!-- server:start -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/charts/server-dark.svg">
  <img src="benchmarks/charts/server-light.svg" width="600" alt="Viewers of one popular video (6 Mbps each, at most 1 stop for 100 people, more is better). 1 CPU, 512 MB: 80; 1 CPU, 1 GB: 80; 2 CPU, 4 GB: 200; 4 CPU, 8 GB: 200; 8 CPU, 12 GB: 200; 12 CPU, 16 GB: 200. Downloading a cached file of 1 GiB (Mbps, more is better). 1 CPU, 512 MB: 574; 1 CPU, 1 GB: 783; 2 CPU, 4 GB: 1,421; 4 CPU, 8 GB: 4,551; 8 CPU, 12 GB: 4,269; 12 CPU, 16 GB: 3,954. Pages for 600 people who browse at once (pages each second, more is better). 1 CPU, 512 MB: 383; 1 CPU, 1 GB: 398; 2 CPU, 4 GB: 328; 4 CPU, 8 GB: 360; 8 CPU, 12 GB: 331; 12 CPU, 16 GB: 335.">
</picture>

| TGDrive may use | Viewers, cached video | Cached download Mbps | Download from Telegram Mbps | Upload to Telegram Mbps | 100 people browse ms | Most pages each second |
| --- | --- | --- | --- | --- | --- | --- |
| 1 CPU, 512 MB | 80 | 574 | 396 | 443 | 52 | 383 |
| 1 CPU, 1 GB | 80 | 783 | 405 | 443 | 38 | 398 |
| 2 CPU, 4 GB | 200 | 1,421 | 488 | 475 | 59 | 328 |
| 4 CPU, 8 GB | 200 | 4,551 | 483 | 472 | 48 | 360 |
| 8 CPU, 12 GB | 200 | 4,269 | 458 | 480 | 47 | 331 |
| 12 CPU, 16 GB | 200 | 3,954 | 425 | 472 | 47 | 335 |

<!-- server:end -->

**The number of viewers is not a promise.** It is for one cached video of 6 Mbps and a line that never
fills up. A better quality, [a slower line](#the-servers-connection) or a video that is
[not cached](#the-cache) means fewer people.

**What gets better:** how many people can watch the same video, and how fast files leave the cache.
The big step at 8 GB comes from memory: from there on, TGDrive's memory cache holds the whole test
file. Below that, the file comes from the disk.

**Where it stops:** at 4 CPU. TGDrive is one program, and one core does most of the work for web
pages. That core was full at 330 to 400 pages a second on every size.

**A larger server is never slower.** In the columns about Telegram, clicks and pages, some larger sizes
have a worse number than a smaller one. That is chance: one size differed as much from one run to the
next. With 12 CPU, the three downloads from Telegram ran at 390, 448 and 437 Mbps.

**What to do:** for one person or a family, the smallest server is enough. Take 4 CPU and 8 GB for
hundreds of viewers. These sizes are for TGDrive alone: MongoDB had its own 2 GB.

## More bots

<!-- bots:start -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/charts/bots-dark.svg">
  <img src="benchmarks/charts/bots-light.svg" width="600" alt="One file of 1 GiB (Mbps, more is better). 1 bot: Upload to Telegram 144, Download from Telegram 146; 2 bots: Upload to Telegram 241, Download from Telegram 272; 4 bots: Upload to Telegram 452, Download from Telegram 442; 8 bots: Upload to Telegram 475, Download from Telegram 472; 11 bots: Upload to Telegram 472, Download from Telegram 483. 8 files of 128 MiB at once (Mbps for all together, more is better). 1 bot: Upload to Telegram 126, Download from Telegram 142; 2 bots: Upload to Telegram 214, Download from Telegram 221; 4 bots: Upload to Telegram 327, Download from Telegram 317; 8 bots: Upload to Telegram 342, Download from Telegram 299; 11 bots: Upload to Telegram 404, Download from Telegram 390.">
</picture>

| Bots | 1 GiB up Mbps | 1 GiB down Mbps | 8 files up Mbps | 8 files down Mbps | Viewers, nothing cached | Jump in a video ms | Small files each minute |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 bot | 144 | 146 | 126 | 142 | fewer than 10 | 116 | 18 |
| 2 bots | 241 | 272 | 214 | 221 | fewer than 10 | 124 | 34 |
| 4 bots | 452 | 442 | 327 | 317 | 20 | 114 | 65 |
| 8 bots | 475 | 472 | 342 | 299 | 20 | 118 | 123 |
| 11 bots | 472 | 483 | 404 | 390 | 40 | 121 | 124 |

<!-- bots:end -->

**What gets better:** everything that goes to or comes from Telegram. Two bots are almost twice as
fast as one, four are three times as fast.

**Where it stops:** at four bots for one large file, because TGDrive divides it into
[up to four parts](guides/upload.md#upload-a-large-file). Small files gain up to eight bots,
because Telegram allows each bot only about 20 messages a minute. A jump in a video takes two trips
to Telegram, so it does not get faster. With 2 bots, two of three runs handled 20 uncached viewers
without a stop; one run had 10 stops at 10 viewers, so the table shows fewer than 10.

**Does it last?** Yes. After almost three minutes of transfers without a pause, 11 bots still sent
459 Mbps and received 397 Mbps. That is more than eight files at once in the table, where the start and
the end of each group count too.

**What to do:** [add three more bots](setup.md#additional-bots-and-premium-accounts). Add up to eight
if you upload thousands of small files.

## A close database

<!-- database:start -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/charts/database-dark.svg">
  <img src="benchmarks/charts/database-light.svg" width="600" alt="Open a folder (ms, 95 % are at least this fast, less is better). Same server: First time 12.5, Opened before 2.3; 10 ms away: First time 38, Opened before 2.5; 40 ms away: First time 107, Opened before 2.5; 100 ms away: First time 232, Opened before 2.2. Rename a folder (ms, 95 % are at least this fast, less is better). Same server: 12.7; 10 ms away: 71; 40 ms away: 219; 100 ms away: 520.">
</picture>

| MongoDB | Open a folder, first time ms | Open it again ms | Search ms | Rename ms | To the Trash ms | 100 people browse ms |
| --- | --- | --- | --- | --- | --- | --- |
| Same server | 12.5 | 2.3 | 6.1 | 12.7 | 14.2 | 58 |
| 10 ms away | 38 | 2.5 | 21 | 71 | 80 | 51 |
| 40 ms away | 107 | 2.5 | 59 | 219 | 261 | 76 |
| 100 ms away | 232 | 2.2 | 121 | 520 | 622 | 132 |

<!-- database:end -->

**What gets better:** every click that needs the database. Opening a folder for the first time needs
two to three trips to MongoDB, a rename about five, and moving something to the Trash about six.

**What stays fast anyway:** a folder that somebody opened before. TGDrive answers from memory until
something in the drive changes. File speeds do not depend on the database, but with 100 ms to it,
small files went up more slowly: 96 instead of 124 a minute.

**What to do:** run [MongoDB on the same server](setup-server.md#mongodb-on-the-same-server), or choose the
Atlas region nearest to it.

## The cache

<!-- cache:start -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/charts/cache-dark.svg">
  <img src="benchmarks/charts/cache-light.svg" width="600" alt="Download a file of 1 GiB (Mbps, more is better). From Telegram: 483; From the cache: 4,551. Jump to another place in a video (ms until the first byte, half are at least this fast). From Telegram: 121; From the cache: 2.6.">
</picture>

| The file comes | Download Mbps | Jump ms | Viewers at 6 Mbps |
| --- | --- | --- | --- |
| From Telegram | 483 | 121 | 40 |
| From the cache | 4,551 | 2.6 | 200 |

<!-- cache:end -->

TGDrive keeps files that somebody opened on the server. The first viewer waits for Telegram, the next
ones do not. More than 5,000 Mbps is what the server can do inside itself: your connection will be
the limit long before.

**What to do:** [preload](guides/transfers.md#preload-a-file-for-smoother-playback-and-downloads) a
video before you share it with many people.

## The server's connection

<!-- connection:start -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/charts/connection-dark.svg">
  <img src="benchmarks/charts/connection-light.svg" width="600" alt="Viewers of one cached video (6 Mbps each, at most 1 stop for 100 people, more is better). 100 Mbps: 5; 500 Mbps: 40; No limit: 200. 25 people browse, line of 100 Mbps (ms until 95 % of the answers are there, less is better). No downloads: 81; Downloads: 129; Limited to 80 %: 108.">
</picture>

| Line of the server | Viewers, cached video | 25 people browse ms | The same during 4 downloads ms | With a limit of 80 % ms |
| --- | --- | --- | --- | --- |
| 100 Mbps | 5 | 81 | 129 | 108 |
| 500 Mbps | 40 | 35 | 67 | 36 |

<!-- connection:end -->

**More viewers need a faster line, not more CPU.** On a line of 500 Mbps, 40 people could watch and 60
could not. Plan about 12 Mbps for each viewer of a video with 6 Mbps, because players load ahead.

**Four downloads can make some clicks very slow.** On a line of 100 Mbps, one click in a hundred took more
than two seconds. With the limit it was about 0.2 seconds.

**What to do:** set **Upload from server** to about
[80 % of your line](performance-tuning.md#leave-network-headroom). The price: a single download runs at
69 instead of 95 Mbps.

## A larger drive

<!-- drive:start -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="benchmarks/charts/drive-dark.svg">
  <img src="benchmarks/charts/drive-light.svg" width="600" alt="Open the largest folder, first time (ms, 95 % are at least this fast, less is better). 1,000 items: 13.4; 100,000 items: 30; 1,000,000 items: 130. Search for a common word (ms, 95 % are at least this fast, less is better). 1,000 items: 8.4; 100,000 items: 53; 1,000,000 items: 74. 100 people browse at once (ms, 95 % are at least this fast, less is better). 1,000 items: 8.3; 100,000 items: 92; 1,000,000 items: 313.">
</picture>

| Drive | Open the largest folder, first time ms | Open it again ms | Search, common word ms | Search, no match ms | Rename ms | 100 people browse ms | Memory of TGDrive MiB |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1,000 items | 13.4 | 1.9 | 8.4 | 2.3 | 10.1 | 8.3 | 112 |
| 100,000 items | 30 | 2.3 | 53 | 2.8 | 11.3 | 92 | 112 |
| 1,000,000 items | 130 | 2.3 | 74 | 3.1 | 12.2 | 313 | 112 |

<!-- drive:end -->

The largest folder held a fifth of all items: 200,000 in the drive with a million.

**What stays fast:** renaming, moving to the Trash, the page with recent files, and a folder that somebody
opened before. The largest folder opens in about a tenth of a second the first time.

**What gets slower:** many people at once. In a drive with a million items, 100 people opened folders and
searched for single letters: on average, 95 % of the answers came within a third of a second, and 99 % within
0.7 seconds.

**What to do:** nothing for one person or a family. MongoDB used about 800 MB of memory with a million
items.

## What does not help

- **More CPU for uploads and downloads from Telegram.** One core sent 443 Mbps, twelve sent 472.
- **More than four bots for one large file,** or for people who watch videos from Telegram.
- **A higher number of concurrent transfers for large files.** It is the number of uploads that the server
  receives together. How many files go to Telegram at once depends on the bots: each sends one document at a time.
- **More bots for files that are cached.** Telegram has nothing to do there.
- **A stronger server for 1,000 people who all browse at the same moment.** The slowest 5 % of their
  clicks took three to four seconds on every size. With 100 people it was less than 0.1 seconds.

## Which setup for whom

| You are… | TGDrive gets | Bots | That is enough for |
| --- | --- | --- | --- |
| One person | 1 CPU, 512 MB | 1 | 1 GiB to Telegram in about a minute, and 18 small files a minute |
| A family or a team | 1 CPU, 1 GB | 4 | 1 GiB to Telegram in 20 seconds, and 20 people who watch different parts of a video for the first time |
| Sharing videos with many people | 4 CPU, 8 GB | 4 to 8 | 200 viewers of a cached video (up to 300 close to the limit), if your line can carry them: 40 need 500 Mbps |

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
- **300 viewers are close to the limit.** We let 300 people watch for ten minutes, three times. Two times
  nobody had a stop. Once there were 246 short stops, 0.6 seconds each on average. Plan with 200 if it must be smooth.

## Is it stable

| Test | Result |
| --- | --- |
| 100 people click around for ten minutes, three times | No error in 295,059 answers, and 95 % came within 43 ms |
| TGDrive stops while 100 uploads are running, six times | Each of the 600 files arrived exactly once |
| Every large file, compared after its download | No difference |
| The whole measurement, 73 starts on six server sizes | TGDrive never ran out of memory, also not with 512 MB |

## Measure your own drive

- **What is slow?** Run a [speed check](performance-tuning.md#run-a-speed-check). It is safe on the
  drive that you use every day.
- **The same tests as here:** use the [benchmark](benchmarks/README.md#repeat-the-measurement), but only
  on a separate test drive.
