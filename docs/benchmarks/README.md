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

**No official run is published yet.**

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
- **Cold and warm:** a cold read comes from Telegram. A warm read comes from the cache of
  the server.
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
