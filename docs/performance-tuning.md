# Find out why TGDrive is slow

[Docs home](README.md) · [Good to know](good-to-know.md#running-the-server) · [Configuration](configuration.md) · [How it works inside](performance.md)

Run a [speed check](#run-a-speed-check). It names the slowest part of your server and links
to the fix. These are the usual causes:

| What is slow | Usual cause |
| --- | --- |
| Every click, even when nothing is running | [The database is far away](#database-distance) |
| A file the first time, but not the second time | [Telegram is the limit](#bots-and-request-concurrency) |
| Many people watch the same file | The upload speed of your server. [Preload the file](#how-cache-helps) |
| Uploads wait for server space | [The disk is full, or your limit is too low](#diagnose-an-upload-space-wait) |
| Only one device or network | [That connection](#slow-connection-to-the-server) |
| Browsing, while large transfers run | [The transfers use the whole line](#leave-network-headroom) |

**On this page**

- [Run a speed check](#run-a-speed-check)
- [Find the slow step](#find-the-slow-step)
- [Read the Performance page](#read-the-performance-page)
- [Diagnose an upload space wait](#diagnose-an-upload-space-wait)
- [How cache helps](#how-cache-helps)
- [Leave network headroom](#leave-network-headroom)
- [Database distance](#database-distance)
- [Slow disk](#slow-disk)
- [Slow pages](#slow-pages)
- [Slow connection to the server](#slow-connection-to-the-server)
- [What a server upgrade changes](#what-a-server-upgrade-changes)
- [Bots and request concurrency](#bots-and-request-concurrency)

## Run a speed check

It takes about two minutes with 11 bots, and five with 30. You can use TGDrive meanwhile.

- **On the page:** choose **Performance → Speed check → Start check**. This also measures
  the way between your browser and the server.
  [See an example](assets/speed-check.jpg)
- **On the server:** `docker compose exec app python -m tgdrive.speedcheck`. In Coolify, open
  the **Terminal** of the app and run `python -m tgdrive.speedcheck`.

**What to improve** lists the slow parts, the slowest first. Improve that one, then run the
check again.

| Option of the command | What it does |
| --- | --- |
| `--no-telegram` | Leaves out the test uploads and downloads |
| `--small` | Measures for a shorter time. The speeds are less exact |
| `--format markdown` or `--format json` | Prints a report to save, compare or attach to a bug report |
| `--port`, `--data-dir` | For an installation without Docker: the port of the app and its data directory |

To save a report:

~~~bash
docker compose exec -T app python -m tgdrive.speedcheck --format markdown > speed.md
~~~

It contains no names, IDs, tokens or addresses.

### What the check sends and removes

- Random data to Telegram, and a test file back. **Every account is tested alone**, for about
  **4 seconds** each way or up to 100 MiB, whichever comes first. With `--small` it is 3
  seconds or 60 MiB.
- One more test works like a file of 1 GB, with several accounts at once: up to 8 seconds or
  512 MiB. It is only used to say how long such a file takes.
- In total, at most 1.6 GB each way with 11 accounts, or 3.5 GB with 30. The page and the
  command name the limit for your drive before the start. A slow line stays far below it.
- One file of up to 8 MiB becomes a message in your storage channel, named “TGDrive speed
  check”. It never appears in your drive, and TGDrive deletes it. After a crash, it deletes it
  at the next start.
- Temporary files of up to 32 MiB on the server. On a nearly full disk it uses less.

The check does not start during a restore or while another check runs. If Telegram asks an
account to wait for more than three seconds, the check goes on without it.

TGDrive keeps the last result in a small file in `DATA_DIR`, without the numbers of your own
connection. Backups do not contain it.

### Speed check in a public demo

Each visitor of a [public demo](configuration.md#public-demo-mode) measures their own
connection, and only they see these numbers. The server is measured once for everybody:

- A visitor who starts during a check joins it. For 15 minutes after a check, visitors get
  its result, and the page shows how old it is.
- The check is always a small one, with 8 MiB on the disk.
- Visitors see the speed of each account, but no names, and not what changed.
- Only the demo administrator can stop a check.

### How to read the result

**What this means for you** turns the speeds into answers. They are estimates, and an answer
is left out if a speed for it is missing:

| Answer | Where it comes from |
| --- | --- |
| Upload a 1 GB file | The way to the server, then the way to Telegram. TGDrive divides such a file between up to [four accounts](#bots-and-request-concurrency), and the check tests exactly that. A long transfer is slower than a short test, which is taken into account |
| Download a 1 GB file | The slower way: Telegram to server, or server to you. A download reads with all accounts |
| Video without waiting | The same slower way. 4K needs about 25 Mbps, Full HD 8 and HD 4 |
| Full HD videos at once | What one download gets from Telegram. The same video counts once for all its viewers. The upload line of your server must carry the videos too, and the check cannot measure that line |
| Start without cache | For a file that nobody opened lately: the first MiB from Telegram, and one answer to your browser |

**Server to Telegram** and **Telegram to server** show the connection of one account: the
average of all accounts, each tested alone. More bots do not raise this number.

**Each account** lists them, the slowest first. An account that could not be tested is at the
top and not in the average. The list also says if:

- an account reached less than half of what the others usually reach. Repeat the check: only
  an account that stays slow has a problem. It then also slows down large files.
- Telegram asked an account for a short pause. This is normal for a fast account.

If uploads, downloads or playback run at the same time, the speeds are lower, and the result
says so.

**“was 39 MiB/s”** shows the last check, if a part changed by more than about 25 %. Small
checks are compared only with small ones, and a check on a busy drive with none.

| Part | Good | Problem |
| --- | --- | --- |
| MongoDB answer | 5 ms or less | more than 15 ms |
| Saving a change in MongoDB | 25 ms or less | more than 100 ms |
| Encryption and checksums, one CPU core | 150 MiB/s or more | less than 50 MiB/s |
| Free memory for TGDrive | 128 MiB or more | less than 48 MiB |
| Writing to the temporary disk | 80 MiB/s or more | less than 20 MiB/s |
| Reading from the temporary disk | 80 MiB/s or more | less than 20 MiB/s |
| Confirming a write on the disk | 10 ms or less | more than 50 ms |
| Delivery from the cache | 100 MiB/s or more | less than 25 MiB/s |
| Opening a folder | 100 ms or less | more than 500 ms |
| Searching | 300 ms or less | more than 1500 ms |
| Reading the drive status | 100 ms or less | more than 500 ms |
| Reaction time of the server | 20 ms or less | more than 100 ms |
| Server to Telegram, average per account | 40 Mbps or more | less than 10 Mbps |
| Telegram to server, average per account | 40 Mbps or more | less than 10 Mbps |
| Start of a file from Telegram | 1000 ms or less | more than 3000 ms |
| Your browser to the server and back | 100 ms or less | more than 300 ms |
| Server to your browser | 25 Mbps or more | less than 8 Mbps |
| Your browser to the server | 10 Mbps or more | less than 3 Mbps |

Values in between count as slow. See [what TGDrive reached on a good server](speed.md).

<a name="start-with-the-website-stats"></a>
<a name="find-the-bottleneck"></a>

## Find the slow step

If the problem comes and goes, look while it happens:

1. **Transfers** shows where a file waits: on its way to your server, or on its way to
   Telegram.
2. **Performance → Overview** names what needs attention now.
3. Open the same file twice. If only the first time is slow, the way from Telegram is slow. If
   both are, look at the way from the server to you.

| What you see | What helps |
| --- | --- |
| Many files wait for Telegram, and the server has nothing to do | [More bots](#bots-and-request-concurrency) |
| Telegram asks an account to wait | Only time. A restart or more uploads do not help. With one bot, uploads and playback wait together |
| Files that are already cached get slow with more viewers | More upload speed or CPU of the server. More bots do not help |
| CPU stays near 100 % | Fewer jobs at once, or more CPU |
| Memory is nearly full | Stop other programs, or give TGDrive more memory |
| One viewer has problems, others do not | That viewer's connection or device. [Video won't start](guides/files.md#video-wont-start-or-keeps-buffering) |

## Read the Performance page

| Tab | What it shows |
| --- | --- |
| **Overview** | What needs attention, the speeds now, a chart of up to 31 days, and the total traffic |
| **Speed check** | [Measures every part](#run-a-speed-check) |
| **Server** | CPU, memory, disk, and the limits that TGDrive chose for this server |
| **Telegram** | Which accounts are ready, busy or paused, and what waits for them |

- **Traffic counts twice.** A film that you watch comes from Telegram to the server and goes
  from the server to you. Do not add the rows together.
- **A gap in the chart** means that nothing was measured at that time.
- **MongoDB size** is not what Atlas counts for your plan. Look there.

[What each reading measures](performance.md)

## Diagnose an upload space wait

Each upload and import needs room on the server until Telegram has it. If **Transfers** says
that a job waits for server space:

1. Open **Performance → Server** and compare **Upload space** with the free disk space.
2. **Other transfers use the space:** let them finish, or cancel them.
3. **The disk is nearly full:** delete other files on the server, or get a larger disk. TGDrive
   always keeps some space free. Never delete files in its volumes.
4. **The disk has room, but the limit is reached:** raise **Temporary upload storage** in
   [Transfer limits](configuration.md#transfer-limits).
5. **The page says that the disk check gave no answer:** repair
   [the disk check of the host](reference.md#deployment-variables-outside-application-settings)
   that you configured.

The job goes on by itself. If it shows **Failed**, choose **Retry**.

## How cache helps

TGDrive keeps files that people open on the server, in memory and on disk. The next viewer
gets them from there and not from Telegram. If three people download a cached file of 1 GB,
Telegram sends nothing, but your server still sends 3 GB.

<a name="cache-capacity-and-preloading"></a>

Before you share a large file with many people, choose
[**Preload file**](guides/transfers.md#preload-a-file-for-smoother-playback-and-downloads) and
wait for **Fully cached**. The whole file must fit into the disk cache or the memory cache.

The cache is not a backup. TGDrive removes files from it that nobody opened for 24 hours, or
when it needs the space. [Change the cache](configuration.md#cache-settings)

## Leave network headroom

If browsing gets slow while large transfers run, limit the transfers:

1. Measure the speed of the **server's** line, not of your own computer.
2. In **Settings → Transfer limits → File transfer speeds**, set about **80 %** of each
   direction.

Units: **1 MB/s = 8 Mbps**. If you measure 100 Mbps, enter 80, which is 10 MB/s. Do not set
very low limits: a transfer can then take minutes before it starts, and torrents get only a
part of the limit. [Details](performance.md#file-transfer-speed-limits)

## Database distance

One click needs one or more answers from MongoDB, one after another, and each one travels to
the database and back:

| Action | Requests | At 1 ms | At 20 ms | At 60 ms |
| --- | --- | --- | --- | --- |
| Open a folder for the first time | 2 to 3 | 3 ms | 50 ms | 150 ms |
| Move a file | 7 | 7 ms | 140 ms | 420 ms |
| Upload a small file | 11 | 11 ms | 220 ms | 660 ms |

[Measured with 0, 10, 40 and 100 ms](speed.md#a-close-database)

The line **MongoDB answer** of the [speed check](#run-a-speed-check) shows your distance.
Under 5 ms is good. Above 15 ms, move the database closer: choose the Atlas region nearest to
the server, or run [MongoDB on the same server](setup-server.md#mongodb-on-the-same-server) and
[restore a backup into it](backup-recovery.md#restore-after-losing-mongodb).

For a slow private connection, such as a VPN, add `compressors=zstd` to `MONGODB_URI`. For
other distant databases, TGDrive compresses by itself.

## Slow disk

Uploads wait on the disk of `CACHE_DIR` until Telegram has them. The media cache is on the
disk of `DATA_DIR`.

1. Stop other programs that write a lot to this disk, for example a backup.
2. Put both directories on a local SSD. Network disks are slow to confirm a write.
3. On a rented server, ask the provider about disk limits. Many small servers may use the
   full speed only for a short time.

## Slow pages

Compare the results of the [speed check](#run-a-speed-check):

- **MongoDB answers slowly too:** [the database is far away](#database-distance).
- **MongoDB answers fast, but a folder or a search is slow:** give MongoDB more memory.
- **Everything is slow, and the reaction time is high:** the CPU is busy. **Performance →
  Overview** shows with what.

## Slow connection to the server

1. Repeat the check from another network, for example a phone without Wi-Fi.
2. If only one network is slow, the cause is there and not in TGDrive.
3. If all are slow, compare with the speed that your provider promises, then check the
   [reverse proxy](operations.md#http-delivery-and-proxy-configuration).

## What a server upgrade changes

| More… | Helps when | Does not help |
| --- | --- | --- |
| CPU | Encryption, thumbnails and archives keep the CPU busy | A video that the viewer's device can't play |
| Memory | Many people watch at once, or previews wait for memory | A distant database |
| Disk space | Large uploads or popular files do not fit | A slow disk |
| Disk speed | The speed check shows a slow disk | |
| Network speed | Many people download at once | The viewers' own connections |

[How much each server size brings](speed.md#a-better-server)

Never start a second TGDrive for the same drive to make it faster.
[It does not work](operations.md#two-servers-on-one-database)

## Bots and request concurrency

Telegram limits each account, so more bots can move more data at once. They help with files of
256 MiB or more, which TGDrive divides between up to four bots, and when many files wait. They
do not help with a single small file, with files from the cache, or with a slow server line.

The [speed check](#run-a-speed-check) says how many of your accounts share one large file.
[Add a bot](setup.md#additional-bots-and-premium-accounts)

If Telegram asks an account to wait, TGDrive waits and slows down by itself. Changing bots to
avoid the wait does not work. [Measured with 1 to 11 bots](speed.md#more-bots)
