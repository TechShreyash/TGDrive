# Run TGDrive on your computer or a server

[Docs home](README.md) · [Install TGDrive](setup.md)

<a name="run-tgdrive-locally-or-on-a-server"></a>

## Local computer or server

| If you want to… | Choose |
| --- | --- |
| Try TGDrive on the computer you use now | [Local setup](setup.md#before-you-start). The default address is `http://127.0.0.1:8000`. |
| Reach your drive while your computer is off, or share files with other people | [Server setup](setup.md#hosting-beyond-your-machine) with a reachable HTTPS address. |

TGDrive needs to stay running with access to Telegram and MongoDB for transfers
and share links to work.

## What you prepare

The [setup guide](setup.md) walks through Docker Compose, a MongoDB database,
and a Telegram bot and private channel.

## Choose a server size

| Server | Works well | Slower or limited |
| --- | --- | --- |
| **Small**: 1 core, 1 GB, 20 GB SSD. 512 MB is enough for TGDrive alone, with [MongoDB Atlas](setup.md#mongodb-atlas). | Browsing, uploads and downloads, and one or two videos at a time | Previews, archives and torrents run one at a time and wait for free memory. PNG and HEIC pictures of about 48 megapixels keep their icon, and very large archives can fail with a message. |
| **Normal**: 2 cores, 4 GB, 40 GB SSD | Everything for one person or a family, with [MongoDB on the same server](setup.md#mongodb-on-the-same-server) | Dozens of new viewers at once, or many archives |
| **Large**: 8 or more cores, 16 GB or more, 200 GB SSD or more | Many viewers, long import queues, large torrents | Telegram's limits for each account. [Add storage bots](setup.md#additional-bots-and-premium-accounts). |

These are starting points, not promises: test your own work.

**You do not need to tune anything.** TGDrive measures the CPU cores and memory that it
may use, including container limits, and chooses its own sizes. The server log names them
at startup, and **Performance → Tuning** shows them with what holds work back now.
[Exact sizes](performance.md#sizes-for-your-server).

Recommended settings:

- **Small:** give the server [1 GB of swap space](setup.md#docker-compose-on-a-server) and
  use a [ready-made image](setup.md#use-a-ready-made-image) instead of building there.
  Leave **Concurrent transfers** on **Automatic**.
- **Normal:** none.
- **Large:** raise **Media disk cache** above 100 GiB if many people watch the same files.

By default, TGDrive leaves about a third of the memory to MongoDB and other programs. To
give it a fixed amount, set `TGDRIVE_MEMORY_LIMIT` in `.env`, for example `2g`, and repeat
your `up -d` command. TGDrive then uses up to 90% of that amount. `MONGODB_MEMORY_LIMIT`
does the same for the MongoDB container.

The disk holds uploads and imports until Telegram has them, plus the cache. Your files
themselves are in Telegram.

**Place MongoDB close to TGDrive.** This affects the speed of the app more than a faster
processor does. [Database distance](performance-tuning.md#database-distance).

## Capacity and practical limits

Size the server for the work it does. Uploads and imports need temporary disk
space, and streaming and downloads use the server's network connection.
[Choose capacity and diagnose slow transfers](performance-tuning.md) ·
[Check storage and upload limits](reference.md#file-capacity-staging-and-work-limits)

## Keep control of your drive

Keep the deployment configuration, your original encryption key, and a
confirmed backup somewhere you can reach if the server is lost. Run TGDrive on
a host you trust with access to your files.
[Save the recovery material](backup-recovery.md#save-off-host-recovery-material) ·
[Move to another host](operations.md#move-to-another-host)

## Help improve TGDrive

[Ask a question or share feedback](https://t.me/TechZBots_Support) ·
[Contribute to TGDrive](../CONTRIBUTING.md)
