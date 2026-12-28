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
| App limited to 1 CPU, 1 GB, restart | 2026-12-28 | dev 15bd0a4c | App limited to 1 CPU, 1 GB, MongoDB on the same server | 1 | 1024 | 11 | 95 | the same server |
| App limited to 1 CPU, 1 GB | 2026-12-28 | dev 15bd0a4c | App limited to 1 CPU, 1 GB, MongoDB on the same server | 1 | 1024 | 11 | 95 | the same server |
| App limited to 1 CPU, 512 MB, restart | 2026-12-28 | dev 15bd0a4c | App limited to 1 CPU, 512 MB, MongoDB on the same server | 1 | 512 | 11 | 95 | the same server |
| App limited to 1 CPU, 512 MB | 2026-12-28 | dev 15bd0a4c | App limited to 1 CPU, 512 MB, MongoDB on the same server | 1 | 512 | 11 | 95 | the same server |
| 2 vCPU, 4 GB, restart | 2026-12-28 | dev 15bd0a4c | 2 vCPU, 4 GB, MongoDB on the same server | 2 | 2048 | 11 | 95 | the same server |
| 2 vCPU, 4 GB | 2026-12-28 | dev 15bd0a4c | 2 vCPU, 4 GB, MongoDB on the same server | 2 | 2048 | 11 | 95 | the same server |

### People browsing

| Run | Load | Requests | p50 ms | p95 ms | p99 ms | Requests/s | Errors | CPU % | Memory MiB | Ping p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | 25 people | 598 | 2.4 | 5.8 | 9.1 | 37.7 | 0 | 17.8 | 129 | 1.6 |
| App limited to 1 CPU, 1 GB | 100 people | 2452 | 2.8 | 9.3 | 16.3 | 154.5 | 0 | 29.8 | 130 | 2.1 |
| App limited to 1 CPU, 1 GB | 300 people | 6822 | 35.5 | 189.6 | 288.1 | 425.8 | 0 | 92.1 | 139 | 42.6 |
| App limited to 1 CPU, 512 MB | 25 people | 611 | 2.5 | 8.2 | 11.4 | 38.4 | 0 | 19.5 | 130 | 1.4 |
| App limited to 1 CPU, 512 MB | 100 people | 2481 | 3 | 14 | 31.4 | 155.7 | 0 | 32.5 | 131 | 4 |
| App limited to 1 CPU, 512 MB | 300 people | 6544 | 57.3 | 226.7 | 356.4 | 408.2 | 0 | 94.1 | 139 | 70.7 |
| 2 vCPU, 4 GB | 25 people | 620 | 2.4 | 4.9 | 7.1 | 39.1 | 0 | 7.9 | 157 | 1.2 |
| 2 vCPU, 4 GB | 100 people | 2439 | 2.8 | 7.3 | 11.9 | 152.9 | 0 | 13.6 | 158 | 2 |
| 2 vCPU, 4 GB | 300 people | 7044 | 16.8 | 101.6 | 171.5 | 442.1 | 0 | 43 | 165 | 31.4 |

### Drive pages

| Run | Load | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | first page of the top folder | 20 | 2.4 | 2.5 | 2.5 | 0 |
| App limited to 1 CPU, 1 GB | first page of a folder with 12 items | 20 | 2.4 | 2.4 | 2.6 | 0 |
| App limited to 1 CPU, 1 GB | same folder by size | 20 | 2.4 | 2.5 | 2.5 | 0 |
| App limited to 1 CPU, 1 GB | search for a common word | 20 | 1.5 | 1.6 | 1.6 | 0 |
| App limited to 1 CPU, 1 GB | search for a rare word | 20 | 1.5 | 1.5 | 1.6 | 0 |
| App limited to 1 CPU, 1 GB | recent files | 20 | 4.1 | 4.3 | 4.7 | 0 |
| App limited to 1 CPU, 1 GB | status | 20 | 1.1 | 1.2 | 1.3 | 0 |
| App limited to 1 CPU, 512 MB | first page of the top folder | 20 | 2.4 | 2.4 | 2.4 | 0 |
| App limited to 1 CPU, 512 MB | first page of a folder with 12 items | 20 | 2.4 | 2.9 | 3 | 0 |
| App limited to 1 CPU, 512 MB | same folder by size | 20 | 2.4 | 2.4 | 2.5 | 0 |
| App limited to 1 CPU, 512 MB | search for a common word | 20 | 1.5 | 1.5 | 1.6 | 0 |
| App limited to 1 CPU, 512 MB | search for a rare word | 20 | 1.5 | 1.5 | 1.6 | 0 |
| App limited to 1 CPU, 512 MB | recent files | 20 | 4.1 | 4.3 | 4.6 | 0 |
| App limited to 1 CPU, 512 MB | status | 20 | 1.1 | 1.2 | 1.2 | 0 |
| 2 vCPU, 4 GB | first page of the top folder | 20 | 2.5 | 2.5 | 2.5 | 0 |
| 2 vCPU, 4 GB | first page of a folder with 12 items | 20 | 2.4 | 2.5 | 2.5 | 0 |
| 2 vCPU, 4 GB | same folder by size | 20 | 2.4 | 2.7 | 3.4 | 0 |
| 2 vCPU, 4 GB | search for a common word | 20 | 1.5 | 1.6 | 1.7 | 0 |
| 2 vCPU, 4 GB | search for a rare word | 20 | 1.5 | 1.6 | 1.6 | 0 |
| 2 vCPU, 4 GB | recent files | 20 | 4.2 | 4.5 | 4.6 | 0 |
| 2 vCPU, 4 GB | status | 20 | 1.2 | 1.2 | 1.3 | 0 |

### Changes

| Run | Load | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | create a folder | 20 | 5.8 | 7.1 | 8 | 0 |
| App limited to 1 CPU, 1 GB | rename a folder | 20 | 6.3 | 8.2 | 11.3 | 0 |
| App limited to 1 CPU, 1 GB | trash a folder | 20 | 8 | 9.4 | 9.9 | 0 |
| App limited to 1 CPU, 1 GB | restore a folder | 20 | 9.1 | 11.1 | 13.9 | 0 |
| App limited to 1 CPU, 512 MB | create a folder | 20 | 6 | 7.7 | 8.4 | 0 |
| App limited to 1 CPU, 512 MB | rename a folder | 20 | 6.3 | 7.6 | 8.1 | 0 |
| App limited to 1 CPU, 512 MB | trash a folder | 20 | 7.9 | 9.2 | 9.3 | 0 |
| App limited to 1 CPU, 512 MB | restore a folder | 20 | 9.2 | 14 | 14.6 | 0 |
| 2 vCPU, 4 GB | create a folder | 20 | 5.8 | 9 | 9.4 | 0 |
| 2 vCPU, 4 GB | rename a folder | 20 | 6.4 | 7.9 | 8.8 | 0 |
| 2 vCPU, 4 GB | trash a folder | 20 | 8 | 9.4 | 10.8 | 0 |
| 2 vCPU, 4 GB | restore a folder | 20 | 9.2 | 12.4 | 15.9 | 0 |

### Small uploads

| Run | Load | Accepted s | Saved s | Files/min | Lost | Twice | Wrong checksums | Errors | CPU % | Memory MiB | Ping p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | 100 files of 100 KiB | 3.2 | 47.6 | 126 | 0 | 0 | 0 | 0 | 84.8 | 148 | 2.5 |
| App limited to 1 CPU, 512 MB | 100 files of 100 KiB | 4.6 | 48 | 125 | 0 | 0 | 0 | 0 | 92.4 | 149 | 5.5 |
| 2 vCPU, 4 GB | 100 files of 100 KiB | 1.8 | 47.5 | 126 | 0 | 0 | 0 | 0 | 38 | 180 | 1.3 |

### Large upload

| Run | Load | To the server Mbps | Then to Telegram s | Whole way Mbps | CPU % | Memory MiB | Ping p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | 1024 MiB | 418.2 | 24 | 192.8 | 70.5 | 549 | 3.2 |
| App limited to 1 CPU, 512 MB | 1024 MiB | 401.1 | 22.5 | 195.5 | 73.4 | 347 | 3.4 |
| 2 vCPU, 4 GB | 1024 MiB | 407.7 | 22.5 | 197.2 | 36.8 | 594 | 3.1 |

### Large download

| Run | Load | First byte ms | Mbps | Checksum | CPU % | Memory MiB | Ping p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | 1024 MiB, cold | 398 | 879.2 | equal | 99.4 | 879 | 33 |
| App limited to 1 CPU, 1 GB | 1024 MiB, warm | 31 | 1273.8 | equal | 97.5 | 993 | 42 |
| App limited to 1 CPU, 512 MB | 1024 MiB, cold | 377.2 | 685.7 | equal | 82.9 | 511 | 12.4 |
| App limited to 1 CPU, 512 MB | 1024 MiB, warm | 21.2 | 963.6 | equal | 90.8 | 512 | 20.6 |
| 2 vCPU, 4 GB | 1024 MiB, cold | 331 | 933.8 | equal | 58.5 | 981 | 17.5 |
| 2 vCPU, 4 GB | 1024 MiB, warm | 59.5 | 1625.6 | equal | 59.5 | 1251 | 7.5 |

### Seeking, first byte

| Run | Load | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | cold cache | 20 | 55.6 | 65.8 | 87.4 | 0 |
| App limited to 1 CPU, 1 GB | warm cache | 20 | 1.8 | 4.1 | 5.2 | 0 |
| App limited to 1 CPU, 512 MB | cold cache | 20 | 57.1 | 66.3 | 67.9 | 0 |
| App limited to 1 CPU, 512 MB | warm cache | 20 | 3.3 | 4.5 | 21.1 | 0 |
| 2 vCPU, 4 GB | cold cache | 20 | 54.3 | 61.8 | 61.9 | 0 |
| 2 vCPU, 4 GB | warm cache | 20 | 1.9 | 5 | 59.5 | 0 |

### Viewers

| Run | Load | Requests | p50 ms | p95 ms | p99 ms | Stalls | Stalled s | Total Mbps | Errors | CPU % | Memory MiB | Ping p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB | 10 at 6 Mbps | 40 | 5.3 | 142.8 | 248.9 | 0 | 0 | 88.2 | 0 | 98.8 | 584 | 1.9 |
| App limited to 1 CPU, 1 GB | 40 at 6 Mbps | 160 | 86.2 | 463.2 | 527.3 | 0 | 0 | 343.6 | 0 | 68.5 | 816 | 20.2 |
| App limited to 1 CPU, 1 GB | 120 at 6 Mbps | 482 | 356.4 | 742.3 | 827.4 | 75 | 20.9 | 967.3 | 0 | 92.7 | 945 | 25 |
| App limited to 1 CPU, 1 GB | 200 at 6 Mbps | 601 | 597.3 | 1259.9 | 1399.1 | 306 | 569.4 | 1084.4 | 0 | 81.6 | 919 | 13 |
| App limited to 1 CPU, 512 MB | 10 at 6 Mbps | 40 | 4.8 | 62.3 | 68.2 | 0 | 0 | 88.5 | 0 | 79.5 | 445 | 2 |
| App limited to 1 CPU, 512 MB | 40 at 6 Mbps | 160 | 75.8 | 225.9 | 274.6 | 0 | 0 | 345.1 | 0 | 72.4 | 511 | 7.4 |
| App limited to 1 CPU, 512 MB | 120 at 6 Mbps | 360 | 623.3 | 1172.1 | 1320.2 | 120 | 420.6 | 673.5 | 0 | 92.7 | 512 | 12.3 |
| App limited to 1 CPU, 512 MB | 200 at 6 Mbps | 408 | 1302.5 | 1767 | 1832.4 | 206 | 1819 | 718 | 0 | 68.4 | 512 | 3.7 |
| 2 vCPU, 4 GB | 10 at 6 Mbps | 40 | 2.4 | 54.3 | 59.3 | 0 | 0 | 88.6 | 0 | 51.8 | 746 | 1.9 |
| 2 vCPU, 4 GB | 40 at 6 Mbps | 161 | 14.9 | 346.9 | 395.7 | 0 | 0 | 350.7 | 0 | 28.7 | 1061 | 7.8 |
| 2 vCPU, 4 GB | 120 at 6 Mbps | 480 | 215 | 411.6 | 498.7 | 0 | 0 | 965.6 | 0 | 54.7 | 1121 | 13.6 |
| 2 vCPU, 4 GB | 200 at 6 Mbps | 667 | 446.7 | 961.7 | 1012.9 | 249 | 200.5 | 1332.1 | 0 | 44.2 | 1198 | 10.5 |

### Restart during uploads

| Run | Load | Ready again s | Lost | Twice | Wrong checksums | Errors |
| --- | --- | --- | --- | --- | --- | --- |
| App limited to 1 CPU, 1 GB, restart | 100 accepted files, 8 saved before | 6 | 0 | 0 | 0 | 0 |
| App limited to 1 CPU, 512 MB, restart | 100 accepted files, 5 saved before | 6.5 | 0 | 0 | 0 | 0 |
| 2 vCPU, 4 GB, restart | 100 accepted files, 6 saved before | 5.9 | 0 | 0 | 0 | 0 |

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
| 1 | 97.0 | 145.5 | 81.6 | 49 |
| 2 | 143.5 | 261.6 | 64.7 | 31 |
| 10 | 183.0 | 686.1 | 73.2 | 0 |

**MongoDB on the same server or in another region.** Run `people,catalog,changes` twice.

| MongoDB | Listing p95 ms | Search p95 ms | Change p95 ms | 100 people p95 ms |
| --- | --- | --- | --- | --- |
| Same server | 2.5 | 1.6 | 12.4 | 7.3 |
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
