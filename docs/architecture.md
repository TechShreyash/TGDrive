# How TGDrive works

[Docs home](README.md) · [API reference](api.md) · [Performance](performance.md)

This guide explains where data lives, how work survives interruption and how
TGDrive prevents conflicting writes. For everyday actions, use the
[user guide](README.md#use-tgdrive); for a failed drive, start with [recovery steps](backup-recovery.md).

| Question | Read |
| --- | --- |
| What stores my files and settings? | [Short version](#the-short-version) · [Catalog and identity](#authoritative-data-and-identity) |
| What happens during startup or a restart? | [Lifecycle](#lifecycle) |
| How are Telegram accounts managed? | [Account selection](#account-identity-and-selection) · [Connection management](#connection-management) |
| How do uploads become saved files? | [Transfer pipeline](#transfer-pipeline) · [Retries](#bounds-and-retries) · [Cancellation](#cancellation-and-destination-changes) |
| How are reads, history and backups handled? | [File responses](#telegram-transport-and-file-responses) · [History](#finished-history) · [Backups](#database-safety-copies-and-security) |
| Where is the code? | [Components](#components) |
| How do readers and thumbnails stay bounded? | [PDF and ZIP preview internals](#pdf-and-zip-preview-internals) · [Thumbnail rendering internals](#thumbnail-rendering-internals) |

<details>
<summary>All sections</summary>

- [The short version](#the-short-version)
- [Components](#components)
- [Authoritative data and identity](#authoritative-data-and-identity)
- [Lifecycle](#lifecycle)
- [Account identity and selection](#account-identity-and-selection)
- [Connection management](#connection-management)
- [Demo access boundaries](#demo-access-boundaries)
- [Transfer pipeline](#transfer-pipeline)
- [Telegram transport and file responses](#telegram-transport-and-file-responses)
- [Media and performance](#media-and-performance)
- [PDF and ZIP preview internals](#pdf-and-zip-preview-internals)
- [Thumbnail rendering internals](#thumbnail-rendering-internals)
- [Database safety copies and security](#database-safety-copies-and-security)
- [Diagnostic history](#diagnostic-history)
- [Independent channel backup contracts](#independent-channel-backup-contracts)
- [Selective PDF resources](#selective-pdf-resources)

</details>

## The short version

```mermaid
flowchart LR
    Browser <-->|Files and API| Server["TGDrive server"]
    Server <-->|Stored file bytes| Telegram
    Server <-->|Catalog and durable work| MongoDB
    Server -.->|Encrypted recovery files| Telegram
```

**Telegram holds file bytes; MongoDB holds the catalog, settings and saved work.**
The catalog maps files/folders to their Telegram messages. Local persistent storage
holds keys, sessions, unfinished upload bytes and disposable cache. Background
backups send encrypted recovery files to Telegram; they exclude unfinished bytes.
The MongoDB connection negotiates zstd or zlib compression where supported.
Selected thumbnail and preload catalog rechecks share a process-local pacer to
reduce competition with browsing. This is not a global database-operation cap
or a reservation of capacity for owner requests.

`core/sizing.py` is the one place that decides sizes. It measures CPU cores, memory and
the task limit, including container limits, and every pool, cache and queue asks it.
[The sizes](performance.md#sizes-for-your-server).

Blocking work runs in three separate groups of threads: one for database reads,
disk and other short work, 4 threads for job and settings writes, and one group for
password hashing. Only one catalog write runs at a time, so waiting writes stay in
their own group and do not hold up reads. MongoDB allows a connection for each thread
that uses it. Decryption and checksums of 512 KiB or more get one thread per CPU, at
most 32, so they use more than one CPU core. With one CPU they stay on the event loop,
because a thread would only add work. Threads and connections start only when they are
needed.

`core/helper_memory.py` hands out memory to FFmpeg, archive, PDF and torrent programs.
A program starts when its share fits the budget and the server has that much free
memory. `core/heap.py` limits the memory arenas of the C library and returns freed
memory to the server.

Run **one installation and one FastAPI worker per drive**. Background work runs
inside that process without Redis or a separate task broker. Accepted server
jobs continue without the browser while TGDrive stays running. Here, **durable**
means work has been recorded for recovery; resuming an upload can still need its
local staged bytes.

## Components

<details>
<summary>Code map</summary>

Backend packages are grouped by responsibility under `tgdrive/`. Import concrete
modules from their owning package; package initializers do not load services.

| Package | Responsibility |
| --- | --- |
| `core/` | Configuration, lifecycle (`DriveAdmission`), concurrency (`SingleFlight`, `ResizableSemaphore`, `owned_worker`), worker threads (`workers.py`), volume check (`container_storage.py`), security, errors and deployment policy |
| `web/` | Application factory, route admission (`admission.py`), HTTP routes (`api_v1.py`, `reader_progress.py`, `transfer_api.py`, `media_streaming.py`, `archive_delivery.py`, `thumbnail_api.py`, `file_requests.py`), schemas, guards, share links, starting page and stop (`service_gate.py`), proxy and visitor addresses (`client_address.py`), direct lookup of fixed paths (`routing.py`) and compression (`compression.py`) |
| `storage/` | Catalog facade (`mongo_store.py`), fenced `CatalogSession`, `PortableCatalog`, schema/domain collaborators (`catalog_*.py`), `reader_progress.py` and file-part records |
| `telegram/` | Client pools, origin admission (`origin_admission.py`), channel state, account identity, Main Bot lifecycle (`main_bot.py`), bot commands/mode and best-effort chat progress (`bot_chat.py`) |
| `transfers/` | Typed lifecycles (`lifecycle.py`), `TransferHistoryStore`, concurrent `WorkspaceChildRunner`, durable jobs, upload receipts, staging, split uploads, URL/torrent/archive imports and cleanup of old history and ended uploads (`maintenance.py`) |
| `media/` | `TelegramMediaPort` (`port.py`), `BlockCache`, 1..N range delivery, shared cache, scheduling, previews, readers and thumbnails |
| `webdav/` | The `/dav/` address for rclone and file managers: app passwords, request XML, reads and writes by name, and the files that are not in the catalog yet |
| `settings/` | Managed preferences, `ConnectionVerifier` connection management and Premium login |
| `recovery/` | Complete database backups, their schedule and background checks, staged snapshots and website archive restore |
| `replication/` | V2-only independent channel copies, metadata-only journal and recovery activation |
| `observability/` | Resource metrics, traffic, history, performance endpoints (including staging/disk stats) and time spent in the database, locks, threads and event loop (`server_timings.py`) |

Frontend canonical seams live in `website/src/`: `app/location.ts` (URL/history sync),
`shared/usePolledResource.ts` and `shared/useFreshnessClock.ts`, `features/files/driveListing.ts`
(plus split `ActionDialog` modals), `features/previews/ReaderProgress.ts`,
`features/previews/video/{PlaybackStatusEngine,MoviPlayerAdapter}.ts`,
`features/performance/*Tab.tsx`, and `features/transfers/{TransferProjection,transferPorts}.ts`.

`server.py` launches the container's web application. Initialization runs in the
application lifecycle; administration and recovery use the website. The frontend
and test layout is described in the
[repository map](development.md#repository-map-and-test-map).

</details>

## Authoritative data and identity

**MongoDB holds the catalog and answers catalog queries.** Normal folder browsing
reads pages rather than retaining a whole-drive catalog. **Channel Replica** and
**Recovery Activation** run exclusively on V2 SQLite-staged snapshots on disk,
while bounded manifest compatibility decoding remains only to reject obsolete
V1 inline records and schema-4-to-5 MongoDB startup upgrades remain supported.
MongoDB also caches frequently used data in its own memory. Collections hold nodes (with
ordered file parts), shares, operation IDs, jobs and receipts, deletion intents, private settings and
sessions, backup records and the runtime ownership lease.

Password-protected shares store an Argon2id hash in the catalog and its
recovery snapshots. Each unlock cookie signs the share token, expiry, and
current password hash. Access checks validate the cookie and share scope on
each request, so changing the hash or revoking the link invalidates access.
See [Media and performance](#media-and-performance) for how downloads repeat
this check without a database lookup per block.

TGDrive has no configured item-count quota. Catalog size depends on names,
search tokens, file parts, indexes and retained work; database and recovery
resource limits still apply. Use provider quota monitoring rather than a fixed
files-per-tier estimate ([MongoDB setup](setup.md#1-prepare-mongodb)).

| Query | How MongoDB answers it |
| --- | --- |
| Folder page | Index on parent, trash state and the sort field. A jump skips over index entries from the nearer end and reads only the items of its page; with a type filter sorted by size or date it also reads the items it skips |
| Sorted Starred or Trash page | Partial index on the listing flag, item kind and selected sort. The first page and continuation use the same order. |
| Duplicate name | Unique index on parent and case-folded name |
| Location, breadcrumbs, share scope, Trash state | One `$graphLookup` up the parent chain |
| Search | Indexed word-start tokens; ancestry resolved in one batched `$graphLookup`; at most 1,000 matches ranked. They are the first ones in the index, so a common word costs no more than a rare one. If there are more, names that start with the query are added from an index on names |
| Drive totals | Counters updated inside each write transaction; after trashing or restoring more than 5,000 items at once they follow within seconds. The first start of a version that counts differently counts them once again |
| Old deletions, folder preparations, expired links | TTL indexes remove them after 7 or 30 days |

Trashing or restoring a folder updates that one document; items inside are
hidden through it. Trashing also revokes links in the subtree, found from the list
of links or, for a drive with many links and a small folder, from the folder.

The time this takes does not depend on the folder's size. The transaction counts at
most 5,000 items for the totals. With more it only raises `totals_pending` in the
catalog document. A background thread (`storage/catalog_totals.py`) then counts the
drive from the indexes in one snapshot and adds what is missing. Changes counted in
the meantime are steps too, so the totals end exact; another large change repeats
the count. The mark survives a restart. An older version ignores it, and its totals
lack that folder until this version counts again. Only the owner's statistics use
the totals.

Permanent deletion is [accepted at once and removes the subtree in
batches](#permanent-deletion-intents). A selection is checked, named and
saved as one set, so its size does not change the number of database requests.

The process remembers folders, recently used file records and the list of pending
deletions between changes (`storage/catalog_cache.py`). Only the owner of the
database changes the catalog, so these stay correct under four rules:

- A commit first marks its state as changing and then drops what it changed. An
  older read that finishes later is never remembered.
- After a commit with no answer, nothing is remembered and changes wait until
  MongoDB shows what was saved.
- Nothing remembered is used while ownership is uncertain, or in a transaction that
  already changed an item.
- A shared-folder answer counts only if nothing changed while it was read.
  Otherwise the request starts over on one MongoDB snapshot.

Revoking, trashing and moving therefore apply to the next access check, as before.

The process also remembers which items have links, up to 10,000 links; above that it
looks up the items of each page. This only draws the "Shared" label in the owner's
listings. Access checks always read the link itself.

Search hydration and shared-folder pages read one MongoDB snapshot per request,
so their scope checks and returned records use consistent state. Separate page
requests can observe later catalog changes.

- Paths use stable item IDs: moves and renames retain identity.
- Names are Unicode-normalized with case-insensitive sibling uniqueness.
- Files reference one Telegram document or ordered parts with
  offsets, sizes and checksums. Public listings hide those locations.
- Schema version 5 tracks revision and commit generation.

A schema 4 database from TGDrive 2.0–2.2 is upgraded in place at startup, before
the drive opens: a gzip safety copy is written to `DATA_DIR`, the 2.3 fields and
the encryption-key check are added, and the schema version is
raised last, so an interrupted upgrade resumes on the next start
([upgrade steps](operations.md#upgrade-from-22-or-earlier)). Telegram parts without a
nonce are read as plain bytes. Restoring a recovery file or activating a channel
copy still requires schema 5.

### How a write becomes visible

1. Open a MongoDB transaction and prove ownership. This locks the ownership record,
   so no other instance can take over before the transaction ends.
2. Make the change with targeted updates, bump the generation and commit with
   majority acknowledgement. Unique indexes enforce active sibling names. MongoDB 8
   receives the updates, the revision and the totals as one command.
3. Readers see the change once MongoDB commits it.

A failure aborts the whole transaction, including every step of a batch. A brief
conflict or a database failover repeats the change for up to 20 seconds. After an
uncertain acknowledgement TGDrive first looks up whether the change was saved, so it
neither repeats nor loses it. Retrying with the same operation ID stays safe.

Jobs, receipts, sessions, settings and backup records change one document at a time.
On MongoDB 8 this takes one command with two ordered statements: the first fails unless
this instance owns at least 15 more seconds of its lease, and then the second does not
run. Startup checks that the server really refuses. Older servers use a transaction.

## Lifecycle

| Event | Behavior |
| --- | --- |
| Startup | Open the web port with a starting page, validate required MongoDB configuration and connectivity, acquire ownership, initialize a pristine database or load the existing catalog, start clients/jobs |
| Invalid/unreachable MongoDB | Reject startup; saved local recovery settings do not bypass database access |
| Missing catalog with prior state | Preserve it for explicit owner recovery; never replace it with an empty drive |
| Database outage | Refuse changes; renew ownership and continue when MongoDB answers |
| Another instance took over | Refuse changes, then stop so the restart policy starts a new process |
| Shutdown | End media streams, persist interrupted work, stop writers, release database ownership, then close Telegram and local files |
| Reinstall | Reuse the same MongoDB database and deployment identity |

The ownership lease is a renewable lock that permits one installation to write. It
renews in the background, without waiting for running changes, and is checked inside
writes. An expired lease can be renewed while the record still names this instance,
because a takeover always replaces that name. A new process waits up to 65 seconds
for the previous one, both for this lease and for the lock on `DATA_DIR`. After a crash
it waits about 20 seconds: the free lock on the same `DATA_DIR` proves that the process
named in the lease has ended, so the lease is shortened. Until the
drive is open, the container answers `/healthz` with `starting`, shows a page that reloads itself, and answers every other request
with `503` and code `STARTING`: nobody can sign in or reach a share before
ownership and recovery state are known. Saved sign-ins are read again after
ownership is acquired.

Slow Telegram logins do not keep the drive closed. After 10 seconds the catalog
opens and the storage accounts keep connecting in the background. The Main Bot
always starts in the background; bot imports begin once it is ready.

A stop gives open requests 10 seconds. Media streams end after 2 seconds, and
players ask for the rest from the next process. Ownership is released as soon as
the last writer has stopped.
Recovery of unfinished uploads still requires their local staged bytes.
The reconnect loop retries Telegram startup when the storage connection or main
bot is unavailable. A Main Bot lifecycle failure leaves the drive ready when
storage is already available. `MainBot` (`telegram/main_bot.py`) owns that
lifecycle. It starts the bot, checks its storage channel permissions before it
listens, follows a token saved in Connections, and reports the status shown there.
A new token for the same bot keeps the instance and its pending imports. Before a
different bot replaces it, or it is turned off, `BotMode.retire()` stops intake,
cancels its imports and removes its temporary copies while it is still connected.
The change is saved first, so a failed save cancels nothing. Retries reuse the bot instance and registered handlers.
A failed attempt waits 30 seconds, or longer when Telegram asks for it; the
bot's first one waits a second.
Automatic initialization runs only under the ownership lock and refuses saved
drive records or recovery state. The catalog, channel binding and initial
connection settings commit in one transaction. The first catalog open checks the
indexes. Those initial connections are active in the same process.
All drive state, including the independent backup journal, lives in MongoDB.
The same environment and `MONGODB_URI` on another server reopens the same
drive with its backup channel configuration and copy progress.
MongoDB holds the drive identity. When MongoDB lacks a catalog, startup
[checks the backup pin](#database-safety-copies-and-security) to route to
recovery or initialize a new drive. Successful initialization clears the
earlier discovery error from current status and retains it in backup activity.
An existing catalog remains available for metadata operations during a Telegram
outage.
To start over on purpose, [start a new drive](backup-recovery.md#start-a-new-drive).

Full archive recovery runs from the website. After authentication and archive
validation, it pauses writers, reacquires exclusive MongoDB ownership and
atomically restores an empty or untouched initial drive. Successful recovery
revokes browser sessions; a service restart reloads saved credentials and state.

## Account identity and selection

Upload admission is first-in, first-out and selects least-active eligible clients,
preferring ready Premium slots with bot fallback. Uploads default to **one slot
per bot** (`TELEGRAM_UPLOADS_PER_BOT`); Premium clients keep one each. Uploads/reads share
account media/request budgets, channel pacing and persisted FloodWait deadlines.
Demand precedes queued preloads
without preempting running work. Download requests rotate their queued blocks
after each admission; see [shared-download scheduling](performance.md#shared-download-load-and-queues)
and [performance controls](performance.md#upload-pipeline-and-smaller-splits).

<details>
<summary>Identity, live limits and account failures</summary>

- Slots scale with connected accounts, independently of local I/O. Lower limits
  drain existing leases; higher limits wake eligible waiters.
- Upload preferences load from MongoDB before recovery and enter full backups.
- New documents use at most **2000 MiB**, including Premium; split preference
  `0` uses that same cap. Smaller preferences reduce part size.
- Initial lookup may prefer healthy Premium users. Independent payload windows
  bind the same immutable media through eligible accounts.
- Telegram's standard and Premium flood waits on metadata reads delay reuse of
  the reporting account. The pool can lease a different eligible account while
  the deadline is saved for restart. Startup restores saved deadlines before
  opening download leases.
- Stable account IDs survive bot-token reordering. A dispatched part retains its
  sender and request ID on retry; undispatched parts may change sender.
- Credential/channel failures quarantine the account and wake waiters. Reads try
  eligible accounts; dispatched uploads keep durable identities and report repair
  errors. Verified channel repair can re-enable live clients; save replacement
  credentials through Connections to reconfigure the running pool.
- An account that could not connect, or lost its channel access, is tried again
  after one minute, then at doubling waits up to one hour. A FloodWait on signing
  in is waited out first.
- A FloodWait on sending a message pauses sending through every account. It does
  not pause the reporting account's downloads.
- An upload that waited **5 seconds** for an account takes turns with needed reads,
  so constant read-ahead cannot hold it back. Open previews still go first.
- Messages start one second apart across the channel. With several healthy bots
  the gap shrinks by a fifth after every ten messages, down to a quarter second
  and never below one message per second per bot. A FloodWait doubles the gap, up
  to four seconds, and keeps it above the gap that caused the wait for an hour.

</details>

### Names and Refresh

<details>
<summary>Credential checks, cached names and retries</summary>

Startup fills missing names from authenticated accounts. **Connections → Refresh**
checks saved credentials/channel permissions through temporary sessions without
test messages. At most two checks run at once; repeated clicks share work. Transient
failures allow three attempts, respecting persisted waits. Cached names survive
failure; probes remain separate from socket health. Settings changes/shutdown
cancel obsolete checks.

</details>

## Connection management

Temporary clients check proposed credentials and channel permissions before
saving private settings atomically. A revision check prevents overwriting another
owner session's changes. Saved changes apply to the running client pool in
place (`ClientPool.reconfigure`), so unchanged clients keep their leases and new
ones connect without a restart. Adding accounts is allowed while work runs;
removing, disabling or replacing one requires settled jobs/upload receipts and
valid ownership. It does not require a Telegram database backup.

Pool health follows the configured account and its credentials across changes
in row order. The owner snapshot reports both the saved and applied revisions.
The browser keeps the newer configuration when a status read or save returns
late.

Secrets are write-only; omitted replacements keep saved values. Premium login uses
owner-bound five-minute in-memory challenges. Codes/passwords are not stored;
sessions enter private settings, never the browser. Cancelled, expired or unsaved
authorizations are revoked.

## Demo access boundaries

Demo mode keeps one shared drive with two session capabilities. A visitor signs in
with the usual password, or needs none with `DEMO_OPEN`. An optional separate demo
administrator password grants full access. Each kind of session is signed with its own credential-bound
key, so clients cannot promote a visitor cookie and credential rotation revokes the
corresponding access.

The page asks for a visitor session with `POST /api/demo/session` when it has no
session. That route is the only one that creates one, so crawlers, API clients, share
links and embeds stay without a session. A visitor session is proven by its signature
and expiry alone. TGDrive stores nothing for it, so a flood of visitors costs one
signature each and is limited per address. The key exists only while `DEMO_MODE` and
`DEMO_OPEN` are on, so visitor cookies end when the demo closes. With
`DEMO_OPEN` off, the default, visitors sign in with the usual password. Deployment-only demo administrator credentials are
excluded from saved bootstrap settings. See [authentication](reference.md#owner-authentication).

At startup, demo mode creates a catalog folder with reserved identity
`tgdrive-demo-files`. A request-scoped write policy reaches worker threads and
background jobs. MongoDB checks its current ancestry within each write
transaction, including ancestor operations that would remove or move protected
content. Upload and job controls also preflight destinations before work starts.
Durable jobs retain the visitor policy and restore it on resume while demo mode
is enabled. Full-access retries can explicitly replace that policy. This keeps
accepted work subject to the same sample protection after the browser closes
or TGDrive restarts.

The UI reads effective session permissions with uncached configuration, waits
for them before enabling management, and clears them when a session ends.
Once loaded, configuration refreshes preserve mounted settings drafts even on
failure; management stays disabled until the refresh succeeds. Authentication
errors are tied to the request's login generation, so a delayed response from
an older session cannot dismiss a newer login.
Protected changes return a dedicated error that opens a read-only popup.
Visitor steps and deployment limits live in [public demo mode](configuration.md#public-demo-mode).

## Transfer pipeline

Browser receiving and Telegram dispatch run independently. An **upload receipt**
records the device bytes the server has confirmed. Each completed receipt creates
a durable job without waiting for its batch. Device receives start at one
file and adapt between one and four; files below 8 MiB start three at a time.
Staging space and disk headroom gate admission.

Device slots stay within the active receiving scheduling group until its payloads
finish, then take the oldest eligible group (group ID tiebreak); concurrency
above one stays within that group. While the server saves one chunk of a file,
the browser already sends the next one. The server applies a receipt's chunks in
order, so at most two are in flight. An upload selection or folder
batch shares one group, while loose files keep individual UI rows. A new receipt
reuses the creation
response; existing receipts fetch their confirmed offset and checksums before
resuming. After the last chunk is acknowledged, the device slot admits another
file while a separate lane runs at most two completion requests. This overlaps
payload reception with verification and durable job handoff without unbounded
completion requests. Files retain their local source and tab-close protection
until the server confirms a job identity.

Browser receipts, URL and torrent imports, archive work, and bot downloads that
stage bytes use the same admission check. It publishes each claim on the event
loop before persistence or further work can yield. The receipt or job journal
retains the claim under its existing identity, and archive and torrent upload
children share their parent workspace's claim. If
the browser disconnects, TGDrive waits for the receipt worker to finish. An
uncertain database acknowledgement retains the file and reservation until
reconciliation or expiry. Job lifecycle writes also run in workers. Each job saves
on its own, and changes of one job that wait together share one write. A message is
dispatched only after its write is acknowledged. Job reads use memory while a write
is pending and expose the last acknowledged lifecycle state with live byte counts; a
new job is hidden until its first commit. Slow MongoDB can still delay admission and
state transitions.
An open page asks for the whole job list once and then only for changes. Each tab keeps
its own list in memory and starts again after signing in or when the server restarted.
Cancellation intent is saved before signalling workers; a rejected commit keeps
the prior state authoritative. Staged receipt bytes remain until completion is
acknowledged, including while its final job-state write is pending.

Display follows a browser-wide device-first boundary: while any local upload
still needs receipt, pending upload groups show device metrics or **Received**
for accepted files, with Telegram metrics hidden. Once all remaining local files
are server-owned, their Telegram metrics appear together. Telegram jobs run
throughout; this presentation boundary does not delay dispatch.

Batch ETA uses fresh per-file rates, falling back to a rolling measurement of the
batch's current-stage byte counter. File handoffs do not discard that measurement;
it expires after 15 seconds without byte progress. A stage switch, changed batch
membership/total or regressing counter resets its baseline. Restored snapshots
alone supply no observed rate. A byte-complete file publishing alongside other
uploads does not suppress their estimate. Blocking retries/errors and unmeasured
final confirmation/publication are excluded from byte-based ETA claims.

### From a browser to one drive file

1. Check the folder and save an upload receipt.
2. Receive fixed-size chunks into local staging. Keep offsets and checksums in memory.
3. Verify chunks, check the folder again and create or reuse one durable job.
4. Save the account, request identity and part plan, then send one Telegram document
   or ordered parts.
5. Publish the logical file once using its stable operation ID.
6. Save the finished job, report completion and release staging.

A receipt remembers a digest of its creation request, so a repeated creation cannot
open a second one. A lost response resumes at the acknowledged offset; reselected files must match
saved checksums, not just names and sizes. Fully received files finish verification
and enqueue after a completion-request disconnect; polling recovers their job ID.
The job's first durable record includes its staged path, destination, name and
upload identity. A repeated completion request returns that job, also after a
server restart.

An upload is accepted once every byte is staged, checked, flushed to disk and owned
by a saved job. The browser may be gone after that, so the staged file can be the
only copy. Accepted uploads continue after a restart, one after another in their
original order. They keep their operation ID, account and Telegram request
identities, so a file or message that was stored already is found instead of stored
again. The staged file must still have the accepted size and checksum. If it is
missing or changed, that upload is **Failed** and needs a fresh upload; the others
continue.

An upload that is still arriving continues after a restart as well. Its saved offset
names only bytes that the disk confirmed before the save:

- A planned stop flushes every unfinished upload and saves its exact offset, for up to
  10 seconds.
- While bytes arrive, the disk confirms them at least every 64 MiB, and the offset is
  saved every 10 seconds. After a crash the browser therefore sends about 10 seconds
  again, at any speed. Files up to 32 MiB skip this: after a crash they start again
  from their first byte.
- When TGDrive opens, it cuts the staged file to the saved offset and counts its space
  before it admits other work. The first request for the receipt then compares the kept
  bytes with their chunk checksums, once.
- If the disk refuses a flush, the offset returns to the last confirmed byte, because
  the system reports lost bytes only once.
- If the staged file is missing, shorter, changed or expired, the receipt ends as
  **Failed**.

The saved offset can be behind the one that the browser knows. `HEAD` returns the
server's offset, and a chunk with another offset gets `UPLOAD_OFFSET_CHANGED`, so the
tab reads the offset, checks its file against the kept checksums and goes on.

A tab whose receipt ended starts that upload again
itself: it reads the ended receipt's job, accepts a completed one, and otherwise sends
the file again with a new receipt, the same destination and the same folder upload. It
does so at most three times per file, then waits for **Retry**. The replaced failed job
is hidden in that browser. Other devices show it as sent again once the server has the
whole file.

Each saved row names the tab that has the file, and that tab holds a Web Lock for as
long as it is open. Other tabs show such rows as **Uploading in another tab**, with
their saved progress. They ask for the original file only after that tab is closed.

TGDrive saves only what this needs. A receipt is saved when it opens, every 10 seconds
while a long upload arrives, at a planned stop, and when it ends. A job is saved when it is created,
before each message can be published, after each part of a file with several parts,
when it must wait for a provider, and when it ends. Stages and byte counts between
those points are shown from memory. A database error while a job runs is temporary:
the job tries again, and a job that ended without a saved result is saved once
MongoDB answers.

| TGDrive stops | After the restart |
| --- | --- |
| While the browser is still sending bytes | The upload waits for the browser and continues at its saved offset |
| While the browser is still sending bytes, and the staged file is lost or damaged | The upload is **Failed**, its staging is reclaimed, and the file must be sent again |
| After the upload was accepted | The upload continues and stores the file once |
| After the file is in the catalog | The upload is **Completed** |
| After the upload had failed | It keeps its error, its staged bytes and **Retry**; a lost connection is tried again |

Receipt inspection takes the same per-upload lock as chunk writes, completion
and cancellation. Resolving a moved destination updates only the inspected copy.
Chunks need no database read: completion and the catalog transaction check the
folder. Expiry cleanup leaves staged bytes owned by an
accepted job for that job's completion/cancellation path.
Folder receipt admission reads the preparation and resolves the upload root and
file destination in one catalog snapshot. The receipt carries the accepted
group metadata through job handoff. Its destination ID remains stable if the
folder later moves.

Browser recovery metadata is saved per transfer, and finished-job dismissals per
job, so another tab cannot replace the whole recovery list. Malformed entries
produce a warning without hiding valid transfers. This metadata does not contain
the original device files; clearing browser storage or losing staged bytes can
still require selecting the originals again.

The rows are in `localStorage`. From 3,000 saved values on, further rows go to
IndexedDB (`largeRecoveryStorage.ts`), because `localStorage` ends at about 7,000
uploads. The page keeps a copy of those rows in memory and saves them in the
background. A Web Lock is granted only after the newest row was read, and released only
after all changes were saved. Without a working IndexedDB, rows stay in `localStorage`
until it is full, and a warning tells you to keep the tab open.

Device senders hold a per-transfer Web Lock through receipt handoff. When browser
recovery storage is available, a waiting tab reloads saved ownership before
sending, so it reuses an accepted receipt or job instead of creating another.
Cross-tab cancellation signals the current sender to stop, waits for its
in-flight work to drain, then cancels the latest
server identity. **Cancel All** and cancelling a folder send up to 100 of these
cancellations in one request, and each file keeps its own result. Web Locks are required for device sending; unsupported browsers
fail explicitly. The locks coordinate tabs in one browser origin, not other
devices, and closing a tab releases its lock. Server-owned work remains durable
independently of browser ownership. If recovery storage fails, keep the original
tab open: other tabs may not know its latest receipt or job identity.

| Signal | Guarantee |
| --- | --- |
| Full device progress | Bytes sent; handoff may still be pending |
| **You can close this tab** | All remaining uploads have accepted server jobs |
| **Completed** | Safe point for deleting local originals |

Database backups exclude unfinished staged bytes.

Receipt code: [uploads.py](../tgdrive/transfers/uploads.py). Browser handoff:
[transfers.ts](../website/src/features/transfers/transfers.ts),
[deviceUploadStatus.ts](../website/src/features/transfers/deviceUploadStatus.ts).

### Adaptive device upload concurrency

The browser measures aggregate payload throughput independently of Telegram slots.
Freed slots admit eligible files immediately; reductions let active files finish.

<details>
<summary>Controller thresholds</summary>

| Policy | Value |
| --- | --- |
| Start/range/reset after queue drains | 1 / 1–4 / 1 files |
| Files below 8 MiB | 3 at a time while no larger file is being sent; the measured limit for 30 seconds after pressure |
| Group order | Active receiving selection/folder group until its payloads finish, then oldest eligible group (group ID tiebreak) |
| Sample | 4-second HTTP PATCH payload windows; confirmed-byte fallback |
| Eligible window | Ready backlog; chunk requests, including the wait for their reply, occupy ≥70% of receive slots |
| Probe | After 2 stable windows (within 25% of baseline), add one file |
| Keep increase | Next 2 eligible windows gain ≥10% aggregate throughput |
| Degradation | Reduce after 2 nonzero windows below 65% of baseline |
| Stall | Reduce after 15 seconds without previously observed payload progress |
| Pressure | Network errors or HTTP 408/429/500/502/503/504/520–530 before handoff |
| Settle before another probe | 30 seconds after pressure/failed probe; 12 after success |
| Discard measurements | Hidden/paused, sample gaps or windows >12 seconds |

Waiting for first progress or a sent body's acknowledgement is not a stall.
Hashing, resume offsets and Telegram work are excluded. Authentication,
cancellation, checksum and storage failures do not lower the limit.
See [deviceUploadConcurrency.ts](../website/src/features/transfers/deviceUploadConcurrency.ts).

</details>

### Bounds and retries

<details>
<summary>Admission, retry identities and restart boundaries</summary>

- HTTP 429 pauses new device admission globally; 507 defers only that file.
  Both retain source/offset and retry after at least five seconds or the longer
  `Retry-After`. Unfinished browser batches have no count quota; finished browser history retains at most 30 tasks / 2,000 rows while keeping unresolved tasks.
- A network error, HTTP 408/502/503/504/520–530 or a 404 without TGDrive's JSON
  error pauses every device upload. Files stay queued while the browser asks
  `/healthz` after 2, 4, 8, 15 and then every 30 seconds, and at once when the
  browser reports a connection. The queue continues once the drive is open, however
  long that takes.
- One file retries those failures, HTTP 401, and for a known receipt HTTP 500 and
  `UPLOAD_OFFSET_CHANGED`, for about four minutes without further confirmed byte
  progress. Delays grow from 2 to 60 seconds, respecting a longer `Retry-After`.
  Time spent paused does not count. Each retry checks the server offset and verifies the original file's confirmed
  prefix; it also reconciles a lost completion response with the existing job.
  Confirmed byte progress or a manual retry resets the retry budget. Other
  conflicts and checksum mismatches need owner action. A creation whose reply was
  lost is repeated only after the server answers, with the same
  `client_request_id`, and gets the receipt that the first request opened. Other
  creation failures are not replayed.
- Signing out stops sending but keeps the files in the tab. They continue after
  signing in again.
- Uploads to Telegram automatically retry transient transport failures up to
  three times with 5, 15 and 45 second backoff (`retry_wait`). This covers device
  uploads and every import whose bytes are already staged: URL imports, torrent
  and extracted files, and finished ZIP or PDF outputs. The job persists
  `retry_at` and attempt count while waiting; cancellation interrupts backoff
  immediately, and exhausted or non-retryable failures use normal `ERROR`
  diagnostics. Source downloads and deletions keep their own retry state machines.
- Chunk requests time out after 60 seconds without increasing sent bytes or a
  server response. Progress renews that interval, allowing slow transfers to
  continue beyond 60 seconds in total. Resume HEAD and receipt JSON requests
  have 60-second request deadlines. Retry requires the tab and local source;
  closing the tab still requires reselecting the originals later.
- Folder preparation creates an atomic, repeatable tree; its files then succeed
  or fail independently. Listing refreshes are coalesced without losing rows,
  selection, focus, pagination or scroll.
- Multipart workers follow eligible account capacity and check live increases
  each second. Database backups are separately serialized.
- Confirmed remote identities survive retry. Catalog operation lookup reconciles
  a committed file whose job-journal update was interrupted.
- Bounded 512 KiB upload RPCs share request/rate admission with downloads and
  metadata. Provider waits are respected, never bypassed by rotating identities.
- A part is sent again when no part of its document was confirmed for two minutes.
  A send without a reply within one minute repeats with the same random ID, so
  Telegram keeps one message.
- If only the send fails, a retry in the same process reuses the uploaded parts.
  They are uploaded again when Telegram reports them missing or expired.
- Confirmed documents survive restart. Retries, and accepted uploads that continue
  after a restart, use the saved acknowledgements. An open
  tab continues a file whose bytes had not all arrived.
- File finalization does not wait for an encrypted snapshot. Completed catalog
  entries cannot be cancelled as unsent media.

</details>

### Cancellation and destination changes

| Situation | Result |
| --- | --- |
| Cancel before/after dispatch | Reclaim local work / reconcile and clean up remote outcome first |
| Destination moved | Follow stable folder ID |
| Receiving destination trashed | Keep receiving, but refuse to complete; restore or cancel |
| Destination gone before commit | Cancel/reconcile unpublished remote work |
| Upload ended by a restart that lost its bytes | Keep its failed history, until the browser has sent the file again as a new upload. Permanent deletion of its destination can proceed. |
| Upload ended for good after some parts were sent | Delete those Telegram messages after a day, one at a time in the background |
| Cancel after adding to the catalog was tried | Keep the Telegram messages. A restore point may list them. |
| Database persistence fails | Retain staged bytes and remote identities, then try again |
| URL retrieval interrupted | Continues with the missing bytes while the source proves the same file version, otherwise from byte zero; live byte progress is advisory, while reservations and lifecycle changes are journaled |
| Bot import | Journaled source metadata, adaptive stage admission and independently tracked copy cleanup |

An upload that needs a new start can leave confirmed parts in the storage channel.
Only its job knows them, so the job stays until they are gone, also across restarts.
`TransferMaintenance` checks every hour. It deletes a message only if all of this is
true; otherwise the message stays:

- The job ended with `start_again`, more than a day and less than 7 days ago. For 7
  days the catalog certainly remembers whether it ever saved this file.
- The catalog has no record of the file, and adding it was not being tried.
- No import or extraction that can still be retried owns the job.
- Telegram still shows the same document at that message ID.

Bot intake persists source account/chat/message identity, destination ID,
encryption mode and the temporary-copy choice before acknowledging the queue.
Allowed Users live in the `bot-preferences` settings record, which backups carry.
The bot reads that record before it listens, then checks every message and every
import that has not started against the current list. A never-saved list falls
back to `TELEGRAM_ADMIN_IDS`; see
[ADR 0006](adr/0006-saved-main-bot-settings-override-environment.md). The resource governor adjusts
shared background admission from measured CPU use and capacity, memory
headroom, disk reserve, Telegram lanes and preview contention. One slot starts
available. A sustained queue with headroom increases capacity incrementally.
Pressure shrinks new admission immediately without cancelling running work.
Telegram uploads, URL and torrent downloads, preloads and
bot pipelines share this admission. Receiving chunks and completing a receipt do not
use it, so they never wait behind an upload to Telegram. Checksums have their own
limit of one for each CPU core, up to 16. Per-operation limits and staging
reservations still apply. Waiting bot jobs reserve staging only at admission.

Chat feedback never runs inside an import. `ImportChats` reads the saved import
records and gives each chat one progress message, then one summary. Its Telegram
calls, rate limits and retries are separate for each chat, so a refused or slow
message cannot change an import's state, timing or account cooldown. Edits are 5
seconds apart at first and 30 seconds in long batches; each rate limit doubles the
time. Every message has a fixed request identity, so sending it again after a lost
reply returns the same message. Its buttons
act only on that chat's imports. `TransferRecord.retry_refusal` decides whether a
bot import can be retried, for the chat, the retry route and `is_retryable`; the
Main Bot supplies the part a record cannot know, such as a removed sender. Receiving
and uploading each count for half of an encrypted import; the shown size is
derived from the same value. The current message ID, batch start and archived
counts are kept in the `bot_chats` collection, which backups leave out. After a
restart, the settled records and that state produce the summary of files to send
again.

The bot also receives messages sent while TGDrive was not running. The client holds
them until the account and its storage channel permissions are verified. Turning the
bot on, or switching to it, starts with new messages instead. Telegram can deliver a
message twice after a crash; its import keeps the same identity, so nothing is saved
or reported again.

With multiple healthy storage accounts, an encrypted import of **20 MiB** or more
can use a tagged temporary plaintext copy in the existing private storage channel,
unless the owner turned those copies off before the file was sent. Smaller files are
read through the Main Bot alone. TGDrive
journals dispatch, exact channel/message identity and the cleanup obligation.
Pooled data uses the ordinary adaptive block window at background priority
and skips both memory and disk media caches. The normal upload path publishes
the encrypted file. Cleanup verifies the exact marker and media identity before
deletion. Confirmed copies retry independently of the main queue. After
restart only a previously successful import can retry deletion of its temporary
copy. Unverified copies and leftover copies from unsuccessful imports stay in
place for owner review. Unresolved copies cause later imports to read from the
Main Bot's private source until cleanup succeeds or the owner acknowledges review.
Legacy journaled copies use their saved channel.

Preview intent applies to origin metadata and read admission and to configured
payload limits. Image, document and archive preview requests do not trigger
video range warming. Background Telegram work and capped HTTP downloads yield
at existing operation or payload boundaries. Fair turns preserve progress for
ordinary downloads when previews keep arriving.

A replay of the same incoming message reuses its transfer identity; a new forward
is a separate import with [keep-both naming](guides/import.md#upload-through-your-telegram-bot).
A restart settles queued and active bot imports as Failed before the bot
worker starts. Their managed local staging and reservations are reclaimed.
Legacy plaintext cache blocks are reclaimed by their saved identity, separately
from any Telegram copy review. An attachment sent in a new message creates a
fresh import. Previously saved
catalog files and original private-chat attachments stay intact. Shutdown
drains registry work before disconnecting the bot.

Unencrypted copies persist dispatch and returned-message identities. An ambiguous
dispatched copy stops for owner review rather than blindly copying or deleting
again. Lost catalog acknowledgements can follow successful writes, so uncertain
remote outcomes are preserved. This does not guarantee automatic reconciliation
of every Telegram-side effect.

URL starts return a job before source I/O. Source retrieval has its own scheduler,
staging file and storage claims, and releases its slot before Telegram upload.
Warm connections (up to 8 extra links paced at 64 KiB/s) open immediately even
when background admission is at 1 or a preview is active. Full-speed URL
promotion acquires a `BackgroundAdmission` slot rather than wrapping
`remote.download()` in `background_slot()`. When none is free, the URL scheduler
waits in the same arrival-order line as uploads and torrents (`BackgroundLine`)
while warm connections keep receiving, then gives each slot to its oldest eligible
job. Slots are released on retry backoff or when no job can use them.
[URL intake](performance.md#url-import-intake) defines promotion, range checks,
fallback/retry cleanup and expiry limits.

Torrent imports use a durable parent job and a private `aria2c` subprocess.
HTTP/HTTPS trackers and HTTP/HTTPS web seeds (`url-list` and magnet `ws=`) route
through TGDrive's loopback validating HTTP/`CONNECT` proxy (`--http-proxy` /
`--https-proxy`) with post-DNS and redirect-safe private-IP blocking; IP-pinned
UDP trackers and IPv4 DHT stay direct. See
[ADR 0004](adr/0004-aria2-loopback-validating-proxy.md).
Guarded HTTP retrieval or magnet discovery yields bounded metadata; validated
paths (omitting padding and 0-byte files while preserving true 1-based
`select-file` indexes and validating piece counts against the full declared
length) and shared staging admission precede payload download. Sanitized metadata
is cached per job so retries keep the same torrent identity. The engine verifies
pieces, stops seeding on completion and exits before Telegram uploading begins.
For folder torrents, idempotent tree preparation preserves hierarchy; stable
per-file child jobs reuse normal upload splitting and catalog protection. The
parent journals completed files and owns the shared staging reservation, avoiding
duplicate byte claims and duplicate history rows. Browser closure does not stop
server work. Typed timeout/network interruptions have a finite automatic retry
budget; waiting releases the download slot while preserving staging, selection
and request identity during the server run. See [torrent limits](api.md#torrent-imports).

The live **Concurrent transfers** setting (`max_concurrent_transfers`, automatic or
`1–64`, seeded from `MAX_CONCURRENT_TRANSFERS`) updates URL full-speed,
torrent and upload limits in place through `ResizableSemaphore`
without restarting, while `BackgroundAdmission` pressure scaling stays active.
Twice as many chunks can arrive at once, if the server has the memory.

On startup, unfinished URL and torrent imports and their unfinished torrent
children become Failed. The journal preserves completed rows. Startup removes
only the failed import's managed local workspace and releases its staging claim
as cleanup succeeds. The torrent downloader holds its workspace lock through
exit. TGDrive keeps the staging reservation while the lock is held and retries
local cleanup during regular storage checks. Files
already saved keep their catalog entries. Startup also leaves Telegram documents
from earlier sends in place, including sends awaiting confirmation or cancellation.
A new import receives a fresh job identity and uses normal collision handling.

Permanent deletion journals all accepted intents before starting removal. Pending
roots are hidden from Trash listings. It first cancels unfinished uploads into the
selected folders and checks that no recovery is running; it needs nothing from
Telegram. If that fails, the affected items return to Trash with the reason until the
owner retries or TGDrive starts again.
Interruptions after cleanup starts keep the intent pending and hidden. Removal does
not wait for a backup: the next backup cycle records it. See
[ADR 0007](adr/0007-permanent-delete-does-not-wait-for-a-backup.md).
Each subtree is processed independently. Unfinished accepted intents
resume on restart. Recovery rebuilds missing
transfer rows from the catalog intents and acknowledges cleanup that already
committed.
Completed intents drop their message references. **Original Telegram messages
remain** for every file age and retry. Reconciliation and lineage checks still
apply. See [deletion progress and retries](guides/files.md#trash-and-permanent-deletion).

<a id="zip-archive-jobs"></a>

### Archive jobs

Archive creation and extraction run through the transfer registry rather than
holding an HTTP request open. Creation reads source files from Telegram directly
into the ZIP writer with bounded memory. Extraction stages and verifies the archive
and its expanded files before publishing outputs. Created ZIPs and extracted
files enter the existing upload pipeline, keeping multipart transport, catalog
identities and backup handling in one place. The browser queues work and displays
progress; it does not hold the source bytes or need to remain open after acceptance.

Reads confirm that the source is unchanged and not in Trash at the start, after
each stored file part, and before an output is used. Between those checks only the
cancel request is checked. A destination that becomes publicly shared after the
owner's confirmation is caught when files start and again before each output is
saved to the catalog. All catalog lookups run in workers.

Extraction uses one visible parent job with internal upload children, created in
groups of 16. Each destination folder is looked up once per run. The parent row
holds the whole file list, so finished files are recorded together, at most every
5 seconds or 25 files. Completed children stay retained until their parent records
them or is closed after restart. A retry during the same run reconciles existing
uploads. One failed file does not stop the others. Five failures in a row stop new
files, and a retry uploads files that failed before last. Torrent imports use the
same runner.

Entries that TGDrive cannot store are left out while the file list is made, and their
number is kept with it. When an extraction is cancelled, or fails because of a restart,
the parent also counts uploads that finished after it last saved its list.

Archive and PDF jobs have their own limit of one for each CPU core, up to 16, and never
more than **Concurrent transfers**. They never use upload slots.

The existing libarchive dependency handles extraction inside a separate process
with memory/CPU limits and a minimal environment. The worker streams archive
entries, including solid 7z/RAR data, writes only numbered private staging files and
requests storage admission before writing output. It returns a bounded manifest
after decoding and integrity checks finish; catalog folders and normal upload
children are created afterward.

Workspace admission shares the upload staging budget and disk reserve. Archive paths
and entry metadata are checked before extraction publishes output. Existing items
are kept when names collide. The extractor and PDF password workers close their
pipes and are reaped when cancelled. After restart, unfinished ZIP creation,
extraction, and PDF password jobs and their unfinished children are Failed. TGDrive
cleans their local workspaces and releases reservations without changing published
files or Telegram messages. [Archive limits and API](api.md#archive-jobs) are the
canonical contract.

### Permanent deletion intents

Permanent deletion forgets the selected Trash subtree and retains its original
Telegram documents. One short transaction accepts it: it saves the intent and
revokes the links. From then on the item is hidden and cannot be restored, moved or
changed.

A selection with at most 1,000 items below its folders also lists its Telegram
messages in that transaction and saves the intent in `deletions`. Lists of more than
512 messages use companion rows covering up to 512 distinct IDs each. A subtree of at
most 1,000 items is removed in a single transaction with the completion marker.

With more items the intent first waits in `deletion_requests` in the catalog document,
with `message_count: 0`, and its job lists the messages. (With 1,000 requests waiting,
all messages are listed at once again, so that document stays small.) The job does
this:

1. It writes a disposable local plan of the subtree. The pending intent keeps the
   subtree as it is.
2. One transaction moves the intent to `deletions` together with its whole message
   list, about 2,000 rows for a million messages. Nothing is removed before that.
   The list is not split over several transactions: a backup or an older version
   would refuse a list that is only half there.
3. Each transaction removes up to 1,000 items, descendants before their parents,
   expires their upload records and updates the trash totals and the list together.
   A document leaves the list when its last reference in the subtree is removed.
   Between batches, other changes get their turn.
4. The last transaction removes the root and marks the intent complete.

The job can stop between any two transactions. Shutdown waits for the current one
only. A restart or retry makes a new plan from what is left. As soon as a part is
gone, the intent says so, and neither a failed job nor a lost job record can show
the item again. Large folders are removed one after another.

Every saved state is valid for a backup and is checked against the retained subtree.
An older version opens the drive in each of them. It continues a removal that is
listed. It does not know requests: for it the whole item is in Trash and can be
restored or deleted again. `deletion_requests_revision` rises together with the
catalog revision. If the two differ at startup, an older version has changed
something, so the requests are dropped and the items stay in Trash.

A restore does not keep deletion records, because its channel can number the messages
differently. It turns each pending deletion of the backup into a request, and the
restored drive finishes it. A failed deletion is an ordinary item in Trash again.

### Finished history

Resolved jobs stay in a paged history, separate from temporary browser popups.
The Transfers page's **Clear history** removes finished display history;
see [the workflow](guides/transfers.md#transfer-history).

<details>
<summary>Compaction, browser ownership and destination lookup</summary>

After `TRANSFER_TTL_SECONDS`, resolved jobs are compacted into smaller history
records in the background, up to 100 in one transaction. New transfers do not wait
for this. Job polling does not write
the journal. These archived records enter full
backups, omit private recovery context and cannot
be retried as live jobs. Folder uploads carry one explicit identity through
receipt, job and archive; ordinary files and URL imports retain separate task
identities. Task status and search matching are determined before pagination,
and every member of a selected folder is returned together. Completed children
of a running folder do not become a separate finished task. The floating panel
and history share row identity, status and action rules. Newer server job
snapshots take precedence over older polling or history results without
replacing the browser's row identity or device progress before handoff.

Finished history has an end, because every backup contains it. `TransferMaintenance`
(`maintenance.py`) looks once a day and deletes tasks whose last change is more than
90 days old. With more than 20,000 entries, the oldest ones go after 7 days. Each
transaction deletes at most 256 rows, and a folder's task row goes last, so a stop in
between leaves nothing behind. Jobs that run, can be retried or need a cleanup are not
in this archive and stay, and so does a folder that contains one. Upload receipts and
catalog operations, which prevent a file from being stored twice, are separate records.
The numbers are constants in `history_store.py`.

Each numbered page holds 20 finished tasks. Browser-owned tasks take slots first;
a server offset fills the remaining slots. Folder-selection metadata keeps
partially received local folders out of server-only counts.

Numbered and cursor history read ordered task summaries from a rebuildable MongoDB
index. An exact archived task total is maintained in the same transactions as
index changes. Pages of all or finished tasks read that total and adjust it for active
jobs that belong to archived folders. Filtered pages evaluate literal substring
matches against archived file and folder names. Common page windows count
and select tasks in one aggregation. Deep windows count before selecting the
page so the shared aggregation stays bounded. The reader loads all archived
members for the selected tasks. Archived jobs remain the backup source of truth.
The first history request after an upgrade or restore starts a restartable
backfill in fenced batches. The legacy reader serves history until the new
index is complete. Cursor requests seek after a task boundary and read ahead
one task to determine whether another page exists. Deletion notices are
separate from transfer history.

Manual history clearing deletes archived summaries and updates only the display
marker on terminal live jobs in a fenced MongoDB transaction. Recovery context,
staged-byte ownership, backup barriers and stored files are preserved. Jobs
with pending bot-copy cleanup or review remain visible. Hidden jobs stay out of
history and are not archived when
pruned. Job polling marks them `history_cleared` so other browsers can reconcile
completion before removing their rows. A job that resumes or is retried becomes
visible again.
Queued/running jobs and members of unfinished folders are excluded. The browser
also excludes folders still receiving device files and removes its finished
receipts only after the server confirms success. Failed requests leave browser
rows available for retry.

Browser `initiatedHere` markers scope floating panels; global history includes
other browsers. URL imports retain server identity/origin across reloads without
requesting local files. Stable node IDs and the catalog cache resolve destinations.
Show in Folder resolves again, follows moves and rejects trashed/deleted items
before revealing the correct list page.

</details>

## WebDAV

<details>
<summary>Names, uploads on their way and app passwords</summary>

WebDAV clients use names, the catalog uses IDs. `CatalogNames` finds the last name with
one indexed query and remembers the folders before it. Each remembered folder is
checked against the in-memory folder graph, so a move elsewhere is seen at once.

A `PUT` goes through the same receipt, reservation, checked chunks and durable job as a
browser upload. It is answered when the job is saved, because clients time out long
before Telegram has a large file, and look at the file right after. Until the file is
in the catalog, `PendingFiles` shows it from its job, and reads use the staged bytes.
The catalog item gets the ID of the job, so its `ETag` does not change. After a restart
the jobs still have everything.

The job also has the IDs of the files that it replaces. One transaction adds the new
file and moves those to Trash, so a failed upload loses nothing and no moment shows
both or neither. A delete before that marks the job, and the file goes straight to
Trash. An interrupted `PUT` cancels its receipt, and a restart does not continue it,
because WebDAV clients always start again.

App passwords, the switch and empty files are in the `webdav` collection, outside the
catalog and its backups. Older versions ignore it, and also the extra fields of a job:
they store an unfinished replacement under a free name such as `notes (1).txt`.

</details>

## Telegram transport and file responses

`Client._upload_parts` encrypts nonce-bearing parts as they stream. Logical
reads, preload checksum verification and cached-source thumbnail repair decrypt
them. `MediaReadCache` decrypts a block when it loads it, so everyone who reads
the block from RAM shares one decryption. Only fetched Telegram bytes, including
ciphertext, go to the disk cache. See
[stored file encryption](reference.md#stored-file-encryption).

Telethon with cryptg uses MTProto, distinct from the hosted HTTP Bot API. Requests
authenticate before origin/cache access. A logical range reads its intersecting
parts in order, even when Telegram has lost a part outside the range. Every
read checks the part's size, stored document identity when available, and aligned
block lengths. A read that covers a complete part verifies its checksum before
sending the final block. Expired references refresh from stored messages with
bounded retries. A stalled read closes its transport and releases its lease
before another account retries the block. Cancellation drains the read's
transport before returning its scratch capacity. A failure after headers can
interrupt the response. Successful finite playback ranges retain a logical
viewer for up to 5 seconds to bridge to the next request. Abort or expiry stops
owned partial background warming. The existing byte and capacity bounds still
apply. Every new HTTP request reauthorizes before reusing server blocks.

The catalog stores the message, size and Telegram document ID of each uploaded
part, which is enough to find its cached blocks. Cached bytes are therefore
served without contacting Telegram, even while every account is rate limited.
The first missing block fetches the message and checks its document and size. An
account reuses that message for up to five minutes. A document deleted directly
in Telegram can keep playing until its cached blocks expire. Files without a
stored document ID, from old versions, still check their message on every
request.

## Media and performance

Uploads retain original document bytes. Text previews read a bounded prefix,
local PDF.js reads lazy ranges, SVG uses a passive image, and video uses the
local Movi/WASM player. Quality choices reflect representations stored in
Telegram. See [supported previews and limits](formats.md#file-previews).

Staged video uploads produce a small thumbnail and a larger poster from one
selected picture. The poster is a separate ordinary Telegram document, tracked
as an optional catalog reference outside the original byte parts. Its send
identity and confirmation share the upload journal's retry/cancellation
ownership. Catalog commit includes that reference atomically; purge and channel
replication enumerate both originals and posters. Portable schema 4 reads
older files without posters. See [poster behavior and limits](thumbnails.md#video-posters).

[Performance](performance.md) defines cache budgets, shared fetches, read-ahead,
preloading and eviction. Shared file validation reads catalog ancestry and the
indexed share token hash in the same MongoDB snapshot. Delivery checks current
scope, expiry and password authorization during streaming, including when
serving cached bytes. When bandwidth pacing or a slow connection delays a
response block, TGDrive checks access again before continuing its delivery.
Revocation cannot recall sent bytes.

Access is checked before every 1 MiB block, but most checks need no database.
One process owns the database, so it knows when the catalog changed. A catalog
lookup is reused, also by later requests for the same file, only while:

- no catalog write has finished or failed since before that lookup;
- the database ownership lease is healthy;
- the lookup is less than 30 seconds old;
- the session, link expiry and link password cookie still pass.

These conditions are checked in memory for every block. Revoking or changing a
link, moving, trashing or deleting a file, and signing out therefore stop
delivery at the next block, as a lookup would. Editing the database by hand
takes up to 30 seconds to apply.

The video player's [browser buffer](performance.md#browser-playback-buffer) is
separate from server cache and decoder memory. Neither cache nor extra bots
guarantee codec/device playback speed.

The enhanced preview stores owner and independently authenticated demo-admin
watch positions on the file's MongoDB node. A share token alone cannot access
that progress. Starting a writer requires the opaque generation observed before
activation. A passive preview refreshes the observed generation on foreground.
Play captures that observation immediately, including while the saved position
is still loading. A later response cannot confer ownership on that earlier
action. The transaction rejects a stale generation and a successful handoff
blocks all later saves from the old writer, including close. Regular saves
coalesce at the server's interval. Positions follow stable catalog IDs across
renames, moves and quality changes. V2 recovery snapshots include saved
progress, but can predate the latest position; activation invalidates writers.

Anonymous share and public-demo progress stays in separate browser-local scopes.
An IndexedDB transaction serializes ownership and bookmark writes across tabs
for each file, reader type, and scope. Bookmarks still use local storage. An
active reader also stages its final bookmark synchronously in its own slot so
a page unload can preserve it. A cached page keeps its writer, and its next
accepted save clears the checkpoint. The next handoff folds any remaining
checkpoint into the same browser-local history. Legacy browser keys are read only for local history. Completion saves
zero, and so does **Start over**, which clears a position without another record.
Audio files use the `video` record and its rules (`audioProgress.ts`), so an
older version can open the drive afterwards. Opening a preview does not autoplay or overwrite its bookmark. Known
positions prepare a paused seek; an early Play never jumps when a late read
arrives, instead offering an explicit choice. Progress failures do not block
playback or create a local fallback for owner history. An owner's position is saved every 30 seconds during
playback, and at once on pause, seek, hiding the page and closing; browser-local
positions are saved every 5 seconds. See the
[watch-position behavior and storage limits](guides/files.md#open-preview-and-download).

PDF progress uses the same ordered owner-save boundaries with page/count metadata;
restoration waits for document readiness and yields to user navigation. An
explicit page jump or scrolling to a different reading page claims the bookmark.
Neither progress kind advances catalog revision or independently triggers a backup.
Owner thumbnail summaries batch at most 128 visible IDs without media reads;
public thumbnail views use scoped local progress, even with owner cookies.

## Going from file to file

The viewer gets the loaded rows around the opened file when it opens
(`previewSiblings.ts`) and stops at rows that are not loaded. Its dialog stays
while the content changes, so fullscreen stays too. Each step replaces the
preview's history entry, so Back leaves the viewer once, to the row of the last
file.

## Colours in source text

`highlight.ts` loads on demand and reads the text once, in linear time also for
broken input. It returns pieces of text, never markup, and leaves unknown syntax
plain. At most 20,000 pieces get a colour, which bounds the elements on the page.

## Viewer failures

Every viewer ends a failure in one of three ways, chosen in one place
(`website/src/features/previews/previewFailure.ts`):

| Outcome | Shown |
| --- | --- |
| Telegram or the connection is unavailable, or the file is missing from Telegram | The reason, **Try again** and **Download** |
| This browser cannot show the file | The reason and **Download** |
| Access ended, or a password is needed | The unavailable or unlock screen, without **Download** |

An image or audio element does not say why it failed. Its viewer asks
`/api/v1/file-status`, which knows whether Telegram failed and whether any bytes
were ready to send. Only then can the browser be the reason.

## PDF and ZIP preview internals

PDF.js retains a source buffer up to the [PDF file limit](formats.md#file-previews).
A file up to **4 MiB** arrives in one request. For a larger file, the first and
the last **256 KiB** are requested together on opening, because the end holds the
index. Later reads use **64 KiB** pieces, because PDF.js looks up every page on
opening and larger pieces would also fetch the pictures beside those entries.
Waiting pieces that lie side by side share one request of up to **1 MiB**. A
single read may ask for **4 MiB** per request, and **four** requests are active.
The newest waiting read runs first: it belongs to the page on the screen.
Combined active response buffers normally stay within
**64 MiB**; a larger metadata request runs alone, bounded by source size. Queued
requests hold descriptors, not response buffers. Reading more than 64 MiB over
time does not close the document.

A read that fails because the server is busy or the connection is lost goes on
from its last received byte, after 1 and 3 seconds or the delay the server asks
for (up to 30 seconds). Then it waits for **Try again** or for the browser to
come online; PDF.js keeps the document and its drawn pages. A file missing from
Telegram waits for **Try again** in the same way. Lost access and a changed file
end the preview at once. Reads are never cancelled because their page scrolled
away: PDF.js waits for each one.

PDF.js leaves out images above **40 megapixels** (**16** on touch devices), and
the page says so. Canvas/page/text budgets also apply; these limits do not
guarantee a complex PDF will fit every device's memory.

**Search in a PDF** starts with the first query, not on opening. It reads the text of one
page at a time, beginning with the page on the screen, so a page the reader opens goes
first. The browser keeps a number of matches for each page and up to **4 million**
characters of text. It stops at **10,000** matches. The outline is read after the first
page is drawn, and holds up to **2,000** entries.

ZIP previews list directory entries without extracting payloads. The worker reads
up to **32 MiB** through aligned **1 MiB** blocks and keeps four blocks in memory.
It enforces the [ZIP listing limits](formats.md#file-previews) while validating
the central directory before allocating entries. For each
[preview slot](performance.md#sizes-for-your-server) there are two parsers and
16 pending requests. The parser has a **45-second** timeout within a **55-second**
route deadline. On systems that support resource limits, the subprocess has
**384 MiB** of address space and **10 seconds** of CPU time.

**TAR, 7z and RAR** use the same process, reads, slots and cache. The process
reads only their headers, in Python (`media/archive_headers.py`). libarchive, which
extracts archives, does not tell where in the archive a stored file lies. A 7z
keeps its headers at the end; packed ones may take **2 MiB**, and **8 MiB** unpacked.
A TAR or RAR is a chain of headers, and a compressed TAR is unpacked in memory to
follow it. When a chain reaches the 32 MiB, **30 seconds**, **6 seconds** of CPU time
for unpacking, or 10,000 entries, the listing so far is returned as `incomplete`. The
process may hold **112 MiB** of data, enough for the dictionary of `xz -9`, and runs
at a low priority. Paths are checked like those of a ZIP and never reach the disk.

The server caches listings for five minutes. They use 2 to 512 MiB of memory,
depending on the size of the server.
Concurrent requests for the same archive share one parse. Each request rechecks
access and source identity, including cache hits and conditional responses.

**One file from an archive** (`GET /api/v1/archive-entry`) takes two steps. The isolated
worker finds the file and compares its entry in the central directory with the header in
front of it: name, compression, flags, checksum and sizes. The bytes must end before the
next file and before the directory, so files cannot overlap. TGDrive caches this place
like a listing. Then it reads only the stored bytes of this file through the shared
media cache, and decodes them in worker threads in pieces of up to **1 MiB**. Nothing is
written to disk. Decoding stops at the declared size, and the last piece waits for the
checksum. For the other formats the worker follows the headers again and returns only
files that are stored as they are, so nothing has to be unpacked. Files in a ZIP above
**64 MiB** may expand to at most 200 times their stored size. The
route has the pacing, shutdown and access checks of `/file`.

## Thumbnail rendering internals

User-facing behavior is in [Thumbnails and video posters](thumbnails.md).

Thumbnail JPEGs have a maximum **480-pixel edge and 64 KiB size**. Thumbnails,
Posters, and Storyboards share the `CACHE_DIR/previews` cache. It holds at most
1% of the disk (**512 MiB to 8 GiB**), evicts the least recently used images and avoids writes below
**64 MiB free disk**. The folder is listed once after startup and again only when
the running total reaches the limit; each eviction frees about 5%. It is excluded
from metadata backups, because the images are stored in Telegram. Cached images are
encrypted with `ENCRYPTION_KEY`; startup encrypts plain ones left by earlier
versions. Cached bytes do not grant access to expired/deleted files. Startup moves images from v2.2's
separate `thumbnails` and `posters` folders into this cache.

A bounded RAM cache coalesces poster requests; each response rechecks current file/share access and
verifies the saved image's size and SHA-256. The player starts without waiting for its poster and shows one that arrives
before playback. Until then it decodes the opening frame of large or
unknown-size media. A file up to 4 MiB can use a midpoint frame within the
initial range.
Preview publication follows the original parts, with a **15-second attempt
window** per image. Waiting for a free account or send slot does not count, for up
to five minutes; a longer FloodWait skips the image at once. Transfer byte progress counts the original file, so it can
remain at 100% while preview publication and metadata protection finish. A send
that may have reached Telegram repeats with the same random ID, for up to
**60 seconds** across the file's previews. After that the file is committed
without the preview, which can leave one unreferenced encrypted preview message
in the channel.
A thumbnail or poster that was not sent stays encrypted in `unsent-previews` in the
cache folder (at most **200 pictures**, for **3 days**). `preview_retry.py` sends it
later without reading or rendering the file again: first after **10 minutes**, then at
growing pauses of up to **6 hours**, only while no transfer or playback runs, and not
during a rebuild. The owner's rebuild also covers these files.
Generating both sizes normally decodes the source video once, then derives the
small thumbnail from that picture; unsuccessful poster generation can fall back
to the existing small-cover renderer within its operation deadline.

**Private staging:** a rebuild renders from locked private temporary files. Free
space must cover the source plus the larger of 64 MiB or the configured cache
free-space floor. Startup and later renders remove unlocked crash leftovers;
cancellation removes the source. A file whose thumbnail is missing is remembered
for five minutes.

**Manual rebuild reads:** video/images use a private loopback FFmpeg range bridge
through the shared cache. Most sources have a **64 MiB cumulative read budget
and 16-minute deadline**. PDFs need seekable local bytes and
may read the complete original up to **256 MiB**, with free-space checks and
crash-cleaned private staging. Larger or overly demanding sources are skipped.
Manual rendering has its own lower-OS-priority slot; only its token-protected
loopback source is allowed. Because that source streams from Telegram, network
waits are not timed: FFmpeg is stopped only after **30 seconds** with no output,
progress line or bytes read. A **10-minute** ceiling per attempt and a
**15-minute** native deadline remain as hang guards.

**Tiled photos:** phone HEIC/HEIF files store one photo as many tiles. The worker
decodes one tile row at a time to stay inside its address-space limit, joins the
rows, then applies the file's crop and rotation. If a tile cannot be decoded, the
file keeps its icon instead of showing a partial photo. Manual rebuilds stage
HEIC, HEIF, AVIF, and WebP files locally, like PDFs, within the 64 MiB budget.
FFmpeg cannot read animated WebP, so the worker repacks its first frame as a
still image.

**Storyboard sheets:** the worker decodes the key frames of a staged video once
and writes one JPEG with up to **100 tiles of 240 × 150**, filled and cropped to
that shape. The last key frame is repeated up to the end of the sheet, so no tile
is black. The catalog accepts sheets up to **1 MiB**. New sheets are encoded again
at a lower quality until they are at most **512 KiB**, which the previous version
also accepts, so going back to it stays possible. The player gets the layout from
the response headers and shows tiles from that one image
([when it loads](performance.md#seek-and-chapter-previews)). Sheets in another
shape stay in the catalog, backups and replicas, but count as missing.

**Settled results:** a rebuild records `no_artwork` for readable audio without a
picture and `too_short` for videos under 15 seconds. **Missing or failed only**
skips those files, and also skips videos over 64 MiB that lack only a Storyboard
once that limit has been reported. **Everything (force)** checks them again.

**Automatic renderer:** [one slot for every two CPU cores](performance.md#sizes-for-your-server)
(1–16) for viewers and as many for background work, **two-second** admission wait,
**3-minute** operation timeout. Video metadata probing allows **1.5 seconds**.
The first frame attempt seeks randomly between 40% and 60% of duration, or ten
seconds in if duration is unknown; it and the first-frame fallback each allow
**60 seconds**. Video decoding reads only keyframes (`-skip_frame nokey`), so
long reference chains such as UHD HEVC are not decoded. Partial JPEGs are rejected; a nonblack frame
is not guaranteed. Admission/decoder failures retain the cover/icon fallback.

Large JPEGs above **8 MiB** use decoder downsampling. Existing covers change only
on new upload or explicit rebuild.

The renderer uses **one decoding/filter thread and 64 MiB per allocation**
(**256 MiB** for JPEG, PNG, WebP, GIF, BMP, TIFF, and SVG, enough for a 48 MP
picture with transparency) and
cannot write files. Where supported, it has a **768 MiB virtual address-space
limit and 30-second CPU-time limit**. FFmpeg's threads share one memory allocator
area, so a picture needs the same address space on every server. A server with little memory
gives the renderer a smaller data limit, and extreme pictures keep their icon. Linux OOM-victim preference is best effort;
it does not guarantee that the app survives host-wide memory pressure. Failed
rendering retains the cover/icon fallback.
Forced demuxers and file/pipe-only local inputs block playlist/network loads.
The server log says why a file has no preview: the file type, the tool's exit
status and known FFmpeg or Poppler errors. It never repeats their other output,
which can hold file names.

## Database safety copies and security

Each backup is one compressed AES-256-GCM `tgdrive-backup.tgdb` file. It holds one
consistent MongoDB snapshot and source/backup message mappings; the portable
catalog comes from that captured snapshot, not a later live read. Its key is an
HMAC of `ENCRYPTION_KEY`, so no additional recovery secret needs exporting. The
file is pinned in the storage channel (and the backup channel when configured).
Standalone publication records the verified message ID before pinning and
confirms only after reading back that pin. Pending publication retries the same
message after restart with surviving MongoDB. Provider retry deadlines survive
restart and delay both first-send and already-sent pin retries.

`recovery/schedule.py` decides from the catalog revision in memory, so an idle
drive sends no request. A backup is due 10 minutes after changes settle, at most
about once an hour, and after the configured interval even when the catalog is
unchanged. While the backup channel works, its cycle also pins the main channel;
after an hour of delay, or when it is paused or fails, `MongoProtection` makes a
backup without it. A pin is never replaced by an older backup, nor when it is a
newer one or one of another drive.

`recovery/storage_check.py` reads up to 100 stored messages a minute, one round a
week, and lists files whose messages are gone. Once a week it downloads the pinned
backup, decrypts and stages it, and discards the result.

On startup, an existing MongoDB drive follows normal catalog validation.
With an empty MongoDB, TGDrive checks the storage channel's pin with the
deployment bot tokens. An authenticated backup for that channel opens one-click
restore. A writable channel with a confirmed absence of a pin allows new
catalog initialization. An inconclusive check opens owner recovery and
preserves existing data. Keep a downloaded copy and the
[off-host recovery material](backup-recovery.md#save-off-host-recovery-material).
Schema-4 databases upgrade before the encryption-key check; a missing check
record after that is an error, not an instruction to erase the database.

Browser and Telegram user-account sessions are omitted. Recovery imports safe
durable records and saved settings, rebases catalog locations to verified media,
and turns unfinished jobs into canceled history. Source-channel mutation
receipts, pending deletions/preparations and unsafe work never replay into the
replacement channel. Explicit activation uses the existing fenced comparison
before committing the recovered state, and requires a service restart. The
surviving channel's documents remain intact.

Current V2 recovery authenticates the complete staged ciphertext before
decompression or trusted parsing. Private SQLite indexes validate records,
ancestry, duplicate identities and replica mappings without constructing a
whole-drive catalog. MongoDB remains the authoritative catalog. Activation
loads validated rows into side collections (`restore_<id>_<name>`) in batches
bounded by count and encoded bytes; one accepted record can exceed the normal batch
target. A short transaction then hides the old catalog and saves a marker in
`runtime`, the side collections are renamed into place, and the catalog appears
last. Every start, and every retry, finishes a switch that has begun, or removes a
load that has not. The marker has the row count of each side collection, and one
with fewer rows is never renamed. A catalog beside the marker means that another
version used the database since then; its rows are kept.
Deployment-key checks come before replacement, and schema/identity checks are
retained.

A document that Telegram no longer has does not block a backup or a restore. The
file stays in the catalog, and the owner sees its name. A backup with a second
channel saves these messages in an optional `missing` list next to the copy
mapping. The list is written only when it is needed, because earlier 2.3 versions
refuse a file that has it. Restoring from the second channel gives such a part a message ID that
Telegram never uses, so it can never open a wrong message.

`recovery/legacy_backup.py` reads the containers of 2.0, 2.1 and 2.2 with their
original key and converts the rows like the in-place upgrade does.

New **Recovery Activation** manifests reference validated V2 staged data exclusively.
Their internal staged-index descriptor path must fit **4,096 UTF-8 bytes**,
checked before path expansion; this is not a catalog path-length or folder-depth
limit. Journal and manifest readers use bounded decoding to verify manifest
integrity, and reject any obsolete V1 inline `candidate` or activation manifest
with explicit instructions to re-inspect or re-import a V2 recovery snapshot.
Write paths are preflighted for readability, and a resource rejection preserves
the input and stops initialization (see [recovery guidance](backup-recovery.md#restore-after-losing-mongodb)).
Schema-4-to-5 MongoDB startup upgrades remain supported.
Cleanup preserves indexes referenced by the durable activation manifest,
including applied manifests, independently of its separate journal flag. An
unreadable manifest prevents that cleanup.
Disk capacity, individual-record bounds and legacy complexity limits still
constrain recovery; a file below its transport ceiling is not a host-memory
guarantee. [Backup admission and disk requirements](backup-recovery.md#how-backups-work).
Files omit original Telegram media and staged payloads. See
[recovery steps](backup-recovery.md) and [security](reference.md#security-and-privacy).

### Independent backup pacing and verification

The optional second-channel transport uses fixed policies, separate from normal
upload tuning. For setup, status meanings and recovery actions, use the
[backup guide](backup-recovery.md#add-a-backup-channel).

| Policy | Behavior |
| --- | --- |
| Changed checkpoints | About 10 minutes after changes settle, at most about once an hour, and once a day without changes. The pause is at least 20 times the processor time of the last backup, up to a day. Nothing scheduled starts in the first five minutes. Initial setup, explicit backup and sync do not wait. Provider cooldowns still apply. |
| Copying | New documents are read and copied in groups of up to 25, and their copies are verified in one request. One channel check serves 30 seconds. Progress is saved after each group. |
| Operation pacing | One-second gap between explicit Telegram metadata reads, sends and verification calls. Each FloodWait doubles it, up to four seconds. A confirmed checkpoint resets it to one second. |
| Older copies | Saved copies are loaded once per cycle and trusted. A background check looks at up to 2,000 of them an hour, one round a week, and a lost one is copied again. |
| Idle checks | Recheck the restore point and its pin of an unchanged drive after one hour. |
| Failures | Retry after 30 seconds, doubling up to an hour. Problems that only the owner can fix wait for **Retry**. |

Replacement connections share the current pacer. A process restart resets its gap
to one second, but persisted Telegram retry deadlines must still expire before
work resumes. Telegram can require longer waits than the configured gaps.
Each new point sends one recovery file to each channel and downloads it for
checksum verification; its internal chunk transfers retain Telethon's normal
behavior. Existing old-format pending jobs finish with their original file/key
identities rather than replacing bytes under a saved send identity.

Missing or changed-size documents are listed with the restore point and do not
block it. A copy in the wrong channel or of the wrong document is never confirmed.
Only input peer references are cached within a connection; channel privacy,
permissions and auto-delete checks remain fresh. New copies verify their
destination documents and retain saved send identities. Confirmed mappings and
provider deadlines survive restart.

The backup bot reuses its private session under `DATA_DIR/sessions`, with
owner-only permissions. Changing the bot token or API credentials selects a
separate session; a missing or invalidated session can also require sign-in.
Authorization-probe failures preserve Telegram's wait without starting another
sign-in. Idle health-check waits retain the confirmed restore point and are
identified separately in activity messages.

Explicit **Sync now** requests an earlier check but cannot bypass a saved deadline.
**Back Up Now** waits about a minute for this channel. If the channel is paused,
has a saved deadline or fails, it saves in the main channel alone at once; the
request stays saved in memory, so this channel makes its own point when it can.
A failed check's saved retry time governs the next attempt. Permanent delete does
not wait for a backup. Browser status refresh remains read-only.

**Pause** and **Disable** remain effective after an in-flight failure; the retry
deadline is still saved and **Resume** cannot bypass it.

The latest confirmed local recovery file remains available for download. Cleanup
removes older known confirmed files only after their replacement is durably
confirmed; it preserves retry ciphertext and never purges remote restore points.
Cleanup failure does not invalidate the new backup. Local staging enforces the
free-space reserve; interrupted or older untracked files can still require review.
Downloads hash the selected archive and stream from that same open file, so
pruning its pathname does not interrupt the verified response. The descriptor
is closed after completion or cancellation.
See the [operator guide](backup-recovery.md#interruptions) for retry,
credential replacement and key custody.

### Link kinds, identity and re-copying

Every link is a **Share Link** or a **Download Link**. Records from before v2.3
have no kind, so TGDrive sorts them when it reads them: a link to a file, labelled
exactly `Download link` and without a password, is a Download Link. Every other
link is a Share Link. New Download Links get that label too, and listings leave it
out. A link that this rule would sort wrongly stores its `kind`, when it is created
or when an edit changes its label or password. Renaming a link therefore never
changes its kind. No migration runs, and both kinds open at both
addresses, so links already sent keep working.

A link with a password is always a Share Link. The kind only decides where the
owner finds a link and which address TGDrive copies. Access checks don't look at
it: scope, expiry, password and revocation work the same for both.

A visitor's search first reads the link, the shared folder's location and every
visible folder below it, one request per level. It then looks for matches only in
those folders. If the whole drive has more than 5,000 matches for the longest word,
it reads the shared folders; otherwise it reads those few matches. So a search never
reads much more than the smaller of the two. Everything comes from one MongoDB snapshot, so a move or Trash that
happens meanwhile can't mix two states. Matches elsewhere in the drive neither use
up the 1,000-match limit nor change how many requests a search needs.

Shares resolve stable item IDs and current scope, so explicit links survive
moves/renames. Owner listings include expired links; access and exposure warnings
use active shares only. Secret rotation prevents reconstructing existing URLs
without revoking them; retain those URLs or explicitly create replacements.

<details>
<summary>How TGDrive reconstructs an existing share URL</summary>

Re-copying derives capabilities from a random share ID and persistent owner
secret with domain-separated HMAC-SHA256, then verifies against the stored hash.

</details>

## Diagnostic history

Owner Logs retains transfer outcomes, selected owner actions, and the state of the
server in a private file on the data volume. Transfer events can include screened
names of the file, folder, and account. System events use fixed operation codes. The
texts belong to the codes, so older events also show the current wording. Support
copies use allowlisted descriptions, codes, and measurements.

The file holds at most 256 KiB and 30 days. When it is full, the oldest finished
transfers leave first, so many uploads do not remove the event that explains a
failure. A worker thread writes at most one time in two seconds, and progress never
writes. TGDrive prunes the file while running and filters out expired events when
reading the timeline.

Every 15 seconds, `event_watch.py` compares the state of MongoDB, the Telegram
accounts, the storage channel, and the backups with its last look. It reads only
values in memory, so it adds no request and works during an outage. See [reading logs](guides/transfers.md#read-logs).

MongoDB retains 31 days of performance history: minute rows for 3 days, merged
into hourly rows after that; lifetime traffic checkpoints
are separate. Missing samples remain gaps. Telemetry is disposable, excluded
from encrypted catalog backups, and never required for file operations.
Checkpoints use ownership-fenced MongoDB transactions. Each hourly merge commits
its aggregate and source-minute removal together; retrying does not add the same
minutes twice.
See [reading the Performance page](performance-tuning.md#read-the-performance-page).

## Independent channel backup contracts

<details>
<summary>Journal guarantees and focused validation</summary>

`replica_state.py` owns the private journal/authenticated capsule;
`replica_transport.py` owns the independent bot and copy confirmation;
`replica.py` coordinates recoverable catalog publication; `replica_api.py` and
`ChannelBackup` expose owner/recovery controls.

Keep copied media, mappings and protected revision consistent. Confirm both
recovery metadata copies before advancing protection. Persist send identities
before calls and reuse them after ambiguity. Restored catalogs must never replay
old-channel jobs/deletions against new IDs. Preserve sources/prior state during activation.

[Telegram account-wide random_id deduplication](https://core.telegram.org/api/updates#updatemessageid-updates)
survives sessions. `RANDOM_ID_DUPLICATE` may mean the first send is in flight;
retain the typed error and retry the same identity after a bounded wait. Verify
typed update receipts and the destination document before journal confirmation.

The offline transport/coordinator tests cover request pacing, fresh channel and
document checks, bounded batch verification, ambiguous sends and durable waits:

```bash
uv run --frozen python -m pytest tests/replication/test_replica_transport.py \
  tests/replication/test_replica_sync.py tests/replication/test_replica_staging.py \
  tests/replication/test_replica_health_controls.py tests/replication/test_replica_recovery.py \
  tests/replication/test_replica_discovery.py -q
```

These tests use synthetic Telegram clients; they do not establish live Telegram
rate limits or demonstrate production backup completion. Pacing and retry policy
are documented in the [backup guide](backup-recovery.md#add-a-backup-channel).

For the broader offline backup group, including journal rollback, pause races,
session authorization waits, archive handoff and activation/bootstrap recovery:

```bash
TGDRIVE_MONGO_TESTS=0 uv run --frozen python -m pytest tests/replication/ -q
```

The opt-in live MongoDB tests are skipped by this command. It makes no live
Telegram requests and does not replace a recovery rehearsal.

```bash
TGDRIVE_E2E=1 uv run --frozen --group e2e python -m pytest tests/browser/test_browser_channel_backup.py -q
```

This uses real auth/API/UI with a synthetic replica service at 1440/390/320 px.
It covers configuration, progress, pause/retry, exports and explicit recovery
activation, not live copying or independent human-account ownership. Live tests
need disposable private source/target channels and unrelated bots; rehearse both
directions and database-only recovery without risking the only copy.

</details>

## Selective PDF resources

The vendored PDF.js worker keeps image substreams sparse during parsing, defers image
stream bodies in page resource discovery and loads a painted image's dependencies
after dimension/size rejection and before decoding. Its recipe is
`website/scripts/patch-pdf-worker.js`; version/source guards reject unknown inputs
during deliberate vendor regeneration. Normal frontend commands use the pinned
modified package. Review the recipe when updating PDF.js. Focused tests live in
`website/scripts/check-pdf-worker.js`; the `shared` case in
`tests/browser/test_browser_pdf_ranges.py` exercises a generated PDF with every page image
in one shared resource dictionary. These are synthetic fixtures, not a guarantee
for all PDFs or devices.

`website/scripts/pdfjs-assets.ts` serves and emits matching local CMaps, standard
fonts, color profiles and decoder WASM with their resource notices. These resources
support additional character sets and image formats without an asset CDN. Keep
sparse transport, page/image/pixel bounds and XFA/script restrictions intact.
Password prompts pass only an in-memory value to PDF.js; passwords are never
stored in browser preferences or sent to a TGDrive password endpoint.
