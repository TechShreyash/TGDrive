# Run TGDrive on your computer or a server

[Docs home](README.md) · [Install TGDrive](setup.md)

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

| Use | CPU | Memory | Disk |
| --- | --- | --- | --- |
| TGDrive for one person | 1 core | 2 GB | 20 GB SSD |
| TGDrive and [MongoDB on the same server](setup.md#mongodb-on-the-same-server) | 2 cores | 4 GB | 40 GB SSD |
| Many viewers, archives or large torrents | 4 cores | 8 GB | 80 GB SSD or more |

These are starting points, not measured limits. The app uses about 450 MB of memory
when idle. Playback, archives and previews need more for a short time.

The Compose files stop TGDrive at 2 GB of memory, so that it cannot take the memory of
other programs. Set `TGDRIVE_MEMORY_LIMIT` in `.env` to change this, for example `1g` on
a small server or `4g` for large archives. A server without swap space should get some.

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
