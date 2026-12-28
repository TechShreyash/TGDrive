# Diagnose load and choose capacity

[Docs home](README.md) · [Configuration](configuration.md) · [Performance policies](performance.md)

Use this guide when uploads, playback or shared downloads are slow. Find the
busy stage first, then change one resource or account. Cache, server capacity and
Telegram accounts help at different stages; higher limits can lengthen queues.

Judge useful utilization by completed transfers, playback startup/seek delay and
responsiveness during concurrent work. CPU and RAM do not need to stay full.
Cached delivery, an idle workload or a provider wait can leave resources unused;
raising limits just to fill a meter can add contention and speculative reads.

**Contents**

- [Run a speed check](#run-a-speed-check)
- [Start with the website stats](#start-with-the-website-stats)
- [Read the Performance page](#read-the-performance-page)
- [Diagnose an upload space wait](#diagnose-an-upload-space-wait)
- [How cache helps](#how-cache-helps)
  - [Cache capacity and preloading](#cache-capacity-and-preloading)
- [Find the bottleneck](#find-the-bottleneck)
- [Database distance](#database-distance)
- [Slow disk](#slow-disk)
- [Slow pages](#slow-pages)
- [Slow connection to the server](#slow-connection-to-the-server)
- [What a server upgrade changes](#what-a-server-upgrade-changes)
- [Bots and request concurrency](#bots-and-request-concurrency)

## Run a speed check

The speed check measures every part of your own server and names the slowest one.
It takes up to two minutes and only runs when you start it.

- **On the page:** open **Performance → Overview**, go to **Speed check** at the end, and
  choose **Start check**. This also measures the way between your browser and the
  server.
- **On the server:** run the command below. It uses the running app, so you need no
  password.

~~~bash
docker compose exec app python -m tgdrive.speedcheck
~~~

With Coolify, open the **Terminal** of the app and run
`python -m tgdrive.speedcheck`.

You can use TGDrive during the check. Uploads and playback go first, but they can be
a little slower.

| Option of the command | What it does |
| --- | --- |
| `--no-telegram` | Leaves out the test uploads and downloads |
| `--small` | Uses smaller test files. The speeds are less exact |
| `--format markdown` or `--format json` | Prints a report that you can save, compare or attach to a bug report |
| `--port`, `--data-dir` | For an installation without Docker: the port of the app and its data directory |

To save a report, send the output to a file:

~~~bash
docker compose exec -T app python -m tgdrive.speedcheck --format markdown > speed.md
~~~

A report contains no names, IDs, tokens, addresses or file names.

### What the check sends and removes

- It sends at most **24 MiB** of random bytes to your storage channel and reads them
  back. One account works alone first, then all accounts work together.
- The test messages say “TGDrive speed check”. They never appear in your drive, and
  TGDrive deletes them at the end. After a crash it deletes them at the next start.
- If Telegram asks an account to wait, the check reports the wait and goes on without
  this account.
- On the server it writes temporary files of up to 32 MiB and removes them.
- On a nearly full disk it uses small files, or none. During a restore, and while
  another check runs, it does not start. Visitors of a public demo cannot use it.

### How to read the result

The parts are sorted, the slowest one first. Improve that part, then repeat the check.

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
| Server to Telegram | 40 Mbps or more | less than 10 Mbps |
| Telegram to server | 40 Mbps or more | less than 10 Mbps |
| Your browser to the server and back | 100 ms or less | more than 300 ms |
| Server to your browser | 25 Mbps or more | less than 8 Mbps |
| Your browser to the server | 10 Mbps or more | less than 3 Mbps |

Values between the two columns count as slow. Two results are only comparable when
the drive was equally busy. “One account alone” and “accounts together” show whether
[more bots](#bots-and-request-concurrency) help: if both are about equal, they do not.

To compare whole servers or versions, use the [benchmark suite](benchmarks/README.md).

## Start with the website stats

1. Find the slow stage in **Transfers**: device intake, URL downloading, Telegram
   waiting/uploading or publishing. A full device bar still needs server confirmation.
2. Open **Performance → Overview** while the
   problem is happening. Read **Transfer activity** and **Current waits**,
   then use **History** for the server network and time ranges.
   Use **Accounts** for queues and cooldowns. Compare the same interval. Missing
   samples are not zero activity.
3. Open the same file again. A slow first access followed by a fast cached repeat
   points toward Telegram or cache coverage. If both are slow, also inspect
   server-to-viewer delivery and the viewer's device.
4. Open **Preloads** to inspect actual retained coverage. If Transfers
   reports a space wait, [inspect temporary upload storage](#diagnose-an-upload-space-wait).
5. Change one thing and repeat the same workload. Keep it only if results improve.
   Respect Telegram cooldowns before trying more concurrent work.

<details>
<summary>What the measurements mean</summary>

| Website measurement | How to read it |
| --- | --- |
| CPU | Read the reported scope: visible cgroup quotas, affinity and OS logical CPUs bound available capacity. A kernel/VM reading does not identify physical host hardware. |
| RAM | A finite visible cgroup limit is distinct from the automatic resource-sizing ceiling. The latter guides allocation and is not a container hard limit. Visible operating-system/VM memory is not physical Windows RAM or process RSS. Missing usage/headroom stays unavailable. |
| Active stream memory | Transient payload reservations across streams, separate from retained cache and total process/container memory. A memory waiter reports admission pressure within this budget. |
| Server network | **Download to server** is incoming traffic; **Upload from server** includes delivery to viewers and Telegram uploads. Compare with the bandwidth included in your server plan. |
| Telegram accounts and queues | Look for busy upload/download slots, active and queued part requests, reduced effective limits and provider waits. A queue estimate is not a promised start time. |
| RAM cache lookups | Hits and misses count block lookups, including preloading. A RAM miss can still hit disk; this is not a percentage of bandwidth saved. |
| Cache filesystem / Temporary upload storage | Cache and unfinished uploads can live on different volumes. Check the relevant free-space reading before changing either budget. |
| MongoDB size | Allocated document-plus-index bytes use the reported total, or reported storage plus index sizes. Filesystem capacity appears only when available. Missing readings are unavailable; these are not Atlas's logical quota. Use the [provider's quota monitoring](https://www.mongodb.com/docs/atlas/reference/free-shared-limitations/) for plan capacity. |

</details>

Server-network, HTTP-file and Telegram counters overlap: **do not add their
totals together**. For history, measurement scopes and retention, see
[reading the Performance page](#read-the-performance-page).

## Read the Performance page

The **Overview** tab combines current activity, waits, measured rates and
history. On wide screens the network chart sits beside the CPU and RAM
charts. On smaller screens the charts stack, with one time range for all
three. **Server network** shows measured traffic on the reported server
interface. **Upload from server** is outgoing; **Download to server** is
incoming. Network readouts and history use decimal **Mbps**, with **Upload** blue
and solid and **Download** ink and dashed. Readouts show at most two decimals;
positive rates below 0.01 Mbps show **<0.01 Mbps**. This display rounding does not
change saved speed-limit precision. History preserves real sample gaps. These readings can include more
than managed file payloads and do not establish the physical host's total
traffic or link capacity.

**Transfer activity** shows whether any work needs attention and links to
**Transfers**. **Current waits** groups observed waits by source. Use **View
Accounts** for Telegram queues, **Transfer limits** for waits at a configured
speed limit, **Server resources** for read buffer waits, and **View Transfers** for
background jobs that wait for a turn. Active, collecting, and unavailable readings
appear separately from a reading with no observed waits.

**Accounts** shows account availability, active requests, queues and cooldowns.
**Server resources** shows host disk, RAM, cache, and temporary upload storage.
Temporary upload storage shows the staging budget and sampled reservations.
Live readings update every five seconds while Performance is visible. Expired
live values show **Unavailable**, including while a refresh is pending. You can
inspect timestamped chart history when live readings are delayed or unavailable.
Returning to the page requests a fresh reading.
**TGDrive library**, above the Overview charts, shows file and folder counts,
the stored size in Telegram, and Trash totals. The catalog inventory has its
own sample. Open Trash to review deleted items.
**All-time totals** appear below the charts when recorded history is available.
**Tuning** shows applied rules and links to the relevant settings.
Hover or tap a chart to inspect a sample. With keyboard focus on a chart, use Left or Right to step between samples, Home or End to jump and Escape to clear. Rolling history updates every minute while **Overview** is open. A custom range keeps its selected dates.
Current transfer counts update separately through the live transfer view.
Memory and cache details, applied limits, and totals appear directly in their
sections. Use the info button beside a chart title for its measurement scope.
Unknown values remain unavailable. A missing capacity leaves cache status
unknown.

Server interface, HTTP file and Telegram totals overlap: **do not add them
together**.

**Verified free disk space** combines the filesystem reading with the configured
disk check. The **Disk and caches** section pairs the data drive reading
(`DATA_DIR`) with the retained media cache reserve. **Temporary upload storage**
pairs the upload drive reading (`CACHE_DIR`) with the staging reserve. Without a
configured disk check, verified free space shows **Unavailable** and headroom uses
the filesystem that TGDrive sees. If a configured check does not return a reading,
both show **Unavailable**. If the upload disk reading in `management_stats`
is missing or expired, the card uses the current cache-volume reading in the
Performance snapshot. Upload disk readings expire after 15 seconds, even while a
refresh is pending. The Performance reading's window includes time spent waiting
for its response. If neither source has a current reading, upload disk capacity
shows **Unavailable**.
**Available after reserve** shows measured free space after the reserve. Other
processes can change free space between readings. Upload reservations use a
separate measurement. Their timestamp identifies the last successful reservation
sample. The live count is unavailable after that sample expires or a reservation
check fails. Filesystem measurement details show what the operating system or VM
reports.

Compare measurements over the same observation window, with the same workload,
cache coverage and container limits. Check the observation time: stale, missing
or insufficient samples cannot establish that the drive is idle or unconstrained.
A quiet window cannot establish the speed available to a later busy workload.

<details>
<summary>History, totals and resource measurement</summary>

- Live: five minutes of three-second samples. Recorded: 31 days, at minute
  detail for the last 3 days and hourly before that; charts over more than 3
  days, or any interval starting outside the last 3 days, use buckets of at
  least one hour, at most 360 plotted points. Presets include Last Month (30 days).
- Averages cover observed seconds only. Missing/offline periods remain gaps;
  incompatible scopes are not joined and earlier periods are not backfilled.
  Custom inputs use UTC; the applied interval uses the configured timezone.
- All-time totals are separate persistent checkpoints **since the displayed
  tracking start date**. Network, Telegram and HTTP totals stay separate.
  HTTP covers `/file` and resumable-upload bodies, including cached delivery
  and receipt messages; it excludes assets/settings polling. Detailed process
  counters reset on restart.
- MongoDB stores history/totals without another metrics service. Checkpoints run
  each minute and at clean shutdown; abrupt crashes can lose roughly a minute.
  Diagnostic outages can lose observations without affecting file data. Telemetry
  is excluded from encrypted backups.
- CPU uses 0–100% of available container cores/quota. RAM uses cgroup usage and
  a finite limit where present; otherwise its observed scale is explicit.
  Host CPU is a labelled fallback. Load average is not CPU percentage; process,
  container, host-available and cache memory are different measurements.

</details>

## Diagnose an upload space wait

1. In **Transfers**, identify the job waiting for server space.
2. Open **Performance → Server resources → Temporary upload storage**.
   Compare the staging budget, current reservations, and **Available after reserve**.
   [What each limit measures](reference.md#file-capacity-staging-and-work-limits)
3. If other transfers hold reservations, let them finish or cancel them in
   **Transfers**. If the disk lacks headroom, free unrelated space or increase
   capacity on the upload disk. A low staging ceiling with adequate disk
   headroom can be changed in [Transfer limits](configuration.md#transfer-limits).
4. If a capacity reading shows **Unavailable**, check the mount and any
   [configured backing check](reference.md#deployment-variables-outside-application-settings).
   Keep staged files and journals while diagnosing the wait.
5. Watch **Transfers** for the job to leave the wait state. If it has already
   failed, follow the retry action shown there.

## How cache helps

The server retains bytes fetched from Telegram in RAM or verified disk cache.
Later authorized readers, including share-link viewers, can reuse them. Readers
needing the same missing blocks can also share an in-progress fetch.

For example, if a **1 GiB original stays fully cached**, three downloads can avoid
refetching that payload from Telegram. The server still sends about **3 GiB** to
viewers plus overhead. This illustrates the data path; it is not a measured speed.

Reuse follows the same stored file, quality representation and byte ranges.
Separately uploaded copies do not automatically share cache. Authorization and
metadata checks still apply, so even cached access can make Telegram requests.

### Cache capacity and preloading

- RAM retains frequently reused bytes; disk can hold a larger collection. More
  capacity does not increase preload or Telegram request concurrency.
  Background preparation still shares resources with viewers and uploads.
- Cache budgets follow measured memory and disk space; see [automatic tuning](performance.md#automatic-tuning).
  Leave room for the app, active streams, unfinished uploads and other processes;
  memory pressure can reduce the effective RAM budget.
- A whole-file preload must fit either the effective RAM cache or disk cache,
  including overhead/reservations. Adding their budgets overstates capacity:
  both may hold the same bytes.
- Ordinary playback may cache only part of a file. Before a busy share, choose
  **Preload file** and wait for **Fully cached** with full coverage on the
  original's row in **Preloads**. **Poster cached** covers only the
  preview image, not the original video.

Expiry, capacity pressure, disk loss or a failed integrity check can remove
cached data; missing bytes need Telegram again. Cache is not a backup and does
not keep a sleeping host available. [Cache defaults and retention](performance.md#cache-limits).

## Leave network headroom

1. Measure upload and download speed on the machine running TGDrive, using its
   real hosting connection. A test on a remote viewing device measures a different
   connection. The [speed check](#run-a-speed-check) shows what reaches Telegram, but
   not the full speed of the line.
2. In **Settings → Transfer limits → File transfer speeds**, start custom
   limits around **80%** of each measured direction. Adjust while checking
   uploads, browsing and playback; this is conservative headroom, not a latency fix.
3. Match units: speed tests commonly use **Mbps**, meaning millions of bits per
   second. **1 MB/s = 8 Mbps**; **1 MiB/s = 8.388608 Mbps**. For a measured
   100 Mbps direction, 80% is 80 Mbps = 10 MB/s, about 9.54 MiB/s.

Very low limits can delay Telegram part admission for minutes. Native torrents
can receive less than the configured total because a Python share is reserved.
[Exact coverage and tradeoffs](performance.md#file-transfer-speed-limits).

## Find the bottleneck

An observed queue, cooldown or stream-memory wait on **Performance**, or a storage
wait in **Transfers**, identifies work that is waiting. CPU or memory pressure is
only a likely cause when sustained during relevant activity; one high sample is insufficient.
Several constraints can coexist. HTTP delivery backpressure means the response
cannot advance freely, but does not locate the cause at the viewer. Low
throughput alone cannot distinguish Telegram, its network route, server egress
or the viewer's connection; unmeasured capacity stays unknown.

| What you observe | What to check or change |
| --- | --- |
| First access is slow, cached repeat is fast | Inspect Telegram queues, waits and cache coverage. Retain or preload popular content; consider additional clients only if account capacity is limiting cold reads. |
| Cached files slow down with more viewers | Compare server upload bandwidth, CPU, memory and proxy limits. More bots do not carry these cached payloads to viewers. |
| CPU stays near its available limit | Identify server processing versus a slow viewer. Reduce competing work or consider more CPU for a confirmed server bottleneck. |
| RAM is close to its limit or effective cache shrinks | TGDrive shrinks its cache automatically. Stop competing work, or give the container more memory. |
| Useful cached coverage disappears between repeat accesses | Check free disk and competing files. More disk or memory can raise automatic cache budgets within saved ceilings. |
| Cache or upload volume is nearly full | Clear disposable cache or finish or cancel transfers; preserve unfinished upload data. |
| Telegram slots are busy and queues grow, with server headroom | Separate demand from background preloads, then add eligible bots or a Premium account in Connections. |
| Telegram reports FloodWait or reduces effective request limits | Observe the retry deadline and reduce pressure. More queued work or higher limits do not shorten the wait. The wait covers the whole account, so with one bot, a limit reached by uploads also pauses uncached playback. |
| The server is delivering quickly but one viewer buffers | Inspect that viewer's connection, browser, codec support and decoding load. Server CPU and bots cannot guarantee client playback. |
| CPU and network look quiet but requests remain slow | Measure the [database distance](#database-distance). Then check Connections, logs, proxy behavior and MongoDB health. The website does not measure every dependency's latency. |

## Database distance

If every page is slow, even with no transfers, check the distance to MongoDB first. Each
action makes several database requests one after another, and each one waits for a full
trip to the database and back:

| Action | Requests | At 1 ms | At 20 ms | At 60 ms |
| --- | --- | --- | --- | --- |
| Open a folder | 1 | 1 ms | 20 ms | 60 ms |
| Move a file | 7 | 7 ms | 140 ms | 420 ms |
| Upload a small file | 11 | 11 ms | 220 ms | 660 ms |

The request counts were measured with MongoDB 8. Older servers need a few more. The times are the counts multiplied by
the distance, without the work itself.

TGDrive compresses this traffic only when the database is outside the server's own network.
For a slow private connection, such as a VPN, add `compressors=zstd` to `MONGODB_URI`.

To measure the distance, run this on the TGDrive server. It prints the time of one
request in milliseconds:

~~~bash
docker compose exec -T app /app/.venv/bin/python - <<'PY'
import os, time
from pymongo import MongoClient
db = MongoClient(os.environ["MONGODB_URI"]).admin
db.command("ping")
start = time.perf_counter()
for _ in range(20):
    db.command("ping")
print(round((time.perf_counter() - start) * 50, 1), "ms")
PY
~~~

Under 5 ms is good. Above 15 ms, move the database closer: choose the Atlas region
nearest to the server, or run [MongoDB on the same server](setup.md#mongodb-on-the-same-server).

## Slow disk

Uploads wait on the disk of `CACHE_DIR` until Telegram has them. The media cache is on
the disk of `DATA_DIR`. If the [speed check](#run-a-speed-check) finds a slow disk:

1. Stop other programs that write a lot to this disk, for example a backup.
2. Put both directories on a local SSD. Network disks confirm writes slowly.
3. On a rented server, ask the provider about disk limits. Many small servers may use
   the disk only for a short time at full speed.

## Slow pages

One page needs one or more answers from MongoDB. Compare the results of the
[speed check](#run-a-speed-check):

- **MongoDB answers slowly too:** see [database distance](#database-distance).
- **MongoDB answers fast, but a folder or a search is slow:** MongoDB has too little
  memory for the size of the drive, or its server is busy. Give it more memory.
- **Every part is slow and the reaction time is high:** the CPU is busy. Look at
  **Performance → Overview** for the work that runs.

## Slow connection to the server

These results depend on the place from which you open TGDrive:

1. Repeat the check from another network, for example a phone without Wi-Fi.
2. If only one network is slow, the cause is there and not in TGDrive.
3. If all are slow, compare with the upload speed that your server's provider promises.
   Then check the [reverse proxy](operations.md#http-delivery-and-proxy-configuration).

## What a server upgrade changes

| Resource | When it helps | Practical limit |
| --- | --- | --- |
| CPU / vCPU | Server processing is saturated: transfer checksums, encryption, thumbnail generation or document extraction compete for CPU. | Much video decoding runs in the viewer's browser. Additional server CPU does not fix every codec or viewer problem. |
| RAM | The app and concurrent streams need more headroom, or a useful working set cannot remain in RAM cache. | The cache budget follows available memory automatically; leave room for the app and competing processes. More RAM does not make all reads immediate. |
| Storage capacity | Popular cached content or unfinished uploads do not fit. | Cache and upload budgets follow free disk automatically, each after its reserve. |
| Storage speed | Host measurements show disk reads/writes are limiting cached delivery or staging. Faster SSD/NVMe may help. | A disk-usage bar measures capacity, not I/O performance. The website does not report disk latency or IOPS; use host/provider monitoring. |
| Network capacity and route | Server ingress/egress or its path to Telegram/viewers is the bottleneck. | Viewers still have their own connection limits, and monthly bandwidth allowances can apply. |

Also use provider/host/database monitoring when needed: TGDrive does not report
the server's physical network-port capacity or MongoDB latency. Use database
dashboards to inspect latency, quotas and connection pressure alongside TGDrive's
resource readings.
Compare improvements with the same mix of cold reads, cached reads and uploads.
Keep **one active TGDrive installation and one app worker per drive**; increasing
workers against the same drive is not the supported way to use a larger server.

## Bots and request concurrency

Healthy bots can add Telegram capacity for cold downloads and uploads. They do
not increase server bandwidth or eliminate channel/provider limits. Cached reads
already need less Telegram payload capacity.

Startup values define concurrency ceilings, request pacing and queue sizes.
The governor sizes resources and caps preloads by CPU; Telegram's per-account
schedulers apply cooldown and recover effective limits within configured
ceilings after successful requests. Resource resizing preserves that feedback.
See [automatic tuning](performance.md#automatic-tuning).
Your levers are the accounts in **Connections** and the server's resources. Add
or change accounts through the [connection maintenance workflow](operations.md#connection-changes).

Respect saved retry deadlines and Telegram's
[`FLOOD_WAIT_X`](https://core.telegram.org/api/errors) / [account limits](https://core.telegram.org/method/channels.editAdmin).
Restarting or rotating identities does not bypass them. TGDrive uses
Telethon/MTProto; hosted HTTP Bot API broadcast limits are a different system.

Resource sizing and per-account feedback are separate; see
[automatic tuning](performance.md#automatic-tuning). For scheduling details, use
[account selection](architecture.md#account-identity-and-selection) and
[the upload pipeline](performance.md#upload-pipeline-and-smaller-splits).
