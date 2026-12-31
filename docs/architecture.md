# How TGDrive works

[Docs home](README.md) · [API reference](api.md) · [Performance rules](performance.md) · [Terms](../GLOSSARY.md)

For people who change the code or want to know why TGDrive behaves as it does: where data lives, how work
survives an interruption, and which rules must never break. Your drive has a problem? Go to
[Troubleshooting](operations.md#troubleshooting) or [Recovery](backup-recovery.md).

**On this page**

- [The short version](#the-short-version)
- [Rules that must not break](#rules-that-must-not-break)
- [Components](#components)
- [Authoritative data and identity](#authoritative-data-and-identity)
  - [How a write becomes visible](#how-a-write-becomes-visible)
- [Lifecycle](#lifecycle)
- [Account identity and selection](#account-identity-and-selection)
- [Connection management](#connection-management)
- [Demo access boundaries](#demo-access-boundaries)
- [Transfer pipeline](#transfer-pipeline)
  - [From a browser to one drive file](#from-a-browser-to-one-drive-file)
  - [What a restart does](#what-a-restart-does)
  - [Tabs and browser storage](#tabs-and-browser-storage)
  - [Adaptive device upload concurrency](#adaptive-device-upload-concurrency)
  - [Bounds and retries](#bounds-and-retries)
  - [Cancellation and destination changes](#cancellation-and-destination-changes)
  - [Bot imports](#bot-imports)
  - [URL and torrent imports](#url-and-torrent-imports)
  - [Archive jobs](#archive-jobs)
  - [Copies](#copies)
  - [Permanent deletion intents](#permanent-deletion-intents)
  - [Finished history](#finished-history)
- [WebDAV](#webdav)
- [Telegram transport and file responses](#telegram-transport-and-file-responses)
- [Media and performance](#media-and-performance)
  - [Saved positions](#saved-positions)
- [Viewers](#viewers)
- [PDF and ZIP preview internals](#pdf-and-zip-preview-internals)
- [Thumbnail rendering internals](#thumbnail-rendering-internals)
- [Database safety copies and security](#database-safety-copies-and-security)
  - [How a restore switches the catalog](#how-a-restore-switches-the-catalog)
  - [Independent backup pacing and verification](#independent-backup-pacing-and-verification)
- [Link kinds, identity and re-copying](#link-kinds-identity-and-re-copying)
- [Diagnostic history](#diagnostic-history)

## The short version

```mermaid
flowchart LR
    Browser <-->|Files and API| Server["TGDrive server"]
    Server <-->|Stored file bytes| Telegram
    Server <-->|Catalog and durable work| MongoDB
    Server -.->|Encrypted recovery files| Telegram
```

| Where | What | If it is lost |
| --- | --- | --- |
| Telegram | The bytes of every file, previews, backups | The files are gone |
| MongoDB | The catalog (names, folders, where each part is), settings, jobs | [Restore a backup](backup-recovery.md#restore-after-losing-mongodb) from Telegram |
| `CACHE_DIR` | Uploads that Telegram does not have yet | These uploads must be sent again |
| `DATA_DIR` | Generated secrets, sessions, recovery state, cache | New sign-ins. [What to keep](backup-recovery.md#save-off-host-recovery-material) |

**One installation and one worker process for each drive.** All background work runs inside this process, without
Redis or a task queue. Accepted work goes on without the browser. **Durable** means: saved so that a restart knows
about it. An upload can still need its bytes in `CACHE_DIR`.

## Rules that must not break

| Rule | Why |
| --- | --- |
| Never delete the Telegram messages of a saved file, not even after a permanent deletion | Copies and old backups list the same messages ([ADR 0007](adr/0007-permanent-delete-does-not-wait-for-a-backup.md), [ADR 0008](adr/0008-copies-share-telegram-messages.md)) |
| Write to MongoDB only through the ownership check | Two processes would otherwise overwrite each other ([lease](#lifecycle)) |
| Save the identity of a send before you send it, and repeat with the same one | A lost answer would otherwise store a file twice |
| After an answer that got lost, look up what happened. Never guess | The write or the send can have worked |
| Save cancellation and deletion before you act on them | A stop in between must not bring the item back |
| Keep staged bytes until the saved result is confirmed | They can be the only copy |
| Never turn an empty or unknown state into a new drive | Somebody's drive could be behind it |
| Only add optional fields to saved records | The version before must still open the drive ([how](agent/README.md#change-stored-data)) |
| Check access again while a file is sent | A revoked link must stop working at once |
| No database, disk or heavy CPU work on the event loop | It stops every request |

## Components

Backend packages under `tgdrive/`. Import from the module that owns the code; packages load nothing by themselves.

| Package | What it does | Good places to start |
| --- | --- | --- |
| `core/` | Settings, start and stop, sizes, worker threads, encryption, passwords | `runtime.py`, `config.py`, `sizing.py`, `workers.py`, `governor.py` |
| `web/` | The application, routes, access checks, sending files | `app.py`, `api_v1_*.py`, `admission.py`, `demo_access.py`, `file_delivery.py`, `service_gate.py` (start and stop), `client_address.py` (proxies), `schemas.py` |
| `storage/` | The catalog in MongoDB | `mongo_store.py` (entry), `mongo.py` (ownership, writes), `catalog_*.py`, `upgrade.py` |
| `telegram/` | Accounts, their pool and queues, the Main Bot | `client_pool.py`, `clients.py`, `main_bot.py`, `bot_mode.py`, `bot_intake.py` |
| `transfers/` | Uploads, imports, archives, jobs, history | `uploads.py`, `tasks.py`, `manager.py`, `lifecycle.py`, `maintenance.py` |
| `media/` | Reading files, cache, previews, thumbnails | `media_reader.py`, `stream_pipeline.py`, `media_scheduler.py`, `generated_thumbnails.py` |
| `webdav/` | `/dav/` for rclone and file managers | `app.py`, `writing.py`, `pending.py` |
| `settings/` | Settings on the website, connections, Premium sign-in | `management.py`, `performance_preferences.py`, `bot_settings.py` |
| `recovery/` | Backups, their schedule and checks, restore of a file | `mongo_backup.py`, `schedule.py`, `staged_snapshot.py`, `storage_check.py` |
| `replication/` | The backup channel, and every switch to a restored catalog | `replica.py`, `replica_transport.py`, `replica_activation.py`, `restore_switch.py` |
| `observability/` | Performance page, timings, Logs | `performance_api.py`, `server_timings.py`, `owner_logs.py`, `event_watch.py` |
| `speedcheck/` | The speed check | `service.py`, `report.py` |

`server.py` starts the container's web server.

| Frontend (`website/src/`) | Where |
| --- | --- |
| Address bar and history | `app/location.ts` |
| Lists of files | `features/files/driveListing.ts` |
| Uploads and jobs | `features/transfers/transfers.ts`, `TransferProjection.ts`, `transferPorts.ts` |
| Video player | `features/previews/video/MoviPlayerAdapter.ts`, `PlaybackStatusEngine.ts` |
| Positions | `features/previews/ReaderProgress.ts` |
| Repeated requests | `shared/usePolledResource.ts`, `shared/useFreshnessClock.ts` |

[All other folders, and the tests](development.md#repository-map-and-test-map)

**Threads.** Database reads and short disk work, writes (4 threads, because one catalog write runs at a time),
password hashing, and decryption with checksums each have their own group, so none waits for another. Cached media,
staged reads and import writes have three more. Work of 512 KiB or more for decryption and checksums leaves the
event loop, except on a server with one CPU, where a thread only adds work.
[Sizes](performance.md#sizes-for-your-server)

**Memory.** `core/helper_memory.py` lets FFmpeg, archive, PDF and torrent programs start only when their share fits.
`core/heap.py` gives freed memory back to the system.

## Authoritative data and identity

**The catalog in MongoDB is the only truth.** Folder pages are read from it page by page; no whole-drive copy stays
in memory. A file is an ID, a parent, a name, and one Telegram document or an ordered list of parts with offsets,
sizes and checksums.

- **IDs stay, names change.** A move or rename keeps the ID, so links, jobs and positions follow.
- Names are Unicode-normalized, and unique in a folder without regard to upper and lower case.
- The schema version is 5. A database from 2.0–2.2 (schema 4) is upgraded at the start: a compressed copy goes to
  `DATA_DIR` first, and the version number changes last, so an interrupted upgrade goes on at the next start.
  [Steps for people](operations.md#upgrade-from-22-or-earlier)
- A part without a nonce, from an old version, is read as plain bytes.
- A link with a password stores an Argon2id hash. The cookie of an unlock signs the token, the expiry and this
  hash, so a new password ends it.

| Query | How MongoDB answers it |
| --- | --- |
| Folder page | Index on parent, Trash state and sort field. A jump skips index entries from the nearer end and reads only its page. With a type filter sorted by size or date, it also reads what it skips |
| Sorted Starred or Trash page | Partial index on the mark, the kind and the sort field |
| Duplicate name | Unique index on parent and case-folded name |
| Location, breadcrumbs, scope of a link, Trash state | One `$graphLookup` up the parents. For many items, such as search results, it returns each folder once |
| Search | Index of word starts, at most 1,000 matches ranked. The first ones of the index are taken, so a common word costs no more than a rare one, and names that start with the text come from an index on names |
| Drive totals | Counters that every write updates |
| Old deletions, folder preparations, expired links | TTL indexes, after 7 or 30 days |

**Moving a folder to Trash changes one document,** whatever its size: the items inside are hidden through it. Links
inside are revoked in the same step. The totals count at most 5,000 items at once. For more, the catalog document
gets `totals_pending`, and `storage/catalog_totals.py` counts in the background; until then the numbers of the
owner's statistics are behind.

**What the process remembers** (`storage/catalog_cache.py`): folders, recently used files, pending deletions, and
up to 10,000 links for the "Shared" mark. This is safe because one process owns the database, and because of four
rules:

1. A commit marks its data as changing first, and then drops it. An older read that ends later is not remembered.
2. After a commit without an answer, nothing is remembered, and changes wait until MongoDB shows what was saved.
3. Nothing remembered counts while the ownership is unsure, or in a transaction that has changed an item.
4. An answer about a shared folder counts only if nothing changed meanwhile. Otherwise it starts again on one
   snapshot.

Search and shared folders read one MongoDB snapshot for each request. Two pages of a list can still show two states.

### How a write becomes visible

1. Open a transaction and prove the ownership. This locks the ownership record, so nobody can take over before the
   end.
2. Make the change, raise the generation, commit with majority. Unique indexes refuse a double name.
3. Readers see it after the commit.

A failure undoes the whole transaction, also a batch of many items. A short conflict or a failover repeats it for
up to 20 seconds. **After an unclear answer, TGDrive looks up if the change was saved.** The same operation ID can
be sent again.

Jobs, receipts, sessions, settings and backup records are saved alone. On MongoDB 8 this is one command with two
statements: the first fails unless this process owns at least 15 more seconds of its lease, and then the second
does not run. The start checks that the server really does this. Older servers use a transaction.

## Lifecycle

| Event | What happens |
| --- | --- |
| Start | Open the port with a starting page, check MongoDB, take the ownership, load the catalog or set up an empty database, start accounts and jobs |
| MongoDB can't be reached | At the start: stop. Later: refuse changes, and go on when it answers |
| Telegram can't be reached | The drive opens, and folders and names can be changed |
| Data without a catalog | Keep everything and ask the owner. **Never set up an empty drive over it** |
| Another process took over | Refuse changes, then stop, so that the restart policy starts a new one |
| Stop | End media streams, save unfinished work, stop writers, release the ownership, close Telegram |

**The ownership lease** is a lock in MongoDB that is renewed all the time and checked in every write. The process
can renew an expired lease as long as the record still has its name, because a takeover always replaces the name. A
new process waits up to 65 seconds for the old one, for this lease and for the lock on `DATA_DIR`. After a crash it
is about 20 seconds: the free lock on the same `DATA_DIR` proves that the old process is gone.

**Until the drive is open,** nobody can sign in or use a link: pages show a starting page, and everything else gets
`503 STARTING`. The drive does not wait for slow Telegram accounts: after 10 seconds it opens, and they go on
connecting. The Main Bot always starts in the background.

**A stop** gives open requests 10 seconds and media streams 2. Players ask the next process for the rest.

**An empty MongoDB** makes the start look at the pinned message of the channel:

| Found | Result |
| --- | --- |
| A backup of this channel that the key opens | **Restore drive** is offered |
| Surely no pin, and TGDrive can write to the channel | A new drive is set up. Catalog, channel and first settings are one transaction |
| Not sure | Nothing is changed, and the owner decides |

Everything about a drive, also its backup channel, is in MongoDB. The same `.env` on another server opens the same
drive.

## Account identity and selection

Uploads take the account with the least work, first come, first served, Premium first if one is ready. Reads and
uploads of one account share its [limits](performance.md#upload-pipeline-and-smaller-splits), and [open previews
come first](performance.md#shared-download-load-and-queues).

An account that sent 64 MiB or more at less than two thirds of the speed of others at the same time is slow for an
hour. Large parts then take it only if no other account is free. FloodWaits are not counted as sending time, and a
send that waited for more than a quarter of its time is not compared. This is kept in memory only.

- **Never switch accounts to get around a wait.** A FloodWait is saved and holds after a restart. Another account
  may take work that has not started.
- **A part that was sent stays with its account and request ID** on every retry. Only unsent parts may move.
- A FloodWait on *sending* pauses sending for all accounts, because it counts for the channel. Downloads go on.
- Messages to the channel start one second apart. With several healthy bots, the gap gets a fifth shorter after ten
  messages, down to a quarter of a second and never below one message a second for each bot. A FloodWait doubles
  it, up to four seconds, and keeps it above the gap that caused it for an hour.
- An account with a revoked token or without its channel is set aside, and its waiting work goes to others. It is
  tried again after one minute, then with doubled waits up to an hour.
- Accounts have stable IDs, so another order of the tokens changes nothing.

**Connections → Refresh** checks tokens and rights with separate short sessions and sends no message. Two checks
run at once, each with three tries.

## Connection management

New tokens and channel rights are checked with a temporary client **before** they are saved. A revision stops one
browser from overwriting the changes of another. After the save, `ClientPool.reconfigure` changes the running pool:
accounts that did not change keep their work, and no restart is needed.

**Adding an account always works. Removing, turning off or replacing one needs finished jobs and receipts,**
because an upload can need its account again.

Tokens go in and never come out. A Premium sign-in lives in memory for five minutes; its codes and passwords are
not saved, and an unfinished one is revoked at Telegram.

`MainBot` (`telegram/main_bot.py`) starts the bot, checks its rights before it listens, and follows a new token.
For the same bot, pending imports go on. Before another bot replaces it, or it is turned off, `BotMode.retire()`
cancels its imports and removes its temporary copies while it is still connected. The change is saved first, so a
failed save cancels nothing. A failed start is tried again after 30 seconds, or later if Telegram says so. A
problem of the Main Bot never closes the drive.

## Demo access boundaries

[What visitors can do](configuration.md#public-demo-mode)

- **`require_admin` lets demo visitors in.** Each owner-only write must be refused on the server
  ([how](agent/README.md#add-an-api-route)). A hidden button protects nothing.
- Visitors and the demo administrator have cookies that are signed with different keys. Nobody can turn one into
  the other, and a new password ends the sessions that belong to it.
- Only `POST /api/demo/session` starts a visit, so crawlers, links and embeds do not get one. Visits are not
  stored: a flood of visitors costs one signature each.
- The key for visitors exists only while `DEMO_MODE` and `DEMO_OPEN` are on. **`DEMO_OPEN` can't open a private
  drive.**
- **Demo Files** is a folder with the fixed ID `tgdrive-demo-files`. The transaction of each write checks if it
  would change something inside. A job keeps the rights of the visitor who started it, also after a restart, until
  somebody with full access retries it.
- Visitors share one [speed check](performance-tuning.md#speed-check-in-a-public-demo). Joining and starting is one
  step without an `await`, so many visitors cause one measurement. Numbers from a visitor's browser go only into
  the answer to that visitor, and an allowlist decides which facts about the server it contains.
- The page asks for its rights without a cache and keeps management disabled until it knows them. An error of an
  old session can't end a newer one.

## Transfer pipeline

**Receiving and sending are separate.** The browser sends chunks to the server under an **upload receipt**. A
finished receipt becomes a durable **job**, which sends the file to Telegram. Neither waits for the rest of a
batch.

- Uploads, URL and torrent imports, archives and bot downloads claim disk space in one place before they write
  (`STAGING_BUDGET_BYTES`, `MIN_FREE_BYTES`). Files of one archive or torrent share the claim of their parent.
- Jobs are saved alone; changes that wait together share one write. **A message is sent only after its save is
  confirmed.** While a save waits, readers see the last saved state, and a new job stays hidden until its first
  save.
- A cancellation is saved before workers are told. If that save fails, the job goes on.
- While this browser still sends files, the page shows device progress and **Received**. Telegram progress appears
  when the server has all of them. Sending does not wait for this.
- The time left comes from measured bytes of the current stage. After 15 seconds without progress, there is none.

### From a browser to one drive file

1. Check the folder and save a receipt.
2. Receive chunks of 8 MiB into staging. At most two of one file are on their way, and they are written in order.
3. Check the chunks and the folder again, and create one job, or find the one that exists.
4. Save the account, the request identity and the plan of parts. Then send one document or the parts.
5. Add the file to the catalog once, under its operation ID.
6. Save the finished job, then free the staging.

**When is the original safe to delete?**

| The page says | It means |
| --- | --- |
| Device progress is full | All bytes were sent. The server may not have a job yet |
| **You can close this tab** | The server has a saved job for every file |
| **Completed** | The file is in Telegram and in the catalog. **Only now delete the original** |

An upload is accepted when all bytes are checked, flushed to disk and owned by a saved job. From then on **the
staged file can be the only copy**, and database backups do not contain it.

- A repeated creation or completion returns the same receipt or job, also after a restart.
- A file that is chosen again must match the saved checksums, not only name and size.
- Reading, writing, completing and cancelling a receipt take the same lock.
- Chunks do not ask the database. The folder is checked at the completion and again in the catalog transaction.

Code: [uploads.py](../tgdrive/transfers/uploads.py), [transfers.ts](../website/src/features/transfers/transfers.ts),
[deviceUploadStatus.ts](../website/src/features/transfers/deviceUploadStatus.ts).

### What a restart does

| What was running | After the restart |
| --- | --- |
| Upload, browser still sending | Goes on at the saved offset when the browser is there |
| Upload, browser still sending, staged file lost, changed or expired | **Failed**. An open tab sends the file again by itself |
| Accepted upload | Goes on, in the old order, and stores the file once. If the staged file is lost or changed: **Failed** |
| Upload that is already in the catalog | **Completed** |
| Upload that had failed | Keeps its error, its bytes and **Retry**. A lost connection is tried again |
| URL, torrent, archive, PDF or bot import | **Failed. Start it again.** Files that were saved stay, and the workspace is removed |
| Permanent deletion, large copy | Goes on |

**The offset after a restart can be lower than the one that the browser knows,** because it counts only bytes that
the disk has confirmed:

- A planned stop flushes every upload and saves its exact offset, for at most 10 seconds.
- While bytes arrive, the disk confirms them at least every 64 MiB, and the offset is saved every 10 seconds. A
  crash costs about 10 seconds of sending. **Files up to 32 MiB start again from the beginning.**
- If the disk refuses a flush, the offset goes back to the last confirmed byte: the system reports lost bytes only
  once.
- The staged file is cut to the saved offset before other work starts. The first request then compares it with its
  checksums.

`HEAD` gives the offset, and a chunk with another one gets `UPLOAD_OFFSET_CHANGED`. The tab then checks its file
and goes on.

If the receipt has ended, the tab reads its job, accepts a finished one, and otherwise sends the file again with a
new receipt, at most three times. The old failed job is hidden here at once, and on other devices when the server
has the whole file.

**What is saved, and when:** a receipt at its start, every 10 seconds and at its end; a job at its start, before
each message, after each part, when it has to wait, and at its end. Everything between is only in memory. A
database error during a job is temporary: the job tries again, and its result is saved when MongoDB answers.

### Tabs and browser storage

- **A Web Lock for each file** says which tab has it. Other tabs show **Uploading in another tab** and ask for the
  file only when that tab is closed. Without Web Locks, sending from the device is refused. The locks work in one
  browser, not between devices.
- The rows are in `localStorage`, one entry for each file. From 3,000 entries on, new ones go to IndexedDB
  (`largeRecoveryStorage.ts`), because `localStorage` is full at about 7,000. They hold what is needed to go on,
  **not the files**: after the tab is closed, the user chooses them again.
- If the browser can't save, a warning asks to keep the tab open: no other tab knows its uploads.
- To cancel from another tab, the sender is stopped first, then the newest receipt or job is cancelled. **Cancel
  All** sends up to 100 cancellations in one request.

### Adaptive device upload concurrency

The browser measures how fast all its uploads are together, and changes how many files it sends at once
([deviceUploadConcurrency.ts](../website/src/features/transfers/deviceUploadConcurrency.ts)):

| | |
| --- | --- |
| Files at once | Starts with 1, at most 4. Again 1 after the queue was empty |
| Files below 8 MiB | 3 while no larger file is sent. For 30 seconds after pressure, the measured number |
| Order | One selection or folder until all its bytes are sent, then the oldest one that can start |
| Measurement | Windows of 4 seconds in which uploads used at least 70 % of their places |
| One more file | After 2 stable windows (within 25 %). It stays if the next 2 are at least 10 % faster |
| One less | After 2 windows below 65 %, 15 seconds without progress, a network error, or HTTP 408, 429, 500, 502–504 or 520–530 |
| Pause before the next try | 12 seconds after a success, 30 after a failure |
| Not counted | Hidden or paused pages, gaps above 12 seconds, hashing, Telegram work, and waiting for the first byte or for an answer |

A wrong sign-in, a cancellation, a checksum or a full disk do not lower the number. Files that already run always
finish.

### Bounds and retries

**From the browser to the server**

| Problem | What the browser does |
| --- | --- |
| `429` | All new uploads wait, for 5 seconds or the longer `Retry-After` |
| `507` (disk full) | Only this file waits |
| Network error, 408, 502–504, 520–530, or a 404 that is not from TGDrive | All uploads pause. It asks `/healthz` after 2, 4, 8, 15 and then every 30 seconds, for as long as it takes |
| The same, `401`, or for a known receipt `500` and `UPLOAD_OFFSET_CHANGED` | The file tries again for about four minutes without progress, with waits of 2 to 60 seconds. New progress or **Retry** starts the time again |
| Another conflict or a wrong checksum | The owner must act |
| No byte sent and no answer for 60 seconds | The chunk times out. A slow one that moves does not |
| The answer to a creation is lost | It asks again with the same `client_request_id`, when the server answers |
| Signed out | It stops, and goes on after the next sign-in |

**From the server to Telegram**

- After a network error, a send is tried three more times, after 5, 15 and 45 seconds (`retry_wait`). This is the
  same for uploads and for imports whose bytes are on the server. The time and the number of tries are saved.
- Without a confirmed piece for two minutes, a part is sent again. A send without an answer for one minute is
  repeated with the same random ID, so Telegram keeps one message.
- If only the send failed, the uploaded pieces are used again until Telegram has forgotten them. Confirmed
  documents are never sent twice, also after a restart.
- A finished file does not wait for a backup.

The browser keeps at most 30 finished tasks or 2,000 rows, and everything unfinished.

### Cancellation and destination changes

| What happens | Result |
| --- | --- |
| Cancelled before the send / after it | Local bytes are removed / what Telegram has is found and removed first |
| Cancelled after the catalog may have the file | **The messages stay**, because a restore point can list them |
| Destination was moved | The upload follows the ID of the folder |
| Destination is in Trash | It receives, but can't complete: restore the folder or cancel |
| Destination is gone | It is cancelled, and its parts are removed |
| MongoDB does not save | Staged bytes and identities stay, and it tries again |

**Parts of an upload that ended** stay in the channel, and only its job knows them. `TransferMaintenance` looks
every hour and deletes such a message only if all of this is true:

- The job ended with `start_again`, more than a day and less than 7 days ago. For 7 days, the catalog surely
  remembers if it saved the file.
- The catalog has no record of the file, and nobody was adding it.
- No import that can be retried owns the job.
- Telegram still shows the same document under this message ID.

### Bot imports

- The bot saves who sent which message, the destination and the options **before** it confirms the file. The same
  message gives the same import. A new forward is a new one, and [both files
  stay](guides/import.md#upload-through-your-telegram-bot).
- **Allowed Users** are in the settings record `bot-preferences`, which backups contain. The list is checked for
  every message and for every import that has not started. `TELEGRAM_ADMIN_IDS` counts only until a list is saved
  ([ADR 0006](adr/0006-saved-main-bot-settings-override-environment.md)).
- Messages that were sent while TGDrive was off are received later, but not after the bot was turned on or changed.
- `ImportChats` (state in the `bot_chats` collection, not in backups) writes the progress message and the summary,
  with its own limits for each chat. A problem there never touches an import. `TransferRecord.retry_refusal` is the
  one place that decides if a bot import can be retried.

**The temporary copy.** With several healthy accounts, an encrypted import from **20 MiB** can send an unencrypted
copy to the private storage channel, so that all accounts read it. The owner can turn this off.

- The copy has a marker. It is deleted only if the marker and the file match, and TGDrive repeats this until it works.
- **After a restart, only copies of successful imports are deleted by themselves.** All others wait for the owner's
  review. Until then, new imports read through the Main Bot alone.
- An unencrypted import whose copy is uncertain also stops for a review, and is not repeated.

### URL and torrent imports

**Background work shares one number of places,** the resource governor (`core/governor.py`): sending to Telegram,
URL and torrent downloads, preloads and bot imports. It starts with up to 16 places, as many as CPU, memory and
the Telegram accounts have room for, and adds more while files wait. Under pressure it gives out fewer; running work
is not stopped. **Receiving chunks does not use it,** so a browser never waits behind Telegram. How many large files
go to Telegram at once depends on these places and on the bots, because each bot sends one document at a time.

- **Concurrent transfers** changes the limits of URL, torrent and upload work without a restart. Twice as many
  chunks can arrive at once if the memory allows it.
- A URL job exists before its source is asked. Up to 8 more links are open and load slowly, with 64 KiB/s, until
  they get a place. A job gives its place away while it waits for a retry and before it sends to Telegram. [All
  rules](performance.md#url-import-intake)
- An interrupted download goes on with the missing bytes if the source proves that the file is the same. Otherwise
  it starts again.
- A torrent runs in its own `aria2c` process, which checks all pieces and ends before the first file is sent. HTTP
  trackers and web seeds go through a proxy inside TGDrive that blocks private addresses, also after redirects
  ([ADR 0004](adr/0004-aria2-loopback-validating-proxy.md)). UDP trackers have checked addresses, and DHT is
  direct.
- Empty and padding files are left out, but the other files keep their numbers in the torrent.
  [Limits](api.md#torrent-imports)
- `aria2c` locks its workspace. The disk space counts as used until this lock is free.

<a id="zip-archive-jobs"></a>

### Archive jobs

- **Creating** reads files from Telegram straight into the ZIP. **Extracting** unpacks and checks everything on the
  server first, and only then creates folders and files. Both then use the normal upload.
  [Limits](api.md#archive-jobs)
- The source must be unchanged and not in Trash at the start, after each stored part, and before the result is
  used. A destination that gets shared meanwhile stops the job.
- libarchive unpacks in its own process with limits on memory and CPU time, and writes only numbered files into a
  private folder. Names from the archive are checked and never used as paths on the disk.
- One parent job has all files as children, in groups of 16 (`workspace_runner.py`, also for torrents). It saves
  finished files together, every 5 seconds or 25 files. Five failures in a row stop new files, and a retry sends
  the failed ones last.
- Archive and PDF jobs have their own limit: one for each CPU core, up to 16, and never more than **Concurrent
  transfers**.

### Copies

A copy is a new catalog item that lists the same Telegram messages as its original, so
no code may delete the messages of a catalogued file
([ADR 0008](adr/0008-copies-share-telegram-messages.md)).

### Permanent deletion intents

**Permanent deletion removes the items from the catalog and leaves their messages in Telegram** ([ADR
0007](adr/0007-permanent-delete-does-not-wait-for-a-backup.md)). One short transaction saves the intent and revokes
the links. From then on, nobody can see, restore, move or change the item.

Then unfinished uploads into the folder are cancelled. If that fails, or a recovery runs, the item goes back to
Trash with the reason. As soon as a part is removed, it never comes back.

| Size | How |
| --- | --- |
| Up to 1,000 items below the folders | The intent with its list of messages is saved at once in `deletions`, and one transaction removes everything |
| More | The intent waits in `deletion_requests` of the catalog document, with `message_count: 0`. The job lists the messages, saves the whole list in one transaction, and removes up to 1,000 items at a time, the inner ones first |

- **The list of messages is never split over two transactions:** a backup or an older version would refuse half a
  list. Lists above 512 messages use further rows of 512.
- With 1,000 requests waiting, the messages are listed at once again, so that the catalog document stays small.
- The job can stop between any two transactions. A restart makes a new plan from what is left. Large folders go one
  after another.
- **Older versions** can open the drive in every state. They go on with a listed removal and see a request as an
  item in Trash. If `deletion_requests_revision` and the catalog revision differ at the start, an older version has
  changed something: the requests are dropped, and the items stay in Trash.
- A restore turns the pending deletions of the backup into requests, because the messages can have new numbers.

### Finished history

After `TRANSFER_TTL_SECONDS`, finished jobs become small history records, up to 100 in one transaction. They are
part of every backup and can't be retried.

- **History ends:** after 90 days, or for the oldest after 7 days if there are more than 20,000 entries
  (`history_store.py`). Work that runs, can be retried or needs a cleanup stays, with its folder. Receipts and
  operation IDs, which prevent double files, are other records.
- A page has 20 tasks: first the ones of this browser, then the ones of the server. A folder upload is one task
  with all its files, also in a search.
- Pages read an index of tasks that MongoDB can build again from the records. After an upgrade or a restore, it is
  built in the background, and the old way answers until then.
- **Clear history** hides finished jobs and deletes their records. It never touches files, running work, or jobs
  that wait for the review of a temporary copy. Other browsers learn it through `history_cleared`. A hidden job
  that is retried is visible again.
- A newer state from the server always wins over an older answer.

## WebDAV

WebDAV clients use names, the catalog uses IDs. `CatalogNames` finds the last name with
one indexed query and remembers the folders before it. Each remembered folder is
checked against the in-memory folder graph, so a move elsewhere is seen at once.

A `PUT` goes through the same receipt, reservation, checked chunks and durable job as a
browser upload. **It is answered when the job is saved,** because clients time out long
before Telegram has a large file, and look at the file right after. Until the file is
in the catalog, `PendingFiles` shows it from its job, and reads use the staged bytes.
The catalog item gets the ID of the job, so its `ETag` does not change. After a restart
the jobs still have everything.

The job also has the IDs of the files that it replaces. One transaction adds the new
file and moves those to Trash, so a failed upload loses nothing and no moment shows
both or neither. A delete before that marks the job, and the file goes straight to
Trash. An interrupted `PUT` cancels its receipt, and a restart does not continue it,
because WebDAV clients always start again.

A file's own date and its MD5 and SHA-1 are the optional fields `modified_at` and
`checksums` of its `nodes` record. The portable catalog leaves them out, because
released versions refuse unknown fields there. Backups and Channel Replicas hold the
records themselves, so a restore keeps both, and an older version ignores them.

Locks (`webdav/locks.py`) are in memory, by address and not by item. One process serves the drive, so no database
is needed, and RFC 4918 allows them to end with a restart. A change checks them when it begins and again right
before it is saved. A new lock waits for a change that is just being saved. Without this, a client could lock a file,
read it, and then overwrite a version that it never saw. Only WebDAV requests check locks.

A laptop can sleep with a document open. TGDrive therefore remembers up to 1,000 file locks that ended by time, for 24
hours, with the ID of the file that the client knows. It compares this ID only when the token comes back, so changes
from the website and the API count too. If the ID is the same and nobody else has a lock, the client gets its lock back.

App passwords, the switch and empty files are in the `webdav` collection, outside the
catalog and its backups. Older versions ignore it, and also the extra fields of a job:
they store an unfinished replacement under a free name such as `notes (1).txt`.

## Telegram transport and file responses

TGDrive uses Telethon and MTProto, not the HTTP Bot API.

- `Client._upload_parts` encrypts while it sends. `MediaReadCache` decrypts a block once, when it is loaded into
  memory. **The disk cache holds only what came from Telegram,** so an encrypted file stays encrypted there.
  [Encryption](reference.md#stored-file-encryption)
- A read takes only the parts that it needs, so a lost part breaks only the bytes in it. Size, document ID and
  block length are checked every time, and the checksum when a whole part is read, before the last block is sent.
- **A file arrives in order, so one slow account could hold back all of it.** The block that the reader waits for
  goes to another account. The slow connection is replaced, and Telegram gets its open requests again. Waiting
  blocks keep the order of the file. [The numbers](performance.md#automatic-read-ahead)
- A read that stalls gives its place back before another account tries. **An error after
  the headers ends the answer early:** the length is then too short.
- **Telegram keeps a file in the data center of the account that sent it.** An account from another one first needs
  a new connection, which takes two seconds or more and closes after a minute without reads. So reads go first to
  accounts that are connected already, and to the others when those are full. A new connection opens to the end even
  if its first read gives up.
- The catalog has message, size and document ID of every part, so cached bytes need no Telegram, even while all
  accounts wait. An account uses a message again for five minutes. A document that was deleted in Telegram can
  therefore play until its blocks leave the cache. Files from old versions without a document ID ask Telegram each
  time.
- After a finished range, the viewer keeps its place for up to 5 seconds, until the player asks for the next one.

## Media and performance

**Access is checked before every block of 1 MiB,** also for bytes from the cache and after a slow or limited block.
A revoked link, a moved or deleted file, or a sign-out stops the delivery at the next block. Bytes that were sent
can't come back.

Most checks need no database. A lookup is used again, also by later requests for the file, only while:

- no write to the catalog finished or failed since it started,
- the ownership of the database is sure,
- it is less than 30 seconds old, and
- the session, the expiry and the password cookie of the link still count.

So only a change that somebody makes directly in MongoDB takes up to 30 seconds.

Uploaded files keep their original bytes. The large poster of a video is a document of its own in Telegram, listed
with the file, and is saved in the same transaction. Backups and the backup channel include it. [Cache, read-ahead
and preloading](performance.md) · [What can be previewed](formats.md#file-previews)

### Saved positions

The position in a video, audio file or PDF belongs to the ID of the file, so it survives a move. For the owner it
is on the MongoDB record of the file. For visitors it is only in their browser, separate for each link. A link
alone never shows the owner's position.

- **One device writes at a time.** It names the `generation` that it saw *before* **Play**. An answer that comes
  later can't give it the right to write. A newer writer blocks every save of the old one, also the last. [The
  API](api.md#saved-progress)
- Saves: every 30 seconds for the owner, every 5 for visitors, and at once on pause, seek, hiding or closing. A
  finished file saves zero.
- Opening never plays, and never overwrites a position. If the position arrives after **Play**, the page asks and
  does not jump.
- A failed save does not stop the video, and is not kept in the browser instead.
- Audio uses the `video` record, so that older versions can open the drive.
- Saving a position does not change the catalog revision and does not start a backup. A restored position can be old.

## Viewers

- **Next and previous file:** the viewer gets the loaded rows around the file (`previewSiblings.ts`) and stops at
  rows that are not loaded. It replaces its history entry, so Back closes it with one step.
- **Colours in source text:** `highlight.ts` reads the text once, returns pieces of text and never HTML, and
  colours at most 20,000 of them.
- **Failures** are decided in one place, `website/src/features/previews/previewFailure.ts`. An image or audio
  element does not say why it failed, so the viewer asks `/api/v1/file-status` before it blames the browser.

| Problem | Shown |
| --- | --- |
| Telegram or the connection is away, or the file is gone from Telegram | The reason, **Try again** and **Download** |
| This browser can't show the file | The reason and **Download** |
| No access any more, or a password is needed | The unavailable or unlock screen, without **Download** |

## PDF and ZIP preview internals

[Largest files and limits for users](formats.md#file-previews)

**PDF reads** (`website/src/features/previews/pdf/pdfRange.ts`):

| | |
| --- | --- |
| File up to 4 MiB | One request |
| Larger file | The first and last 256 KiB together, because the index is at the end. Then pieces of 64 KiB: PDF.js looks up every page at the start, and larger pieces would load the pictures between them |
| Requests | 4 at once. The newest read goes first, because it is for the page on the screen. Neighbours are joined up to 1 MiB, and one read can ask for 4 MiB |
| Memory for answers | 64 MiB. One larger read runs alone |
| Server busy or connection lost | Goes on from the last byte after 1 and 3 seconds, or the time that the server names (up to 30). Then **Try again**, or when the browser is online. The document stays open |
| Access lost or file changed | The preview ends |
| Pictures | Above 40 megapixels (16 on touch devices) they are left out, and the page says so |
| Search | Starts with the first query, with the page on the screen first. At most 10,000 matches and 4 million characters |
| Outline | At most 2,000 entries |

**Never cancel a read because its page scrolled away:** PDF.js waits for every one. A PDF password stays in the
memory of the browser.

**The PDF.js worker is patched** (`website/scripts/patch-pdf-worker.js`): pictures load only when they are drawn,
and too large ones never. The script refuses a PDF.js version that it does not know, so check it at every update,
with `website/scripts/check-pdf-worker.js` and `tests/browser/test_browser_pdf_ranges.py`. `pdfjs-assets.ts` serves
fonts, character maps and decoders from TGDrive, never from a CDN. XFA and scripts in PDFs stay off.

**Lists of archives** are made in a process of its own, without unpacking files:

| Limit | Value |
| --- | --- |
| Read from the archive | 32 MiB, in blocks of 1 MiB, four in memory |
| Process | 45 seconds, 10 CPU seconds, 384 MiB of address space, 112 MiB of data (enough for `xz -9`). The request ends after 55 seconds |
| At once | Two for each [preview place](performance.md#sizes-for-your-server), and 16 waiting |
| TAR and RAR | A chain of headers. After 32 MiB, 30 seconds, 6 CPU seconds of unpacking or 10,000 entries, the list so far is returned as `incomplete` |
| 7z | Headers at the end, up to 2 MiB packed and 8 MiB unpacked |
| Cache | Five minutes, 2 to 512 MiB by server size. Access is checked for every request, also for cached lists |

`media/archive_headers.py` reads TAR, 7z and RAR itself, because libarchive does not say where a stored file lies.

**One file from an archive** (`GET /api/v1/archive-entry`): the process finds the file and compares the directory
of the ZIP with the header before the file (name, compression, checksum, sizes). Its bytes must end before the next
file starts, so files can't overlap. Then TGDrive reads only these bytes through the cache and unpacks them in
pieces of 1 MiB, never to disk. It stops at the declared size and **holds back the last piece until the checksum
fits**. Files above 64 MiB may be packed at most 200 times. In other formats, only files that are stored unpacked
can be opened.

## Thumbnail rendering internals

[What users see](thumbnails.md)

| Picture | Limits |
| --- | --- |
| Thumbnail | JPEG, longest side 480 pixels, 64 KiB |
| Storyboard | Up to 100 tiles of 240 × 150 in one JPEG, 1 MiB. New ones aim at 512 KiB, so the version before can read them. Sheets in another shape stay stored and count as missing |

All pictures are stored in Telegram. `CACHE_DIR/previews` is a cache for them: 1 % of the disk (512 MiB to 8 GiB),
encrypted with `ENCRYPTION_KEY`, the oldest leave first, and nothing is written with less than 64 MiB free. It is
not in backups, and a cached picture gives nobody access.

**During an upload** the pictures are sent after the file, each with 15 seconds. Waiting for an account does not
count, for up to five minutes. A longer FloodWait skips the picture: **a preview never makes an upload fail.**
Progress can stay at 100 % for that time. A send that may have worked is repeated with the same random ID for up to
60 seconds; after that, one unused encrypted picture can stay in the channel.

A picture that was not sent waits in `unsent-previews` (at most 200, for 3 days). `preview_retry.py` sends it when
nothing else runs, first after 10 minutes, then after up to 6 hours.

**The renderer** (`thumbnail_worker.py`) is a process of its own that can't write files or open a network address,
except the protected loopback source of a rebuild:

| Limit | Value |
| --- | --- |
| At once | [One for every two CPU cores](performance.md#sizes-for-your-server), 1–16, for viewers, and as many for background work |
| Time | 2 seconds for a place, 3 minutes in total, 60 seconds for each frame, 30 CPU seconds |
| Memory | 768 MiB of address space, less data on a small server, one thread. One allocation: 64 MiB, or 256 MiB for pictures |

- **Which frame:** one between 40 % and 60 % of the video, or at ten seconds if the length is unknown, then the
  first one. Only key frames are decoded, because long chains in UHD videos would take too long. Thumbnail and
  poster come from the same frame. It can be black.
- **Phone photos (HEIC) and AVIF** often have many tiles. FFmpeg opens a decoder for each, 300 MB for 48
  megapixels. So `heif.py` reads the order of the tiles, and FFmpeg gets them as one short video: one decoder,
  about 30 MB for any size. If one tile fails, the file keeps its icon.
- **PNG and TIFF above 64 MiB of pixels** are read a few rows at a time with libpng and libtiff, also about 30 MB
  (`picture_rows.py`). Both come with FFmpeg's packages. They work inside the renderer, because a damaged file can
  end the process. Of an interlaced PNG only the first passes are read, a quarter of the width and height.
- **Animated WebP:** FFmpeg can't read it, so the first frame is packed as a picture first.
- JPEGs above 16 megapixels or 8 MiB are decoded smaller.
- **Memory before the start:** `picture_memory.py` reads a picture's size, depth and kind from the first bytes, so a
  small one does not wait for much memory. One that needs more than the
  [budget for previews](performance.md#sizes-for-your-server) runs alone, after the media cache was emptied, and only
  if what viewers may use stays free. If that never happens within 30 seconds, or the server is too small, the file
  keeps its icon and the log says how much was missing. Only a rebuild tries again.
- After any failure the file keeps its icon. The server log has the reason, never a file name.

**A rebuild** reads stored files through the cache, one at a time and with low priority:

- 64 MiB and 16 minutes for each file, 256 MiB for a PDF. PDF, HEIC, HEIF, AVIF, PNG, TIFF and WebP are copied
  to a private temporary file first, which needs free space.
- Network waits are normal here, so FFmpeg is stopped only after 30 seconds without any sign of work, with ends at
  10 minutes for a try and 15 for all.
- `no_artwork` (audio without a picture) and `too_short` (video under 15 seconds) are saved as results. **Missing
  or failed only** skips these files, and videos above 64 MiB that lack only a Storyboard. **Everything (force)**
  tries all again.

## Database safety copies and security

Each backup is one file, `tgdrive-backup.tgdb`: a compressed snapshot of MongoDB, encrypted with AES-256-GCM. Its
key is made from `ENCRYPTION_KEY`, so there is no second secret to keep. It has no file bytes, no browser sessions
and no Premium sign-ins. [How to restore](backup-recovery.md) · [Security](reference.md#security-and-privacy)

- **The pinned message of the channel is how a restore finds the backup.** TGDrive saves the message ID before it
  pins, and calls the backup confirmed only after it has read the pin again. Once an hour it looks at the pins of
  both channels, and makes a new backup if one is gone.
- **Telegram shows the pinned message that was sent last,** not the one that was pinned last. So a backup that
  is older than the current pin is never pinned later: TGDrive sends a new one.
- **A pin that this installation did not set stays, and the owner decides.** `recovery/channel_pins.py` knows the
  own ones by message ID or checksum. Another backup of the same drive may be replaced if it was sent before the
  own newest one. Sent later, it means that a second installation is running. The first backup after a restore may
  replace any backup of the drive.
- **When:** `recovery/schedule.py` compares revisions in memory, so an idle drive sends nothing. A backup is due 10
  minutes after the last change, after 15 minutes of steady changes, and after the set interval without changes.
  The 15 minutes grow to an hour with the processor time of the last backup (120 times as long), and beyond that
  to 20 times as long. This limits the reads from MongoDB (Atlas M0 has a weekly limit) and the messages: at
  most 4 an hour in each channel.
- **The date of a backup is the moment when its reading began,** not when Telegram confirmed it. After an outage
  these can be days apart, and the next backup then follows at once.
- With a backup channel, its cycle also pins the main channel. If it is five minutes late, paused or failing,
  `MongoProtection` makes a backup without it.
- `recovery/storage_check.py` looks at up to 100 stored messages a minute, one round a week, and lists files whose
  messages are gone. Once a week, it downloads the pinned backup, decrypts it, checks it and throws the result
  away.
- **A lost message blocks neither a backup nor a restore.** The file stays in the catalog, and the owner sees its
  name. For a restore from the backup channel, such a part gets a message ID that Telegram never uses, so it can't
  open a wrong message.
- `recovery/legacy_backup.py` reads the backups of 2.0, 2.1 and 2.2 with their original key.

### How a restore switches the catalog

**The whole file is decrypted and authenticated before anything in it is trusted.** It is checked in a private
SQLite file, not in memory. Then:

1. The rows are loaded into side collections (`restore_<id>_<name>`).
2. A short transaction hides the old catalog and saves a marker in `runtime` with the row count of each side
   collection.
3. The side collections are renamed into place, the catalog last.

Every start finishes a switch that has begun, or removes a load that has not. A side collection with too few rows
is never renamed. A catalog beside the marker means that another version used the database meanwhile, and its rows
are kept.

- **Nothing that a backup lists as unfinished is ever repeated.** Unfinished jobs become cancelled history, because
  the new channel has other message IDs. Only pending deletions go on, [as requests](#permanent-deletion-intents).
- A restore signs out all browsers and needs a restart.
- The saved plan of a switch (the manifest) is kept as long as its files are needed. If it can't be read, nothing
  is cleaned up. If it is too large for the server, the start stops and keeps the input. The path of its index can
  have 4,096 bytes.
- The input can have 2000 MiB, but the server also needs [disk and
  memory](backup-recovery.md#restore-after-losing-mongodb) for it.

### Independent backup pacing and verification

[Set it up and read its state](backup-recovery.md#add-a-backup-channel)

| What | Rule |
| --- | --- |
| When | As above, with a pause of at most a day. Nothing starts by itself in the first five minutes. Setup, **Back Up Now** and **Sync now** do not wait for this |
| Copies | Groups of up to 25, checked in one request. Progress is saved after each group |
| Pace | One second between requests. A FloodWait doubles it, up to four seconds. A confirmed backup sets it back |
| Older copies | Trusted, but up to 2,000 an hour are looked at, one round a week. A lost one is copied again |
| Nothing changed | The backup and its pin are looked at every hour. A lost one is made again |
| Errors | Tried again after 30 seconds, then with doubled waits up to an hour. What only the owner can fix waits for **Retry** |

- **Nothing gets around a time that Telegram named,** not a restart, **Sync now**, **Resume** or a new token. It is
  saved. Only a time more than two days away is ignored: the server's clock was wrong when it was saved.
- **Back Up Now** waits about a minute for this channel. If it is paused, waits or fails, the main channel gets the
  backup alone, and this one follows later.
- A copy counts only in the right channel and with the right document. Privacy, rights and auto-delete of the
  channel are checked again and again (one check is good for 30 seconds).
- The bot keeps its session under `DATA_DIR/sessions`, only for the owner of the process.
- The newest confirmed backup file stays on the server for a download. An older one is removed only after the next
  is confirmed. Backups in Telegram are never deleted.

**For changes in `replication/`:** `replica_state.py` has the journal, `replica_transport.py` the bot and the
copies, `replica.py` the order of the steps, and `replica_api.py` the routes.

- Copies, mapping and protected revision change together. The revision moves only after both channels have the backup.
- Save the identity of a send first, and use it again after a doubt. Telegram remembers `random_id` for the [whole
  account](https://core.telegram.org/api/updates#updatemessageid-updates), also in a new session.
  **`RANDOM_ID_DUPLICATE` can mean that the first send still runs:** wait and repeat with the same ID, then check
  the document.
- Run `TGDRIVE_MONGO_TESTS=0 uv run --frozen python -m pytest tests/replication/ -q`. These tests use a fake
  Telegram, so they say nothing about real limits. Try a real restore in both directions with channels that you can
  lose.

## Link kinds, identity and re-copying

Every link is a **Share Link** or a **Download Link**. The kind decides where the owner finds it and which address
is copied. **It has no part in the access check:** scope, expiry, password and revoking are the same, and both
kinds open at both addresses.

- Links from before 2.3 have no kind. A link to a file without a password, with exactly the label `Download link`,
  is a Download Link; all others are Share Links. New Download Links get this label too, and lists leave it out.
  Only a link that this rule would sort wrongly stores its `kind`. A link with a password is always a Share Link.
- **A link is stored only as a hash.** Its token is made from a random share ID and `SESSION_SECRET` with
  HMAC-SHA256, and is checked against the hash before it is copied. With a new secret, sent links still work, but
  can't be copied again.
- Links belong to item IDs, so they follow a move.
- **A visitor's search** reads the folders below the shared one, then looks only there, in one MongoDB snapshot. If
  the drive has more than 5,000 matches for the longest word, it reads the shared folders; otherwise the few
  matches.

## Diagnostic history

**Logs** are a private file in `DATA_DIR`, so they work without MongoDB and Telegram: at most 256 KiB and 30 days,
written at most every two seconds. When it is full, the oldest finished transfers leave first, not the event that
explains a failure. Texts belong to fixed codes, and the copy for support uses only an allowlist. [Read
Logs](guides/transfers.md#read-logs)

`event_watch.py` compares the state of MongoDB, accounts, channel and backups every 15 seconds. It reads only memory.

**Performance history** is in MongoDB for 31 days: minutes for 3 days, then hours. A missing sample is a gap, not a
zero. It is not in backups, and no file operation needs it. [Read the Performance
page](performance-tuning.md#read-the-performance-page)
