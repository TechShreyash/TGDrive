# TGDrive benchmarks

[Docs home](../README.md) · [Find out why your TGDrive is slow](../performance-tuning.md#run-a-speed-check) · [Performance internals](../performance.md)

This page shows how fast TGDrive is on known servers, and how to repeat each
measurement. To find the slowest part of **your own** server, use the
[speed check](../performance-tuning.md#run-a-speed-check). It is much faster and safe to
run on a drive that you use.

**Contents**

- [Results](#results)
- [How to read the results](#how-to-read-the-results)
- [What is measured](#what-is-measured)
- [Repeat the measurement](#repeat-the-measurement)
- [Very large drives](#very-large-drives)
- [Comparisons by hand](#comparisons-by-hand)
- [Limits of these numbers](#limits-of-these-numbers)

## Results

This part is written by `python -m scripts.benchmark report` from the files in
[`results/`](results/). Do not edit it by hand.

<!-- results:start -->

| Run | Date | Revision | Hardware | Cores | Memory MiB | Accounts | Files in the drive | Load from |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB, restart | 2026-12-28 | dev 3eba6c37 | App limited to 1 CPU, 1 GB, MongoDB on the same server | 1 | 1024 | 11 | 50 | the same server |
| App limited to 1 CPU, 1 GB | 2026-12-28 | dev 3eba6c37 | App limited to 1 CPU, 1 GB, MongoDB on the same server | 1 | 1024 | 11 | 50 | the same server |
| App limited to 1 CPU, 512 MB, restart | 2026-12-28 | dev 3eba6c37 | App limited to 1 CPU, 512 MB, MongoDB on the same server | 1 | 512 | 11 | 50 | the same server |
| App limited to 1 CPU, 512 MB | 2026-12-28 | dev 3eba6c37 | App limited to 1 CPU, 512 MB, MongoDB on the same server | 1 | 512 | 11 | 50 | the same server |
| 2 vCPU, 4 GB, restart | 2026-12-28 | dev 3eba6c37 | 2 vCPU, 4 GB, MongoDB on the same server | 2 | 2048 | 11 | 50 | the same server |
| 2 vCPU, 4 GB | 2026-12-28 | dev 3eba6c37 | 2 vCPU, 4 GB, MongoDB on the same server | 2 | 2048 | 11 | 50 | the same server |

### People browsing

| Run | Load | Requests | p50 ms | p95 ms | p99 ms | Requests/s | Errors | CPU % | Memory MiB | Ping p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | 25 people | 608 | 2.5 | 8.9 | 12.6 | 38.7 | 0 | 19.3 | 131 | 1.7 |
| App limited to 1 CPU, 1 GB | 100 people | 2492 | 2.9 | 11.8 | 19.1 | 155.8 | 0 | 33 | 132 | 2.9 |
| App limited to 1 CPU, 1 GB | 300 people | 6707 | 45.4 | 167.9 | 235.8 | 418.8 | 0 | 95.2 | 139 | 62.3 |
| App limited to 1 CPU, 512 MB | 25 people | 601 | 2.5 | 11.6 | 15.4 | 38.2 | 0 | 20.2 | 133 | 1.2 |
| App limited to 1 CPU, 512 MB | 100 people | 2428 | 3.2 | 18.6 | 30.6 | 152.4 | 0 | 36.8 | 134 | 8.8 |
| App limited to 1 CPU, 512 MB | 300 people | 6381 | 75.6 | 276.1 | 363 | 397.4 | 0 | 95.3 | 143 | 88.3 |
| 2 vCPU, 4 GB | 25 people | 586 | 2.5 | 7.8 | 28.4 | 36.9 | 0 | 9.5 | 125 | 1.4 |
| 2 vCPU, 4 GB | 100 people | 2436 | 2.9 | 10.3 | 16.7 | 152.9 | 0 | 16 | 127 | 2.7 |
| 2 vCPU, 4 GB | 300 people | 6683 | 41 | 180.6 | 264.2 | 418 | 0 | 46.4 | 138 | 64.1 |

### Drive pages

| Run | Load | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | first page of the top folder | 20 | 2.3 | 2.3 | 2.5 | 0 |
| App limited to 1 CPU, 1 GB | first page of a folder with 12 items | 20 | 2.4 | 3.1 | 4.2 | 0 |
| App limited to 1 CPU, 1 GB | same folder by size | 20 | 2.4 | 2.4 | 2.4 | 0 |
| App limited to 1 CPU, 1 GB | search for a common word | 20 | 1.5 | 1.6 | 1.6 | 0 |
| App limited to 1 CPU, 1 GB | search for a rare word | 20 | 1.5 | 1.5 | 1.5 | 0 |
| App limited to 1 CPU, 1 GB | recent files | 20 | 4.1 | 7.6 | 7.6 | 0 |
| App limited to 1 CPU, 1 GB | status | 20 | 1.1 | 1.1 | 1.4 | 0 |
| App limited to 1 CPU, 512 MB | first page of the top folder | 20 | 2.3 | 2.4 | 2.4 | 0 |
| App limited to 1 CPU, 512 MB | first page of a folder with 12 items | 20 | 2.4 | 2.4 | 2.5 | 0 |
| App limited to 1 CPU, 512 MB | same folder by size | 20 | 2.4 | 2.4 | 2.5 | 0 |
| App limited to 1 CPU, 512 MB | search for a common word | 20 | 1.5 | 1.5 | 1.6 | 0 |
| App limited to 1 CPU, 512 MB | search for a rare word | 20 | 1.5 | 1.5 | 1.5 | 0 |
| App limited to 1 CPU, 512 MB | recent files | 20 | 3.3 | 4.2 | 4.5 | 0 |
| App limited to 1 CPU, 512 MB | status | 20 | 1.1 | 1.1 | 1.2 | 0 |
| 2 vCPU, 4 GB | first page of the top folder | 20 | 2.3 | 2.3 | 2.4 | 0 |
| 2 vCPU, 4 GB | first page of a folder with 12 items | 20 | 2.4 | 2.4 | 2.4 | 0 |
| 2 vCPU, 4 GB | same folder by size | 20 | 2.4 | 2.4 | 2.5 | 0 |
| 2 vCPU, 4 GB | search for a common word | 20 | 1.5 | 1.6 | 1.7 | 0 |
| 2 vCPU, 4 GB | search for a rare word | 20 | 1.5 | 1.5 | 1.5 | 0 |
| 2 vCPU, 4 GB | recent files | 20 | 3.3 | 3.8 | 5.1 | 0 |
| 2 vCPU, 4 GB | status | 20 | 1.1 | 1.2 | 1.2 | 0 |

### Changes

| Run | Load | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | create a folder | 20 | 5.6 | 8.5 | 13.2 | 0 |
| App limited to 1 CPU, 1 GB | rename a folder | 20 | 6.3 | 7.3 | 9.8 | 0 |
| App limited to 1 CPU, 1 GB | trash a folder | 20 | 7.9 | 11.6 | 12.8 | 0 |
| App limited to 1 CPU, 1 GB | restore a folder | 20 | 9.1 | 11.6 | 11.7 | 0 |
| App limited to 1 CPU, 512 MB | create a folder | 20 | 5.8 | 7 | 7.2 | 0 |
| App limited to 1 CPU, 512 MB | rename a folder | 20 | 6.3 | 7.6 | 7.7 | 0 |
| App limited to 1 CPU, 512 MB | trash a folder | 20 | 7.9 | 9.6 | 10.5 | 0 |
| App limited to 1 CPU, 512 MB | restore a folder | 20 | 9.2 | 10.5 | 10.6 | 0 |
| 2 vCPU, 4 GB | create a folder | 20 | 5.3 | 7.8 | 7.8 | 0 |
| 2 vCPU, 4 GB | rename a folder | 20 | 5.8 | 9.5 | 10.8 | 0 |
| 2 vCPU, 4 GB | trash a folder | 20 | 7.6 | 10.2 | 11.7 | 0 |
| 2 vCPU, 4 GB | restore a folder | 20 | 8.7 | 11.9 | 12.9 | 0 |

### Small uploads

| Run | Load | Accepted s | Saved s | Files/min | Lost | Twice | Wrong checksums | Errors | CPU % | Memory MiB | Ping p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | 100 files of 100 KiB | 4.5 | 47.9 | 125 | 0 | 0 | 0 | 0 | 94.4 | 148 | 4.3 |
| App limited to 1 CPU, 512 MB | 100 files of 100 KiB | 5.9 | 48 | 125 | 0 | 0 | 0 | 0 | 97.9 | 152 | 9.5 |
| 2 vCPU, 4 GB | 100 files of 100 KiB | 3.1 | 47.8 | 126 | 0 | 0 | 0 | 0 | 45.1 | 148 | 2.1 |

### Large upload

| Run | Load | To the server Mbps | Then to Telegram s | Whole way Mbps | CPU % | Memory MiB | Ping p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | 1024 MiB | 403.9 | 67.3 | 97 | 27.9 | 603 | 2.2 |
| App limited to 1 CPU, 512 MB | 1024 MiB | 394.6 | 67.6 | 96.1 | 29.1 | 375 | 2.1 |
| 2 vCPU, 4 GB | 1024 MiB | 452.4 | 66.3 | 100.7 | 12.6 | 691 | 2 |

### Large download

| Run | Load | First byte ms | Mbps | Checksum | CPU % | Memory MiB | Ping p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | 1024 MiB, cold | 135.3 | 700.8 | equal | 99.3 | 805 | 32.9 |
| App limited to 1 CPU, 1 GB | 1024 MiB, warm | 33.6 | 1224.4 | equal | 99.3 | 977 | 44.9 |
| App limited to 1 CPU, 512 MB | 1024 MiB, cold | 125.2 | 652.1 | equal | 95.9 | 512 | 15 |
| App limited to 1 CPU, 512 MB | 1024 MiB, warm | 17.6 | 866.5 | equal | 91.5 | 512 | 20.1 |
| 2 vCPU, 4 GB | 1024 MiB, cold | 98.7 | 769.8 | equal | 56.2 | 900 | 13.6 |
| 2 vCPU, 4 GB | 1024 MiB, warm | 171.7 | 1492.7 | equal | 55.9 | 1406 | 8.7 |

### Seeking, first byte

| Run | Load | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | cold cache | 20 | 5.2 | 53.2 | 212.4 | 0 |
| App limited to 1 CPU, 1 GB | warm cache | 20 | 1.7 | 6.6 | 11.7 | 0 |
| App limited to 1 CPU, 512 MB | cold cache | 20 | 5.2 | 52.3 | 63.5 | 0 |
| App limited to 1 CPU, 512 MB | warm cache | 20 | 3.1 | 13.2 | 15.5 | 0 |
| 2 vCPU, 4 GB | cold cache | 20 | 5.8 | 84.4 | 96.3 | 0 |
| 2 vCPU, 4 GB | warm cache | 20 | 1.9 | 4.1 | 5.1 | 0 |

### Viewers

| Run | Load | Requests | p50 ms | p95 ms | p99 ms | Stalls | Stalled s | Total Mbps | Errors | CPU % | Memory MiB | Ping p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | 10 at 6 Mbps | 40 | 4.5 | 49.2 | 58.3 | 0 | 0 | 87.4 | 0 | 98.1 | 1024 | 1.9 |
| App limited to 1 CPU, 1 GB | 40 at 6 Mbps | 160 | 48.2 | 234.4 | 326.8 | 0 | 0 | 340.2 | 0 | 40 | 1023 | 5.4 |
| App limited to 1 CPU, 1 GB | 120 at 6 Mbps | 480 | 201.5 | 405.1 | 468.1 | 0 | 0 | 974.1 | 0 | 93.2 | 1024 | 14.9 |
| App limited to 1 CPU, 1 GB | 200 at 6 Mbps | 605 | 603.5 | 757.5 | 779.2 | 200 | 411.4 | 1177.5 | 0 | 99.2 | 1023 | 11.8 |
| App limited to 1 CPU, 512 MB | 10 at 6 Mbps | 40 | 4.8 | 73.6 | 105.9 | 0 | 0 | 89 | 0 | 76 | 511 | 1.1 |
| App limited to 1 CPU, 512 MB | 40 at 6 Mbps | 160 | 24.9 | 95.2 | 127 | 0 | 0 | 350.7 | 0 | 43.4 | 512 | 2.6 |
| App limited to 1 CPU, 512 MB | 120 at 6 Mbps | 410 | 354 | 1005.2 | 1068 | 120 | 110.4 | 853 | 0 | 85.2 | 512 | 6.2 |
| App limited to 1 CPU, 512 MB | 200 at 6 Mbps | 433 | 1292.9 | 1484 | 1497.3 | 201 | 1443.2 | 810.5 | 0 | 68 | 512 | 4.9 |
| 2 vCPU, 4 GB | 10 at 6 Mbps | 40 | 2.2 | 75.7 | 146.4 | 0 | 0 | 88.6 | 0 | 57.3 | 1516 | 1.4 |
| 2 vCPU, 4 GB | 40 at 6 Mbps | 160 | 4.6 | 27.5 | 66.4 | 0 | 0 | 354.8 | 0 | 12.7 | 1561 | 2.2 |
| 2 vCPU, 4 GB | 120 at 6 Mbps | 480 | 73.2 | 186.5 | 204.5 | 0 | 0 | 1027.8 | 0 | 30.7 | 1561 | 5.3 |
| 2 vCPU, 4 GB | 200 at 6 Mbps | 647 | 189.7 | 814.3 | 1000.2 | 182 | 280.5 | 1353.4 | 0 | 48.2 | 1398 | 7.4 |

### Restart during uploads

| Run | Load | Ready again s | Lost | Twice | Wrong checksums | Errors |
| --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB, restart | 100 accepted files, 5 saved before | 6.6 | 0 | 0 | 0 | 0 |
| App limited to 1 CPU, 512 MB, restart | 100 accepted files, 9 saved before | 6.5 | 0 | 0 | 0 | 0 |
| 2 vCPU, 4 GB, restart | 100 accepted files, 9 saved before | 6.4 | 0 | 0 | 0 | 0 |

<!-- results:end -->

## How to read the results

- **p50, p95, p99:** half of all requests, 95%, or 99% of them were at least this fast.
  p95 shows what a person notices on a normal day.
- **Ping:** a tiny request during the load. A high value means that the whole server
  reacted late, not only the measured page.
- **CPU % and memory:** the highest reading during the scenario. 100% means all assigned
  CPU cores.
- **Stalls:** how often a video ran out of data. A player keeps three seconds ready in
  this test.
- **Hardware:** the server has 2 vCPU and 4 GB. TGDrive may use only the **Cores** and
  **Memory MiB** in the table. MongoDB runs beside it, outside of these limits.
- **Cold and warm:** a cold read comes from Telegram. A warm read comes from the cache of
  the server. With 20 jumps in one file, some cold ones land in a part that TGDrive has
  already read ahead. p95 shows a jump that had to wait for Telegram.
- **Lost, twice, wrong checksums:** these must always be 0.
- **1 Mbps** is one million bits each second. 8 Mbps are about 1 MB each second.

Compare two runs only when the hardware, the number of accounts, the place of MongoDB and
the options are equal. Repeat a run three times before you trust a difference below 20%.

## What is measured

| Scenario | What happens |
| --- | --- |
| `people` | 25, 100 and 300 people open folders, search and look at their transfers, with a pause of up to a second between clicks |
| `catalog` | One listing or search after the other: the top folder, the largest folder, by size, a common and a rare word, recent files, status |
| `changes` | One change after the other: create, rename, trash and restore a folder |
| `small` | 100 files of 100 KiB, eight at once, until each one is saved in Telegram |
| `large` | One file of 1 GiB up, then down with an empty and with a filled cache. The checksum is compared |
| `seeks` | 20 jumps to random places of the large file, cold and warm |
| `viewers` | 10, 40, 120 and 200 people watch the large file at 6 Mbps, each from another place |
| `restart` | Files are sent, then the app restarts. Each accepted file must be there exactly once |

The reference server has 2 vCPU and 4 GB memory, with MongoDB on the same server. The same
scenarios also run with the app container limited to 1 CPU and 512 MB, and to 1 CPU and
1 GB.

## Repeat the measurement

> [!WARNING]
> Use a separate test drive with its own bots, channel and database. The suite makes heavy
> load and uploads several gigabytes to Telegram. Never use it on a server that belongs to
> somebody else.

1. Install a [test drive with MongoDB on the same server](../setup.md#mongodb-on-the-same-server)
   from the source code of the version that you measure.
2. The suite needs Python 3.12 or newer and no other packages. It can also run on a second
   machine near the server.
3. Run it from the source directory:

   ~~~bash
   export TGDRIVE_BENCHMARK_PASSWORD='the password of the test drive'
   python3 -m scripts.benchmark run --private-instance \
     --url http://127.0.0.1:8000 \
     --label "2 vCPU, 4 GB" --revision v2.3.0 \
     --hardware "2 vCPU, 4 GB, NVMe, MongoDB on the same server" \
     --output docs/benchmarks/results/2cpu-4gb.json
   ~~~

4. Measure a restart separately, because it stops the app:

   ~~~bash
   python3 -m scripts.benchmark run --private-instance --scenarios restart \
     --restart-command "docker compose restart app" \
     --label "2 vCPU, 4 GB, restart" --revision v2.3.0 \
     --hardware "2 vCPU, 4 GB, NVMe, MongoDB on the same server" \
     --output docs/benchmarks/results/2cpu-4gb-restart.json
   ~~~

5. Write the tables of this page:

   ~~~bash
   python3 -m scripts.benchmark report
   ~~~

The suite puts everything into one folder called `benchmark-…` and removes it at the end.
If it is killed, delete this folder yourself.

A result file holds the label, revision and hardware that you typed, the number of accounts
and files, and the measured values. It never holds addresses, account names, passwords or
file names. Read `--label` and `--hardware` again before you publish a file.

Choose single parts with `--scenarios people,catalog`, and smaller loads with `--people`,
`--viewers`, `--small-files`, `--large-mib` and `--seconds`.

To measure a small server, limit the app: set `TGDRIVE_MEMORY_LIMIT=512m` in `.env`, and
add the CPU limit in a file `compose.benchmark.yaml`:

~~~yaml
services:
    app:
        cpus: 1
~~~

## Very large drives

Listings and searches are measured in drives with 10,000, 100,000 and 1,000,000 items. The
rows are synthetic: they have names and sizes, but no bytes in Telegram. They only go into
a database whose name starts with `tgdrive_benchmark`.

1. Give the test drive such a database in `compose.benchmark.yaml`:

   ~~~yaml
   services:
       app:
           environment:
               MONGODB_DATABASE: tgdrive_benchmark
   ~~~

2. Tell Docker Compose about all files, and allow the app to use the new database:

   ~~~bash
   export COMPOSE_FILE=compose.yaml:compose.server.yaml:compose.mongodb.yaml:compose.benchmark.yaml
   docker compose exec mongodb sh -c 'mongosh --quiet -u root -p "$MONGO_INITDB_ROOT_PASSWORD" --eval "
     db.getSiblingDB(\"tgdrive\").grantRolesToUser(\"tgdrive\",
       [{ role: \"readWrite\", db: \"tgdrive_benchmark\" }])"'
   ~~~

3. Start the drive once with the empty database, then stop it and add the rows:

   ~~~bash
   docker compose up -d --wait app
   docker compose stop app
   docker compose run --rm -v "$PWD/scripts:/app/scripts:ro" app \
     python -m scripts.benchmark grow 100000
   docker compose up -d --wait app
   ~~~

4. Measure it:

   ~~~bash
   python3 -m scripts.benchmark run --private-instance \
     --scenarios catalog,changes,people \
     --label "2 vCPU, 4 GB, 100,000 items" --revision v2.3.0 \
     --hardware "2 vCPU, 4 GB, NVMe, MongoDB on the same server" \
     --output docs/benchmarks/results/2cpu-4gb-100k.json
   ~~~

Stop the app before the next `grow`, which replaces the earlier rows. `shrink` in place of
`grow 100000` removes them.

The command refuses a database with another name, one that a running app uses, and one with
real files. A drive with synthetic rows is only for this test. Do not restore its backups
into a real drive.

## Comparisons by hand

Some questions need another setup for each run. Fill in these tables from the result files.
Cells with “not measured” are open.

**Number of bots.** Run `large,seeks,viewers` with 1, 2 and 10 bots on the same server.

| Bots | Whole upload Mbps | Cold download Mbps | Cold seek p95 ms | Stalls with 40 viewers |
| --- | --- | --- | --- | --- |
| 1 | not measured | not measured | not measured | not measured |
| 2 | not measured | not measured | not measured | not measured |
| 10 | not measured | not measured | not measured | not measured |

**MongoDB on the same server or in another region.** Run `people,catalog,changes` twice.

| MongoDB | Listing p95 ms | Search p95 ms | Change p95 ms | 100 people p95 ms |
| --- | --- | --- | --- | --- |
| Same server | not measured | not measured | not measured | not measured |
| Atlas, other region | not measured | not measured | not measured | not measured |

**Version 2.2 and 2.3.** The suite uses the API of version 2.3. For 2.2, measure the same
1 GiB file by hand in the browser: upload until the file appears, a first download, and a
second download.

| Version | To the server Mbps | To Telegram Mbps | Cold download Mbps | Warm download Mbps |
| --- | --- | --- | --- | --- |
| 2.2 | not measured | not measured | not measured | not measured |
| 2.3 | not measured | not measured | not measured | not measured |

**Import through the bot, with and without temporary copies.** Encryption is on and at
least two storage accounts are healthy.

1. Send the same file of 1 GiB or more to the main bot.
2. Take the times from [Transfers](../guides/transfers.md) and note every Telegram wait.
3. Turn on **Keep unencrypted copies out of the storage channel** and send it again.
4. Alternate between both settings until each one has at least three runs. Use the median.

| Setting | Runs | Whole import s | Receiving s | Uploading s | Telegram waits |
| --- | --- | --- | --- | --- | --- |
| Temporary copies allowed | not measured | not measured | not measured | not measured | not measured |
| Kept out of the channel | not measured | not measured | not measured | not measured | not measured |

If temporary copies do not make the whole import at least 25% faster, the setting that
keeps them out becomes the default.

## Limits of these numbers

- The load often comes from the same server. It then takes a part of the CPU, which a real
  visitor would not. The table says where the load came from.
- Telegram decides how fast an account may work. The same test can differ from day to day.
- Drawing the page in the browser, browser upload speed at home, and HTTP/2 or HTTP/3 of a
  reverse proxy are not part of the suite.
