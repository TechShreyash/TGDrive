# Self-host TGDrive on your computer or server

[Docs home](README.md) · [Setup](setup.md) · [Using TGDrive](usage.md)

**Every TGDrive feature is free and open source** under the [MIT License](../LICENSE).
Run it on your computer or a server you control. You maintain the installation
and choose any infrastructure providers you need.

Start with the [comparison](#local-computer-or-server), then follow [Setup](setup.md).
For self-hosting or setup questions, ask in the
[support group](https://t.me/TechZBots_Support). Keep credentials and private links
out of public messages.

## Local computer or server

The default local address, `127.0.0.1:8000`, works on the computer running
TGDrive. A public HTTPS server lets you use it while that computer is off.
Both need internet access to Telegram and MongoDB.

| Feature or workflow | Your computer, with default local access | Server with a public HTTPS address |
| --- | --- | --- |
| Access on the go | This computer by default; remote access needs extra setup | Phone, tablet or computer through an internet-connected browser |
| Multiple people using the same drive | Possible if they can reach your installation | Simultaneous access within server capacity |
| Public file and folder links | Other people need a reachable address; localhost links do not work on their devices | Recipients can use the public address while the server is available |
| Accepted uploads, URL imports, manual preloads, bot uploads and backups | Continue while your computer and TGDrive remain running | Continue while the server and TGDrive remain running |
| Work while your laptop is asleep or off | Stops when the computer hosting TGDrive stops | Continues independently of your laptop |
| Resources and maintenance | Your computer, connection and maintenance | Your chosen server, connection and maintenance |

For device uploads, keep the browser open until **You can close this tab** and
keep originals until **Completed**. Manual whole-file preloads can continue
without viewers; playback read-ahead follows active viewers.
[Transfer status meanings](usage.md#can-i-close-the-tab).

Multiple people can sign in with the same owner password. They share full access
to files and settings; TGDrive does not provide separate personal accounts or
per-person permissions. Use read-only share links for selected files or folders.
[Device access and sessions](usage.md#use-several-devices) · [Sharing](usage.md#share-and-revoke)

To make a computer-hosted installation reachable remotely, follow
[HTTPS deployment setup](setup.md#hosting-beyond-your-machine) and keep it awake.

## What you prepare

Use accounts you control. The setup guide shows how to prepare the [MongoDB
database](setup.md#1-prepare-mongodb), [Telegram bot and private
channel](setup.md#2-prepare-telegram), and [owner credentials and encryption
key](setup.md#3-configure-your-drive).

Extra storage bots, Premium, and a separate backup channel are optional.
[Manage storage accounts](setup.md#additional-bots-and-premium-accounts) ·
[Set up a backup channel](backup-recovery.md#add-a-backup-channel)

## Capacity and practical limits

Before choosing a larger server, use the
[load and capacity guide](performance-tuning.md) to match CPU, RAM, disk, network
or Telegram clients to the bottleneck shown by your workload.

| Resource | What it affects |
| --- | --- |
| CPU and RAM | How much preview, parsing and concurrent request work can fit; memory caching and background work share these resources |
| Server disk | Unfinished uploads, caches, application files and system overhead; it is not your total Telegram library size |
| Network and bandwidth allowance | Transfer throughput and the amount of traffic your connection can carry |
| Telegram and MongoDB access | Provider availability, account cooldowns, database capacity and connection health |
| Device and viewer connections | Your upload connection and each recipient's download connection remain part of the path |

Each upload is staged on disk before TGDrive splits it in Telegram. Admission
checks the file ceiling, other staging reservations and real free space after
the reserve. See
[transfer limits](configuration.md#transfer-limits)
and [exact file/catalog limits](reference.md#file-capacity-staging-and-work-limits).

Larger servers help when server resources are the bottleneck. They do not
guarantee a speed or active-user count. See [performance factors](performance.md#follow-the-data-path).

## Keep control of your drive

Keep Telegram access, MongoDB, private configuration and the backup/`ENCRYPTION_KEY`
under your control. [Where data is saved](operations.md#what-is-saved-where).

The server operator is trusted: the process holds `ENCRYPTION_KEY` and can read
decrypted files and plaintext staging. Telegram payload encryption does not
protect files from the host operator. See [encryption coverage and limits](reference.md#stored-file-encryption)
and [recovery limits](backup-recovery.md).

Before moving or shutting down a host, preserve your database and configuration.
Completed Telegram files can reopen on another host with the matching catalog and channel access.
Check Transfers and My Files after restarting.
[Recover interrupted work](operations.md#after-a-shutdown-crash-or-network-loss).
[Move or reopen your drive](operations.md#move-to-another-host).

## Help improve TGDrive

Contributions, feedback, bug reports and feature requests are welcome from
everyone.
[Open a GitHub issue](https://github.com/TechShreyash/TGDrive/issues) or follow the
[development guide](development.md) and [contributing guide](../CONTRIBUTING.md).
Keep credentials and private links out of public reports.
