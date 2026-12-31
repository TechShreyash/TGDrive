# Your computer or a server?

[Docs home](README.md) · [Good to know](good-to-know.md) · [Install TGDrive](setup.md)

**We recommend a server with 2 cores and 4 GB of memory, [with Coolify](setup-coolify.md).** TGDrive alone needs
less: 1 core, 1 GB of memory and a 20 GB SSD are enough for one person, [without Coolify](setup-server.md). More
important than a fast processor is that [the database is close](performance-tuning.md#database-distance).

**On this page:** [Local computer or server](#local-computer-or-server) ·
[Choose a server size](#choose-a-server-size) ·
[Keep control of your drive](#keep-control-of-your-drive)

<a name="run-tgdrive-locally-or-on-a-server"></a>

## Local computer or server

- **To try TGDrive, or to use it only on this computer:** [install it on your computer](setup.md). It
  costs nothing and needs no domain name.
- **To open your drive from a phone or another place, or to share files:** [install it on a
  server with Coolify](setup-coolify.md), a computer that you rent and that runs all day. You also need a domain name
  such as `drive.example.com`.

You can begin on your computer and [move to a server](operations.md#move-to-another-host) later, without
uploading anything again.

The drive and all share links work only while TGDrive runs. When your computer sleeps, they
stop. Your files stay in Telegram.

<a name="what-you-prepare"></a>

## Choose a server size

- **Small: 1 core, 1 GB of memory, 20 GB SSD.** Too small for Coolify, so [install without
  it](setup-server.md). Good for browsing, uploads and downloads, and one or two
  videos at a time. Previews, archives and torrents run one at a time. Phone photos of 48 megapixels get
  a thumbnail, but [a few very large pictures](formats.md#very-large-pictures) do not. Very large archives
  can fail with a message. 512 MB is enough if the database runs
  [at MongoDB Atlas](setup-server.md#mongodb-atlas).
- **Normal: 2 cores, 4 GB, 40 GB SSD.** Good for everything that one person or a family does, with the
  database on the same server, and [Coolify](setup-coolify.md). Dozens of new viewers at
  once, or many archives, take longer.
- **Large: 8 or more cores, 16 GB or more, 200 GB SSD or more.** Good for many viewers, long import
  queues and large torrents. Then Telegram's limits for each account count.
  [Add bots](setup.md#additional-bots-and-premium-accounts)

<a name="capacity-and-practical-limits"></a>

**The disk** does not hold your files, but each upload waits there until Telegram has it.
[A 40 GB file needs a large disk](configuration.md#transfer-limits).

**How much faster is a larger server?** Less than you may expect: more bots and a close database help
more. [Measured for six sizes](speed.md#a-better-server)

**You do not need to tune anything.** TGDrive measures the processor and the memory and
chooses its own limits. On a small server, add
[1 GB of swap space](setup-server.md#2-prepare-the-server). On a large one, raise **Media disk cache**
above 100 GiB if many people watch the same files. To limit TGDrive, see
[Docker limits](configuration.md#cap-tgdrive-with-docker-limits).

## Keep control of your drive

The server can read your files and holds your encryption key, so use one that you trust.
Before anything happens to it, [save what you need](backup-recovery.md#what-to-save-outside-your-server).
You can then [move to another server](operations.md#move-to-another-host) without uploading
anything again.

<a name="help-improve-tgdrive"></a>
