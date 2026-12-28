# Streaming, caching and transfer performance

[Docs home](README.md) · [Capacity guide](performance-tuning.md) · [Architecture](architecture.md)

For a slow drive, start with the [capacity guide](performance-tuning.md).
This page explains the policies behind its advice: cache retention, request
scheduling, transfer limits and measurement scopes.

**Cold** reads fetch missing bytes from Telegram; **warm** reads reuse the server's
cache. Both still need server-to-viewer delivery. In cache sections, **origin**
means Telegram. **Read-ahead** fetches upcoming bytes before delivery/playback
needs them.

| Topic | Read |
| --- | --- |
| Where time is spent | [Data path](#follow-the-data-path) · [Automatic tuning](#automatic-tuning) · [Performance stats](performance-tuning.md#read-the-performance-page) |
| Cached access and sharing | [Cache limits](#cache-limits) · [Read-ahead](#automatic-read-ahead) · [Preloading](#prepare-a-file-before-sharing) · [Queues](#shared-download-load-and-queues) |
| Transfer throughput | [URL imports](#url-import-intake) · [Device intake](#device-upload-receipts) · [Telegram uploads](#upload-pipeline-and-smaller-splits) · [Archives](#archive-work) |
| Playback and browser behavior | [Video](#video-controls-and-startup) · [Playback buffer](#browser-playback-buffer) · [Background updates](#browser-progress-and-health-checks) · [Fonts](#fonts) |

[Screenshots of Preloads and Performance](showcase.md#preload-and-monitor) show the
interface; their values are examples, not throughput benchmarks. Measured results are
in [benchmarks](benchmarks/README.md).

## Follow the data path

| Stage | Typical constraints |
| --- | --- |
| Device → server | Your upload connection, server bandwidth, temporary upload disk and browser queue |
| URL source → server | Source speed, network route, server bandwidth and temporary upload disk |
| Server → Telegram | Telegram datacenter, request latency, upload pipeline, cooldowns and server upload bandwidth |
| Telegram → server | Network route, available Telegram accounts, request limits and missing cached bytes |
| Server → viewer | Server upload bandwidth, proxy, viewer connection and simultaneous downloads |
| Permanent deletion | MongoDB latency and the number of items, plus stopping uploads into the selected folders; see [deletion progress](guides/files.md#trash-and-permanent-deletion) |
| Video decoding | Container/codec support and browser/device capacity |

TGDrive uses Telethon with cryptg, bounded upload pipelining and pooled downloads.
Accounts and documents can use different datacenters; changing server region may
change routing but cannot relocate a document or guarantee improvement.

Upgrade the resource limiting the affected stage. Device intake still depends
on your uplink; shared downloads use server upload bandwidth and each viewer's
connection. [Choosing server capacity](performance-tuning.md#what-a-server-upgrade-changes).

<a name="investigate-a-slowdown"></a>
<a name="read-the-performance-page"></a>

## Find out what is slow

`GET /api/v1/performance?include=timings` shows where time went in the last five
minutes. Every duration is in milliseconds, with a count, an average and a maximum.

| Field | Meaning | If it is high |
| --- | --- | --- |
| `database.startup_round_trip_ms` | Time for one MongoDB answer, measured at startup | Run MongoDB on the same server or in the same region. TGDrive logs a warning above 10 ms |
| `database.commands` | Every MongoDB command | Same, or the database server is too small |
| `database.ownership_valid_seconds` | Time left before writes pause, without another renewal | A value near 0 means that MongoDB does not answer |
| `write_lock` | How long changes waited for each other, and how long each took | A large import or move is running. A change above 5 seconds is logged |
| `event_loop_delay` | How late the server reacted | The CPU is overloaded, or a task blocks every request. Freezes above 250 ms are logged |
| `threads` | Waiting time for the worker threads: `io` (reads), `write`, `hash` (password checks) and `cpu` (decryption and checksums) | Too much work at once. For `io` and `write` usually a slow disk or database, for `cpu` too few CPU cores |
| `routes` | Requests per route: time to the first byte, server errors and database work | Look at the database numbers of the slow route first |

Route names never contain file names, IDs or share tokens.

These readings describe normal use. To measure each part on its own, run a
[speed check](performance-tuning.md#run-a-speed-check). It answers which part of your
server is the slowest. The [benchmark suite](benchmarks/README.md) compares versions
and servers under load.

## Automatic tuning

The resource governor sizes budgets at startup, then re-measures the server every
5 seconds and applies resource changes live within saved owner ceilings. Owners
can cap retained RAM cache, payload disk cache and staging, and set a protected
free-space floor. Managed live values are not direct PATCH inputs. Open
**Performance → Tuning → Automatic tuning** to inspect the chosen
values and reasons. The API returns
current values, a reason for each value and the latest measurements under
`tuning` in `GET /api/v1/performance`.

| Value | Rule |
| --- | --- |
| Memory cache | Up to 25% of available memory, bounded by the saved ceiling; automatic ceiling [follows the server](#sizes-for-your-server). Zero while a helper program waits for memory |
| Disk reserves (`min_free_bytes`, `cache_min_free_bytes`) | Saved protected-free-space value, or automatic: larger of 1 GiB and 5% of the limiting measured filesystem capacity |
| Disk cache | Up to 50% of free media-cache disk after reserve, bounded by the saved ceiling; automatic ceiling a tenth of the disk, 10–100 GiB |
| Total staging budget, logical file ceiling | Free staging disk after reserve plus allocated staging, bounded by the saved ceiling; automatic ceiling half of the disk and at least 16 GiB. Admission still checks other reservations and actual free space |
| Concurrency | Preserve configured startup ceilings. Shared background admission adapts to queued work, CPU, memory, storage and Telegram headroom. The preload-specific limit also stays within 4 jobs per CPU. |

Memory uses visible cgroup limits and usage, with separately scoped kernel/VM
readings. The effective allocation ceiling is distinct from a finite container
hard limit; neither a VM total nor an allocation policy identifies physical host
RAM. CPU capacity respects visible quotas and affinity before the
OS logical CPU count. Hidden outer constraints can remain unknown; these values
do not identify physical Windows host RAM or CPU. If available memory cannot be
measured, the current retained-cache budget is retained. Cache/staging byte-budget
reductions apply immediately; growth uses 10% hysteresis. Transient stream buffers
use the separate adaptive rule described below. The governor does not sample
MongoDB latency. Per-account request
schedulers separately halve effective rate/concurrency after a FloodWait and
recover by half of the current value after every 32 successful requests, up to
their configured ceilings. Cache and
staging updates preserve that cooldown/recovery state.

<details>
<summary>Limits</summary>

- Cache sizing uses remaining free disk; staging adds its allocated bytes back
  to the total budget so an admitted transfer does not consume its own limit as
  it writes. Unrelated disk exhaustion can still stop it.
- The **Upload staging reservations** meter in **Performance → Server resources** shows
  the same total and current limit used for admission. Browser uploads, imports,
  and archive jobs share the budget. Archive and torrent workspaces count once,
  including their upload children. Retained staging can hold a reservation until
  its cleanup reclaims the space.
- cgroup v2 `memory.current` includes the page cache. TGDrive counts half of the
  file pages that the system can drop as available, so uploads do not shrink the
  memory cache.
- Owner ceilings are saved; live resource values are recomputed at restart
  within those ceilings from startup values and available measurements. Telegram
  cooldowns and account ceilings still apply.
- To leave room for other apps on a shared server, set Docker `mem_limit` and
  `cpus`; the governor reads those cgroup limits.

</details>

These ceilings cover retained media payload, not whole-process RAM or every disk
write. Thumbnails, Posters, and Storyboards share a separate disk cache of 1% of the disk, 512 MiB to 8 GiB;
recovery files are separate. VM/WSL filesystem readings do not prove physical backing-disk
headroom. Configured backing probes add a separate measurement; failed required
measurements refuse writes. Checks include captured outstanding staging claims
where applicable but remain observations, not atomic filesystem quotas.

## Sizes for your server

TGDrive chooses its sizes from the CPU cores and memory that it may use. A container
limit counts instead of the whole server, and part of a core counts too. With a limit,
the plan stays below 90% of it (95% below 1 GB). Without one, it stays below 65% of the
server's memory, because MongoDB and other programs need the rest.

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

A saved setting always wins over an automatic size. Telegram's limits for each account
do not depend on the server, so a larger server does not raise them.

**When memory runs low,** TGDrive first empties its media cache. Then new previews,
archives, PDF jobs and torrents wait. Transfers shows **Waiting for free server memory**.
A program that is alone starts after 30 seconds anyway. On a small server it gets a
smaller limit, so an extreme file fails with a reason. If memory still runs out, Linux
stops the helper program before TGDrive.

**What changes while TGDrive runs:** the media cache, stream memory, memory for helper
programs and torrents, and automatic transfers follow a changed container limit within
seconds. Threads, connections, preview slots and the small caches for images and ZIP
contents follow it after a restart.

## Cache limits

For how cached bytes serve repeat viewers and shared files, see
[how cache helps](performance-tuning.md#how-cache-helps).

Budgets are set by [automatic tuning](#automatic-tuning) from available memory
and disk; see their current values on **Performance**.
[Exact settings](reference.md#performance-and-cache-settings).

| Budget | Value |
| --- | --- |
| Retained RAM | Up to ¼ of available memory, within the owner ceiling (automatic: [follows the server](#sizes-for-your-server)) |
| Retained disk | Up to half of free disk after reserve, within the owner ceiling (automatic: a tenth of the disk, 10–100 GiB) |
| Cache free-disk reserve | Saved reserve or automatic: larger of 1 GiB and 5% of the filesystem |
| Disk expiry | Saved inactivity period; default 24 hours since last reuse, minimum 1 minute |
| RAM expiry | 10 idle minutes |
| Transient streaming payload | Adaptive from a sixteenth of the ceiling, at least 32 MiB where the ceiling allows it, within the saved ceiling (automatic: [follows the server](#sizes-for-your-server)), with a 2 MiB floor |

Budgets cover the running installation and are separate from temporary upload
storage. Units are binary (1 GiB = 1024 MiB). **Cache is temporary, not a backup.**
Clearing it leaves Telegram originals and the catalog intact.

**Active stream memory** measures transient payload reservations, separate from
retained cache. Compare its current effective limit with waiting streams; a
configured ceiling is not a measurement of free physical RAM. Neither this
budget nor retained-cache bytes include all process, transport or container
memory. Unused cache or stream capacity alone does not establish a throughput
problem; interpret it alongside the workload and observed waits. Growth requires measured headroom and either a waiting foreground head or a
cold download that can drain a larger window than its current scratch share. Growth is at most one starting size per five-second sizing sample, within the
saved ceiling and measured-headroom allowance. On Linux cgroup v2, stream sizing can
credit half of the local inactive disk cache after subtracting mapped, dirty and
writeback bytes and excluding shared memory. Host availability, ancestor limits
and configured memory throttles still cap the estimate. Other resource budgets
use their existing measurements. [Linux memory counters](https://docs.kernel.org/admin-guide/cgroup-v2.html#memory-interface-files)

Memory pressure, an idle interval
or unknown memory can reduce the limit; unknown memory does not trigger growth. Existing owned reservations
drain safely after a reduction. Fill reservations overlap stream reservations;
do not add them as separate process memory.

<details>
<summary>Memory, disk integrity and eviction</summary>

- Disk space is consumed as blocks arrive, not reserved upfront. Cache writes
  respect their free-space floor; upload staging keeps its own reserve.
  Leave headroom for the OS, uploads and backups.
- Disk blocks include integrity overhead. RAM and disk may retain the same hot
  bytes, so their budgets cannot be added to decide whole-file capacity.
- A bounded asynchronous disk-write queue shares the RAM budget. When it is
  full, a viewer's block stays in RAM only; preparation waits for the disk.
  Atomic files and block digests reject partial/corrupt entries; entry count
  scales with the byte budget.
- The disk inventory is saved at most once a minute, after a manual preparation
  and at shutdown. A crash can lose the names of recently cached files, never
  the cached bytes: the next read finds and lists them again.
- Cache files are read and written on their own threads, so a slow database does
  not delay cached playback.
- RAM keeps blocks decrypted, so a popular file is decrypted once and not for
  every viewer. The disk keeps the encrypted bytes.
- New blocks enter probation; reuse promotes them into a protected area,
  normally up to 75% of a tier. Protection favors reuse but does not pin bytes.
- Disk failure falls back to origin where possible. Whole-file preparation fails
  if it cannot establish verified retained coverage.
- Separate transient reservations cover queued, completed and yielded 1 MiB
  source blocks until consumption/cancellation. New response heads can reclaim
  other readers' speculative blocks, including from suspended consumers, while
  awaited/yielded heads remain protected. Cancelled I/O holds its reservation
  until cleanup finishes.
- A viewer who stops reading, for example with a paused video, keeps one block.
  If all stream memory is held this way and another viewer is waiting, TGDrive
  ends the response that has read nothing for the longest time, at least 60
  seconds. The player and browsers then ask for the remaining bytes.
- Transport, ASGI, TLS, kernel and decoder buffers remain outside these payload
  budgets. The pooled reader bypasses the old per-client payload cache to avoid
  duplicating retained-byte budgets.

</details>

## Automatic read-ahead

TGDrive adapts reads in two places:

| Kind | Scope |
| --- | --- |
| Inside a response | Ordered 1 MiB blocks within the requested interval; paused consumers shed speculation |
| Beyond playback responses | Optional warming for original audio/video; excludes explicit downloads, unknown range clients, document readers and alternate-quality previews |

Downloads keep speculation inside each requested interval, including parallel
ranges and retries. Aligned cold Telegram boundary blocks may be larger than
the requested interval; the HTTP response bytes remain exact.

**Preload during playback** defaults to enabled. Disabling it leaves in-response
read-ahead and manual whole-file preloads available. Manual preparation always
targets the original, even when a lower-quality preview is selected.
Playback warms a bounded region ahead of the current position. Choose **Preload
file** when you want to prepare the whole original. A small file can naturally
fit entirely inside the bounded ahead window; repeated visits do not request a
separate whole-file automatic job. Previously cached bytes are not cleared by
this policy change.


<details>
<summary>Playback qualification and preparation thresholds</summary>

Each response begins with the requested block and one following block.
A normal download measures the time spent sending bytes to the consumer
separately from waits on Telegram. A fast consumer can grow its pipeline
through uneven origin delivery. A slow or paused consumer releases look-ahead.
A download can borrow unused scratch from other responses, up to 160 one-MiB
blocks per response. Playback and other previews can look ahead up to 64 blocks.
Account capacity, the remaining HTTP range, competing readers and the effective
stream-memory budget can all reduce these windows. Beyond-response
warming requires `preview=1` or an audio/video fetch destination.

Valid Telegram duration supplies average media byte rate; otherwise sustained
delivery cadence supplies an estimate. Fill cadence is measured per file, not
borrowed from unrelated cache hits. Neither estimate measures device decoding
or the bitrate of each variable-rate scene.

| Policy | Threshold |
| --- | --- |
| Qualify playback | Deliver roughly 4 seconds at estimated media rate, clipped to 1–4 MiB; 4 MiB when duration is unknown |
| Ahead target | 8 seconds; extend to 16 when same-file fills lag estimated demand |
| Ahead byte bounds | Block-rounded 1–128 MiB, at most ¼ of effective preparation capacity; skip if 1 MiB cannot fit |
| Start cooldown | 30 seconds per file; renewal follows delivered progress |
| Renewal | Renew after delivery reaches halfway through the warmed region |
| Concurrent preparations | [One for each CPU core, 1–16](#sizes-for-your-server), shared by manual/automatic jobs, with bounded block concurrency |

Metadata/HEAD never qualify. Repeated requests, seeks or different viewer
identities do not promote automatic work into a whole-file preload.
Block alignment/integrity overhead count at admission, so high-rate files can
receive less than the target duration.

Successful playback range responses keep their logical viewer eligible for up
to 5 seconds between requests, so a finite range can warm the next one. The same
byte/cache/job limits apply during this gap. A real response abort cancels owned
ahead work immediately; expiry cancels unfinished work if no next range arrives.
Distant seeks abandon stale automatic ahead work, including pending admission.
Explicit manual whole-file preparation is separate. Demand precedes queued
speculation.
Closing/seeking drains unused read-ahead; cancelling one subscriber does not
abort an in-flight fill still needed by another authorized subscriber. Clearing
cache data isolates the previous response's tracking, so its late progress or
cleanup cannot change a newly opened viewer's preparation.

</details>

For a cold read, TGDrive ranks eligible accounts by recent native 512 KiB
service time and current download load. The account that validated the file
breaks a tie for the first block. Idle accounts without a recent sample can
take work, and observations expire after a minute. The response delivers
completed blocks in file order. More healthy bots can contribute to one
ordinary download without a segmented download client.
The two halves of a 1 MiB block are requested together. On a link so slow that
reads need a longer deadline, they are requested one after the other.
Each native 512 KiB read has a progress deadline starting at five seconds. It
adapts to recent read latency and backs off after a timeout, up to one minute.
If a read stalls, the pooled reader releases the account and retries the missing
block through the existing bounded failover path. Scheduler admission, configured
bandwidth pacing and waiting for the browser are outside the native deadline.
During the first attempt at a needed HTTP block, TGDrive checks a stalled native
read every second. If another eligible account has spare pool and RPC capacity
and a recent native part time under one fifth of the elapsed wait, TGDrive closes
the stalled read and retries the block through normal admission. This handoff
can happen once per block and uses the existing retry budget. Queued waits,
paced HTTP sends and distant read-ahead do not trigger it.
The handoff also covers opening a connection to the file's Telegram data
center. An interrupted setup releases its connection. Once a sender has been
borrowed, cleanup returns it to the account's pool before releasing the read
lease. The other account resumes at the start of the missing block.
A coalesced media metadata lookup has its own eight-second provider deadline.

Independent blocks can use different healthy clients and shared in-flight
fetches while responses preserve order. Empty/short origin blocks use bounded
retry/failover; incomplete blocks are never marked ready. Requests authorize
before cache access and recheck access before later blocks. Rechecks reuse the
last catalog lookup while [nothing changed](architecture.md#media-and-performance),
so database latency does not limit download speed. Sent bytes
cannot be recalled, and read-ahead cannot guarantee uninterrupted playback.

Reopening a preview starts a new browser transfer under private, non-storing
HTTP cache policy. Server-cached blocks can satisfy it; a loading indicator
does not establish a server-cache miss.

## Prepare a file before sharing

[Preload file](guides/transfers.md#preload-a-file-for-smoother-playback-and-downloads) prepares
the whole original on the server, including multipart files. Wait for
**Fully cached** and full coverage on the original's row in **Preloads**
before relying on it; **Poster cached** covers only the preview image.

Preloading starts only when the whole file fits the effective RAM or disk cache
budget. Concurrent preparations reserve capacity and verify retained ranges
before completion; bytes downloaded and then evicted do not count.
Manual multipart preparation also checks complete
part checksums. Cancellation/clearing does not delete the file. Eviction, expiry,
reduced budgets, disk loss and restart can change coverage, so inspect current
inventory before a planned viewing.

## Shared-download load and queues

Warm bytes avoid Telegram payload work and have no fixed four-viewer gate, but
still need authentication, server bandwidth, sockets, memory and proxy capacity.
Cold misses share bounded account media/request admission and origin queues;
uploads compete within the same account budget. Demand precedes background work.

Open previews get priority for their current and next **1 MiB blocks**.
This covers video seeks and media, images, PDFs, ZIP listings, thumbnails and
posters through the file and dedicated preview routes. Priority applies at both
the account pool and the native RPC queue. A preview joining a queued fill
promotes the existing work. After eight preview admissions, the next eligible
ordinary foreground operation gets a turn. Both precede in-response look-ahead
and background work. The bounded origin queue reserves space for foreground work
when its capacity permits. An ahead block declined under load can retry when its
download reaches that offset.

The resource governor increases shared background concurrency when queued work
can use measured server and Telegram headroom. Under pressure, it reduces new
admissions and lets running work finish. Configured payload caps give waiting
previews first access to the next quantum while preserving ordinary download
turns. Existing Telegram account limits and per-task storage reservations still
apply.

Requested payloads take turns in **1 MiB blocks**. For file responses, queued
foreground reads and transient-buffer heads also share turns by verified session
and file identity, or by verified share capability and file identity. Parallel
ranges in the same group do not each gain an independent turn. Anonymous viewers
using the same share capability are indistinguishable within that file group;
this is not a per-person quota or equal-throughput guarantee. Admission does not
preempt active Telegram reads or revoke already held response heads. Demand
remains ahead of background preloads, within account cooldowns and compatible
request lanes. Shared cache fills still fetch each block once for subscribers.

Uploads hold an operation slot for a Telegram document part. If configured upload
concurrency fills every combined media slot, downloads must wait for a part to
finish; the default one upload and three combined operations leave read capacity.
An upload that waited 5 seconds for a slot takes turns with needed reads.
Background thumbnail source metadata does not reserve a payload slot while its
pooled reader waits for one, including with a one-operation account limit.

Queue position/wait are estimates from recent durations and eligible capacity.
Without enough samples, no ETA is invented. Seeks, outages and cooldowns can
change estimates; overloaded queues can reject work. Respect response status
and retry guidance rather than opening unlimited requests.
Positions count origin operations, not files or people. The download queue and
request-status observations are held in memory and do not survive a restart.
Verified disk-cache blocks can still be reused after restart.

## URL import intake

URL imports download to the server before uploading to Telegram. **Downloading
from URL** shows the source-to-server rate; Telegram capacity affects the next
stage. The browser can close after submission while the server keeps working.

Large sources use parallel HTTP ranges when they state their size and identify the
file version. A strong ETag does that. So does a `Last-Modified` date that is at least
a minute older than the response, if the source sends `Accept-Ranges: bytes`.
TGDrive starts with two connections and probes four, then eight, while the total
speed improves. Each decision uses several seconds of measurements, and a settled
number is probed again about every 45 seconds. Small files, unknown lengths, sources
without such a version, and **Compatibility Mode** use one connection.

Every range must match the original version, size and exact requested interval. Bytes
of two versions are never combined.

- **A connection breaks:** only its unfinished range is requested again. The other
  connections keep running.
- **The source refuses a connection** (for example HTTP 429 or 503): the import
  continues with fewer. It tries one more connection every two minutes.
- **A resolved download link expires:** the link you entered is followed again. The
  import continues only if it leads to the same address and file version.
- **The source changed or does not support ranges:** the import starts again once with
  one full response.

When no connection is left, the import waits and retries. This covers connection
failures, timeouts, incomplete bodies and HTTP 408/429/500/502/503/504. There are at
most **four attempts**, and every **1 MiB** of new data starts a new count. The wait is
**2, 4, then 8 seconds**; a valid `Retry-After` can make it longer. Unsafe URLs, TLS
verification failures, permanent HTTP errors, size limits and local storage errors
are not retried.

**Source interrupted · retrying automatically** shows the next attempt and wait. The
source slot is released while waiting. Received bytes and their storage are kept if
the source identifies its version and the wait is at most **10 minutes**. Otherwise
both are released and the next attempt starts from the beginning. A partial file is
never sent to Telegram. Cancellation interrupts the wait.
Imports identify themselves as TGDrive with its version and never share cookies. A
file is named after the entered link when a redirect ends in a name without an
extension. If a source compresses a file with gzip anyway, TGDrive decodes it within
the size limit; a file that is itself gzip is saved as received.

There is no overall time limit: a source that sends no new bytes for
`REMOTE_READ_TIMEOUT` (120 seconds) counts as stalled and is retried. Source
retries continue while the server runs. A server restart ends unfinished imports.
Neither mode can exceed the source, route or server capacity.

Full-speed URL downloads use the live **Concurrent transfers** limit
(`max_concurrent_transfers`, automatic or `1–64`, seeded from
`MAX_CONCURRENT_TRANSFERS`) in **Settings → Transfer limits**; it updates without
restarting while `BackgroundAdmission` pressure scaling stays active.
This limit covers source retrieval; Telegram upload has its own
scheduling. Eligible waiting jobs are promoted in arrival order and take turns with
uploads and torrents for background slots. A job that cannot
reserve its full staging requirement stays slow while another eligible job can run.

Waiting sources use one stream paced at **64 KiB/s** each, shown as **Queued ·
receiving slowly**. Open source jobs are bounded to the configured full-speed limit
plus **8**; further jobs show **Waiting for a source connection**. Waiting sources
open immediately even when background admission is at 1 or a preview is active, and
reserve **32 MiB** staging windows as needed, capped by the file size; full-speed
jobs acquire a background slot (released on retry backoff) and reserve their entire
known size. A source that does not state its size reserves **256 MiB** at a time, or
32 MiB when that does not fit, and keeps only its real size once the download ends.
**Waiting for temporary storage** pauses reads until space becomes available. If every
job that holds storage waits for more, a download of unknown size fails after 10
minutes so that the others can continue.
Promotion preserves received bytes and can switch the remaining body to ranges.
Slow reception can help with idle timeouts, but does **not** extend signed-token
expiry, guarantee a server will keep a request open, or protect links beyond the
connection/storage bounds. Submit expiring links close to when capacity is available.
The total operation timeout includes queuing and slow reception.

Full-speed intake has no intentional bandwidth cap or per-chunk database
transaction. Reads and receive buffers are up to **1 MiB**; waiting reads are up to
**16 KiB**. Blocking writes and free-space checks run in worker threads of their
own, so a slow disk does not delay other work. Parallel range
responses have a [shared bound](#sizes-for-your-server) in addition to the source-job
bound.
Live written-byte counters reduce unwritten reservations without scanning receipts
for every chunk; storage is checked when claims grow and before disk writes.

Download progress stays in memory. Initial/window admissions, phase/status changes
and recovery identities commit with their updates; a promotion claims space in
memory immediately and journals it with the next progress/lifecycle update. Received
bytes are not forced to disk, because a server restart ends the import and deletes
them. See
[transfer durability](architecture.md#transfer-pipeline).

Comparisons with a server-local downloader should use the same URL and comparable
time windows; simultaneous downloads compete for bandwidth. These policies do not
establish a measured speedup or guarantee the same rate as another client.

## File transfer speed limits

Upload and download are relative to the TGDrive server. **Upload from server**
limits managed outgoing file payloads, including Telegram sends and delivery to
viewers. **Download to server** limits managed incoming payloads, including device
uploads, URL imports and Telegram reads. These are shared directional limits,
not a separate allowance for each file or account. Native torrent averages share the same allocation; Telegram-native message copies do not move host file bytes. A browser upload is paced by **Download to server** on device intake and **Upload from server** when sending to Telegram, while an uncached browser download is paced by **Download to server** from Telegram and **Upload from server** to the viewer.

Actual server-interface traffic is measured separately and can exceed payload
admission. The controls do not cap protocol overhead, hidden provider/Telethon
retransmissions, authentication, MongoDB or status traffic. They are not host
network shaping and do not reserve capacity against other applications.

<details>
<summary>Native torrent allocation and very low rates</summary>

For a finite limit, one aggregate Python participant and each active aria2
process receive a share. With one torrent process, its native allowance can be
half the configured total even when Python is idle; unused shares are not
borrowed. Unlimited avoids these partition caps.

Telegram uploads retain durable 512 KiB parts. At an unusually low 1 KiB/s cap,
admission for a complete part can take about 512 seconds before provider work
starts. Smaller scheduling slices do not remove that startup delay. HTTP body
chunks can be split, but a low setting is not a promise of smooth or immediate
progress. Choose sensible host-measured rates and keep cancellation available.

</details>

## Device upload receipts

Browser uploads use **8 MiB** resumable chunks and send the next chunk while the
server saves the previous one. Live progress counts sent bytes; acknowledgement follows server write, checksum, synchronization and
MongoDB receipt commit. New files need no whole-device prehash; resumed files
verify acknowledged chunks. Writes, hashing and receipt commits run off the HTTP
event loop. Disconnect drains an active commit before releasing its lock.

Device receipt and Telegram dispatch are separate stages. More bots cannot
improve the device uplink or bypass a proxy. Compare device progress with HTTP
received traffic and server load; a server-local benchmark excludes the viewer's
route. See [transfer durability](architecture.md#transfer-pipeline).

New receipts avoid redundant offset/snapshot requests. Payload slots are released
after the last acknowledged chunk; at most two completion requests run separately
so verification can overlap the next device file. One upload selection finishes
sending before the next one starts. Slow disk, database commits, staging pressure and the uplink can still
limit intake. [Receipt admission and durable handoff](architecture.md#transfer-pipeline)
describe the worker, storage-reservation and commit boundaries.

### Browser progress and health checks

The owner interface checks progress and health less often when idle. Each
interval starts after the previous response, preventing overlapping automatic
requests; upload sending, completion and retry keep their own schedules.

| Check | Work in progress | Healthy idle tab | Healthy idle hidden tab |
| --- | --- | --- | --- |
| Transfer jobs | 1.5 seconds, 5 seconds in a hidden tab | 30 seconds | 60 seconds |
| Server readiness | 5 seconds | 30 seconds | 60 seconds |

Active jobs, deletions, receipts and remote-request recovery are checked every
5 seconds in hidden tabs. During a known connection issue or admission pause,
readiness is checked every 5 seconds in a visible tab. The Backups page and the
rest of the interface share one readiness reading. Returning to the tab refreshes
promptly; simultaneous focus/visibility events share a request. Explicit actions
do not wait for the idle interval. Browser throttling and network latency can
delay updates.

When the server cannot be reached, the page keeps its files on screen and shows
**Reconnecting…** after two failed checks. Checks and list refreshes then wait 3
seconds, doubling up to 60 seconds, and resume at once when the browser is back
online.

Job replies retain final records/history-clearing notices for reconciliation.
Work started elsewhere may take the idle interval to appear, but the server
checks admission on submission. Accepted server jobs continue without the page;
device sending still needs it. [Transfer stages](architecture.md#transfer-pipeline).

### Remembered folders

The browser keeps the last **20** listings in memory. Opening one again, or going
Back to it, shows its rows at once and then checks them with the server. Resting
the pointer or the keyboard focus on a folder for 100 ms loads it ahead of time.
Any change to your files and signing out clear these listings. A refresh loads
the first rows and the open page; other pages load again when you visit them.

### Navigation during uploads

The browser coalesces transient sent-byte display updates into **250 ms** ticks.
Acknowledged offsets, state changes, errors and cancellation remain immediate;
this display cadence does not limit upload bandwidth. Acknowledging a chunk
saves its changed recovery record synchronously. Migration, history retention
and cross-tab history reconciliation use the full recovery path when needed.

Receipt completions share a **1.5-second minimum jobs-request start cadence**;
explicit refresh and retry actions remain immediate. Breadcrumbs come with the
listing. Until it arrives, the page shows the folder names it already knows.
Upload-driven listing refreshes reuse share badges; metadata changes and manual
refresh invalidate them.

Directory reads and JSON serialization run off the HTTP event loop. Performance
totals reuse the same committed catalog snapshot; a commit or reload invalidates
them. Frequent owner status reads use the latest backup observation loaded at
startup and updated by publication, while explicit backup history still queries
MongoDB. If that optional startup read fails, status reports no backup observation
until publication observes one; opening the catalog can still succeed. These
policies reduce repeated work; network, proxy, database and disk latency can still
delay requests.

Single-document uploads reuse the identical whole-file and document digest.
Persisted receipt verification and send-time integrity checks still run; durable
offsets continue to require synchronized bytes and a MongoDB receipt commit.

## Upload pipeline and smaller splits

| Control | Startup default |
| --- | --- |
| Concurrent uploads per bot | 1 |
| Outstanding 512 KiB upload RPCs per document | 4, growing to 6 while parts succeed; two of the account's requests stay free for reads |
| Extra connections for documents over 10 MiB, per storage account | Up to 2; closed after a minute without uploads |
| Gap between sent messages, channel-wide | Starts at 1 second and [adapts](architecture.md#account-identity-and-selection) |
| Concurrent account media/metadata RPCs | 8 |
| Account part/metadata pacing | 48 requests/s |
| Combined upload/download operations per account | 3 |
| Waiting origin operations, installation-wide | [256–4,096](#sizes-for-your-server) |
| Preferred document split (owner setting) | 2000 MiB, with [automatic parts](#automatic-parts); choose 1–1999 for a fixed size |

These count origin operations/RPCs, not viewers or whole files. More queue space
permits longer waits, not throughput. Rate limits are protective application
ceilings, not Telegram entitlements; provider waits take precedence.
The governor retains these configured ceilings, apart from the preload CPU cap;
per-account feedback can temporarily reduce effective Telegram capacity. Pacing
and queue size keep their configured values. The Main Bot and storage clients
use the same account request settings for scheduled document reads, upload
parts and metadata lookups. The Main Bot's native download fallback paces file
payloads at Telethon's progress callbacks.

<a name="automatic-parts"></a>

One bot sends much slower than a server can. With the standard split size,
TGDrive therefore divides a file from 256 MiB into two to four parts of at least
128 MiB, one for each healthy storage account. A 1 GiB upload on a server with
2 CPUs and 11 bots:

| Parts | Time to Telegram | Speed |
| --- | --- | --- |
| 1 | 67.5 s | 127 Mbps |
| 2 | 40.6 s | 212 Mbps |
| 4 | 24.6 s | 349 Mbps |

More parts did not help: with 512 MiB, eight parts were slower than four. A drive
with one storage account sends whole documents, as before.

<details>
<summary>Splits, Premium and tuning tradeoffs</summary>

Smaller parts can engage more slots but add messages, manifests, retries and
boundary setup. Pipelining can improve one document without splitting it.
All new documents stay within 2000 MiB, including Premium. Larger files use
ordered parts; journaled plans are never re-split by a new preference. Staging
and catalog-record bounds still apply.

Ready Premium clients are preferred for parts and payload windows, with eligible
bot fallback when busy, cooling or unhealthy. Dispatched parts retain their
sender on retry. Premium is a potential speed benefit, not a larger TGDrive file
limit. [Telegram's file documentation](https://core.telegram.org/api/files) describes
Premium throttling differences; TGDrive has not measured a live Premium multiplier.

Per-account schedulers back off on provider waits and recover within configured
ceilings; the governor does not raise unrelated limits from aggregate bytes.
Never rotate identities around provider waits.

</details>

## Archive work

ZIP creation stores entries without recompression to keep CPU use low. Extraction
stages the source and decoded files on the server before uploading outputs, so it
uses server disk and Telegram bandwidth. Native decoding runs outside the main
application process. One archive or PDF job for each CPU core can run, on their own
limit, so they never hold back uploads. They share staging admission with other transfers.
Single compressed files have no trusted expanded size; their disk reservation
grows in 8 MiB steps as bytes arrive, with a free-space check before each write.

Solid 7z/RAR entries are consumed sequentially, avoiding a separate decompression
pass per file. Memory, CPU, output and metadata limits keep unusual archives
bounded; they can also reject valid archives with expensive dictionaries. See
[supported formats](guides/files.md#create-zips-and-extract-archives) and
[exact resource limits](api.md#archive-jobs). No archive throughput target
has been measured.

## Fonts

Names in basic Latin use one small font. Extended Latin, Greek and Cyrillic letters
come from four parts of Inter (38 to 104 KB each); a browser downloads a part only when
a name uses its letters. Other scripts use the device's own fonts.

## Video controls and startup

TGDrive's custom Movi player keeps controls available through loading, buffering,
seeking and errors. It uses browser WebCodecs or software decoding through
WebAssembly (WASM). A file playing in a browser's native player does not establish
that this separate pipeline can decode it smoothly. **Try again** and
**Download Original** remain available for slow starts or unsupported files.
[Player controls](guides/files.md#open-preview-and-download).

Unknown-duration HTTP media stays subject to network scan limits, including on
localhost; a duration may remain unavailable. Closing the preview also closes
its owned background duration scan. This is separate from bounded server
read-ahead and does not promise fast startup for every container or codec.

The waiting copy follows the player's engine, opening, track-preparation,
buffering and seek phases. Retry appears on an explicit error or a sustained
wait without byte/playback progress; a separate playback deadline still permits
retry when arriving bytes do not make the decoder usable. Source and seek
changes reset that wait tracking.

The player's script, its engine, the stored poster and the first 1 MiB of the
video load at the same time. That first range also tells the player the file size,
so a normal start needs no separate `HEAD` request. If the early request fails, or
brings no answer within 5 seconds, the player asks on its own as before. Playback
never waits for the poster. A poster that arrives late still appears if the video
has not been started or moved yet.

The build leaves Shaka Player and dash.js out of the player. They play segmented
live streams, which TGDrive does not have. This halves the player's script.

The animated waiting status shows measured bytes received and current delivery
speed when available. Bytes include repeated reads/seeks, not a whole-file
completion percentage. The compact strip keeps retry inline and omits zero-speed
text; advancing frames clear stale waits. The player uses the selected track's
frame rate to distinguish an expected gap in sparse footage from a freeze.
Timeline ranges estimate the browser's buffer separately from server cache.
A whole-file preload is optional.

The wait debounce checks for a new picture after 1.25 seconds or after the
expected interval between frames, whichever is longer. A confirmed freeze
holds scheduled audio and the playback clock. Fetching and decoding
continue until the coordinated readiness gate can resume both. The renderer
gets a fresh frame deadline when it restarts. When sound and picture are
bound, the refill keeps queued pictures following the last displayed frame.
Pausing during a wait keeps the playhead at the paused position as data
arrives. Advancing pictures clear the wait. A hidden desktop tab can keep playing audio while
it suspends picture rendering. A phone pauses the video instead, unless
picture-in-picture is open. Neither triggers a picture wait. On return,
the player gives the renderer a fresh deadline. Picture-in-picture still
requires advancing pictures. Intentional pauses and seeks, audio-only playback
and completed video tails remain independent.

A device can also show new pictures and still fall behind the sound. TGDrive acts
once the picture has been more than half a second late for two seconds. Time spent
waiting for the player to refill counts, because the picture is still late then.
The first time, the picture jumps ahead to the sound. If it falls behind again
within 30 seconds of steady playback, sound and picture pause together until they
line up. The next time, TGDrive stops correcting and says that the device can't
play the video smoothly. It shows the same message at once when HEVC at 1080p or
above is decoded in software. Pauses, seeks, hidden tabs, sparse footage and speeds
other than 1× never trigger a correction. This replaces the pinned player's own
correction, which leaves the sound running when the device cannot keep up.

If the browser player has no decoder for a video's audio track, the picture plays
without sound and a notice names the codec. Choosing another track restarts sound
and picture together from the same place.

Video-only files apply decoder backpressure rather than reading ahead for a
nonexistent audio track. At end-of-file, both decoding paths drain pending
pictures before reset; software decoding submits end-of-input through WASM to
preserve delayed B-frames. Audio-only video containers do not wait for pictures.
Closing/replacing the player removes listeners, recurring timers and playback
resources. Cached delivery still needs a device capable of decoding the file.

### Seek and chapter previews

The pictures on the seek bar and on chapter cards come from the video's stored
**Storyboard**: one JPEG with up to 100 small pictures, made at upload. The
player never reads or decodes video to make a picture, so hovering costs no
bandwidth from Telegram and no decoding time.

The browser requests the sheet once per opening, after playback starts or when
the viewer first points at the seek bar or opens the chapters. Opening a video
never waits for it. Closing the viewer cancels the request. A sheet is at most
1 MiB, and the browser keeps one decoded copy of about 14 MB until the viewer
closes.

A video without a usable sheet shows only the time and the chapter title. This
covers videos under 15 seconds, sheets that could not be made or loaded, and
files whose previews have not been [regenerated](thumbnails.md#rebuild-existing-thumbnails).
Share links, embeds and the public demo use the same request with their own
access checks.

### Browser playback buffer

The custom player fetches compressed bytes independently of the small decoded
picture queue. Its speculative byte target represents **90 seconds at the file's
average byte rate**, or the declared container bitrate when that is higher.
Demuxer cursor jumps during pauses, seeks and metadata reads cannot inflate this
target. Required demux reads can exceed it so variable-bitrate sections still
receive the bytes they need. Once filled, speculative fetching resumes below
75% of the byte goal.

The source starts with at most **32 MiB** and grows to meet that time goal as
bitrate information becomes available. Its memory ceiling is one-sixteenth of
the browser's approximate `navigator.deviceMemory` hint, bounded to **32–512 MiB**:

| Reported device memory | Compressed source ceiling |
| --- | --- |
| 1 GiB | 64 MiB |
| 2 GiB | 128 MiB |
| 4 GiB | 256 MiB |
| 8 GiB or more | 512 MiB |
| Hint unavailable or invalid | 128 MiB |

The hint is rounded/privacy-limited and unavailable in some browsers; it is
**not free RAM**. The ceiling is not allocated upfront and does not cover decoder,
GPU, WASM or transport memory. Growth preserves cached bytes, offsets and stream
state. During growth the old and new allocations can temporarily coexist until
garbage collection. If allocation fails, playback retains the working buffer and
reduces its ceiling for this opening instead of retrying larger allocations.

Software and lower-resolution mobile decoded-picture targets also account for
estimated RGBA bytes, using 64 MiB on mobile/low-memory devices and 128 MiB
otherwise, while retaining the minimum coordinated-resume cushion. The existing
high-resolution WebCodecs calibration is preserved. These are queue targets,
not a total tab-memory limit: codec references, WASM, audio, graphics surfaces and
temporary copies remain separate. WebCodecs statistics do not claim verified
hardware acceleration; the browser can decode through software internally.

Pause-time demuxing aims for a small resume cushion: five seconds of audio and
60 video packets, subject to the existing packet count and a 16 MiB
compressed-packet target. The packet that crosses a byte limit is retained.
Sparse/interleaved tracks can exceed the time target before both track goals
are satisfied. The HTTP source can still fill its separate read-ahead window;
pausing does not discard bytes already downloaded.

For longer videos, the time goal uses at most 80% of the allocated window to leave
transport/compaction headroom. Very high bitrate files may still retain less than
90 seconds on a constrained device. Clips up to two minutes that fit the device
budget can cache completely. Non-range origins select sequential storage before
writes and do not grow it during writes. Range requests scale with the byte goal, up to
8 MiB; one upcoming response can already be in flight when fetching pauses.
Neither a request size nor the decoded frame queue is the playback buffer goal.

At speeds other than 1×, enhanced playback accounts for the pitch-preserving
audio processing delay when aligning the picture with the sound.

Seeking inside retained source bytes reuses them while decoding from a suitable
keyframe. A seek outside the retained window cancels the previous range reader
and waits for it to finish before starting the new range. If a range request to
TGDrive loses its connection during playback, the player retries from the
missing bytes. If an HTTP 429 or 503 response includes a valid `Retry-After`,
the current range waits before retrying. A seek can cancel that range and
request the bytes it needs. Repeated failures can still interrupt playback.
Closing the preview cancels its source requests. This is browser memory, separate from the
server cache and manual whole-file preloads. This is a byte-based target, not a
strict 90-second limit measured from the displayed frame. Retained packets,
variable bitrate, required reads and in-flight responses can extend coverage.
The grey timeline shows approximate loaded coverage; hovering shows a stored
picture and the time without adding a second filled range that could resemble a
buffer. Neither the grey range nor a picture guarantees decoded readiness.
In TGDrive v2.3, reading an index at the end of a video leaves the timeline
estimate based on the bytes retained in the browser's source window.

## Delivery edge cases

### Browser transport with a full cache

A ready cache removes origin payload work, not viewer transport. Browser HTTP/3
can differ from curl/Python HTTP/1.1 or HTTP/2. TGDrive clears alternative-service
advertisements by default. Check [proxy configuration](operations.md#http-delivery-and-proxy-configuration)
before attributing
warm-cache stalls to Telegram or raising budgets.

### Distant video seeks

Compressed read-ahead counts only bytes inside the current source window.
Moving to a distant position must fetch its first range even while the demuxer
still reports its old read position; skipped file bytes are not buffered data.
Short requests made while locating a keyframe fall back to normal range delivery
if the first byte takes more than six seconds or progress stops for 15 seconds.
Both paths validate the response's byte range before using its data and honor
server-provided retry delays. A newer seek cancels the previous keyframe request.
The loading overlay shows time spent waiting and bytes received for that seek,
rather than repeating a cumulative count from earlier playback. It remains a
waiting state until actual playback frames advance. Source delivery, codec/device
support and decoding still affect seek latency.

### Diagnosing playback waits

Original playback streams the uploaded bytes at their stored resolution. The
player can identify a browser-reported offline state, Telegram work queued by
TGDrive, HTTP delivery errors, and observed delays in decoding or browser
rendering. When source data is estimated to be available at the playhead and
there is no delivery wait or specific cause, the player says it is waiting for
the next video frame. When delivery stops, it says it is waiting for video data.
The report keeps separate times for setting up the player and opening and
preparing the media, along with any observed startup problem. It also keeps
the durations of the two most recent buffering or seek waits. For the latest
wait it records the playhead position, estimated source buffer, and decoded
video available when that wait began. It also says whether video is decoded in
software, how far the picture is behind the sound, the most it has been behind,
and which corrections ran. This evidence stays available after playback resumes.
Codec names come from a fixed list, so a report never repeats text from the file.

If the focused, visible browser delays animation callbacks, the player can use
a timer to present frames until normal callbacks recover. This uses the same
decoded frames and playback clock.

The file grid can request up to six visible thumbnails at once. The server loads
two for each CPU core at a time from Telegram, at least 4 and at most 32; images
already on its disk or in RAM do not wait for one of those places.
An authorized thumbnail or poster with a matching weak or strong ETag returns
304, so reopening a folder can reuse the browser's copy.

On desktop browsers reporting at most 4 GiB of device memory, the enhanced player's
WebCodecs path budgets queued decoded pictures against 64 MiB. A 1080p,
24 fps track targets up to eight queued pictures. High frame rates retain
enough pictures to resume playback. Decoder internals, browser processes and
the compressed source cache have separate memory costs.
