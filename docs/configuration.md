# Change settings

[Docs home](README.md) · [Good to know](good-to-know.md#running-the-server) · [Setup](setup.md) · [All settings and limits](reference.md#configuration)

**You do not need to tune TGDrive.** It measures your server and chooses its own limits. Most
people change only the timezone and who may use the bot, in **Settings**. Passwords, the
database and the demo are set in `.env`.

**On this page:** [Settings in the app](#settings-in-the-app) ·
[Cache settings](#cache-settings) · [Transfer limits](#transfer-limits) ·
[Cap TGDrive with Docker limits](#cap-tgdrive-with-docker-limits) · [Timezone](#timezone) ·
[Settings in .env](#settings-in-env) · [Add your own Compose file](#add-your-own-compose-file) ·
[Telegram bot access](#telegram-bot-access) · [Public demo mode](#public-demo-mode)

| I want to… | Where |
| --- | --- |
| See what TGDrive chose and why | **Performance → Server → Limits TGDrive chose** |
| Leave more of the server to other programs | [Docker limits](#cap-tgdrive-with-docker-limits) · [Transfer limits](#transfer-limits) |
| Upload larger files | [**Temporary upload storage**](#transfer-limits) |
| Choose who can use the bot | [Telegram bot access](#telegram-bot-access) |
| Find out why a change in `.env` does nothing | [Settings in .env](#settings-in-env) |

<a name="change-discard-or-restore"></a>

## Settings in the app

**Save changes** and **Discard changes** appear at the bottom after your first change, with the
old and the new value. They work at once, without a restart. **Restore defaults** only fills in
the standard values: save to use them. **Bot imports** and **WebDAV** have no save button: each
change there works immediately.

## Cache settings

The cache keeps files that people opened, so that they open faster the next time. You can
clear it without losing anything.

| Setting | Default | Meaning |
| --- | --- | --- |
| Preload during playback | On | Loads the next part of a video or song in advance |
| Media memory cache | Automatic ([sizes](performance.md#sizes-for-your-server)) | Memory for files opened often. `0` turns it off |
| Media disk cache | Automatic: a tenth of the disk, 10–100 GiB | Disk space for files opened before. `0` turns it off |
| Disk cache retention | 24 hours | How long a file stays there after the last use. At least 1 minute |
| Stream working memory | Automatic | Memory for running downloads and playback. At least 2 MiB |
| Keep disk space free, under **Advanced storage protection** | Automatic: 1 GiB or 5 % of the disk, whichever is more | TGDrive never fills this space |

These are upper limits. TGDrive uses less when it needs less.

On the same page, **Regenerate** [makes missing thumbnails](thumbnails.md#rebuild-existing-thumbnails).

<a name="upload-size-and-available-disk-space"></a>
<a name="upload-splitting"></a>
<a name="url-downloads"></a>

## Transfer limits

| Setting | Default | Meaning |
| --- | --- | --- |
| Concurrent transfers | Automatic: one for each CPU core, 2–32 | How many uploads and imports the server receives at once. How many files it sends to Telegram at once depends on [the bots](speed.md#what-does-not-help). You can enter 1 to 64 |
| Temporary upload storage | Automatic: half of the disk, at least 16 GiB | Space for files that are not in Telegram yet. **No file can be larger than this** |
| File split size | 2000 MiB | The largest piece that TGDrive sends to Telegram. Leave it: only then up to four bots share [a large file](guides/upload.md#upload-a-large-file) |
| File transfer speeds | Unlimited | Limits **Upload from server** and **Download to server** in Mbps, for all files together. [Which value to choose](performance-tuning.md#leave-network-headroom) |

**Example.** The disk has 60 GB, so uploads may use 30 GB. For a file of 40 GB, set
**Temporary upload storage** to 45 GB, and check that about 50 GB are really free. If a transfer
waits for space, [find out why](performance-tuning.md#diagnose-an-upload-space-wait).

## Cap TGDrive with Docker limits

TGDrive leaves about a third of the memory to MongoDB and other programs. To limit TGDrive to
a fixed amount, set `TGDRIVE_MEMORY_LIMIT=2g` in `.env` and repeat your `up -d` command. It adapts to
that amount. Below `1g`, very large archives and pictures can fail. `MONGODB_MEMORY_LIMIT`
does the same for the MongoDB container.

To limit the processor too, [add your own Compose file](#add-your-own-compose-file).

**In a virtual machine or WSL**, TGDrive sees the virtual disk, which can show more free space
than the real one has. Watch the real disk, or
[let TGDrive check it](reference.md#deployment-variables-outside-application-settings).

## Timezone

The default is **India (Asia/Kolkata)**. Choose yours in **Settings → Timezone**, such as
`Europe/London` or `UTC`. It changes the dates that everybody sees and the time at which
links expire.

<a name="deployment-only-settings"></a>

## Settings in .env

`.env` holds what TGDrive needs before it can start: the database address, passwords, the
encryption key and the channel. [All names](reference.md#configuration)

**Your change does nothing?** There are two reasons:

1. **`docker compose restart` does not read `.env`.** Repeat the `up -d` command that you
   started TGDrive with. In Coolify, choose **Redeploy**.
2. **A value saved in the app wins.** This is so for the bots, the API ID and hash
   (**Connections**), the allowed users of the bot, the timezone, and the cache and transfer
   settings. Change these in the app. The passwords, `MONGODB_URI`, `STORAGE_CHANNEL` and the
   demo always come from `.env`.

Unknown names are ignored without a message, so check the spelling.

### Keep the MongoDB address in a file

For a Docker secret, use `MONGODB_URI_FILE`:

1. Leave the line `MONGODB_URI` in `.env`, but with any other text instead of the address. It must
   not be empty, and the extra file below replaces it.
2. Save the address in `mongodb_uri.txt` next to `compose.yaml`. TGDrive runs as the user 10001 and
   must be able to read it:

   ~~~bash
   sudo chown 10001 mongodb_uri.txt
   sudo chmod 400 mongodb_uri.txt
   ~~~

3. Create `compose.secret.yaml`:

   ~~~yaml
   services:
       app:
           environment:
               MONGODB_URI: ""
               MONGODB_URI_FILE: /run/secrets/mongodb_uri
           secrets:
               - mongodb_uri

   secrets:
       mongodb_uri:
           file: ./mongodb_uri.txt
   ~~~

4. Add `,compose.secret.yaml` to the end of the line `COMPOSE_FILE` in `.env`, as [for every Compose
   file of your own](#add-your-own-compose-file), and type `docker compose up -d`.

### Add your own Compose file

Some changes are not possible in `.env`, such as a processor limit or one more open port. Do not
edit the files of TGDrive for this, because an update replaces them. Make a small file of your own:

1. Create `compose.custom.yaml` next to `compose.yaml`. For example, for at most two processor cores:

   ~~~yaml
   services:
       app:
           cpus: 2
   ~~~

2. In `.env`, add it to the end of the line `COMPOSE_FILE`, with a comma. On a server:

   ~~~dotenv
   COMPOSE_FILE=compose.yaml,compose.server.yaml,compose.mongodb.yaml,compose.custom.yaml
   ~~~

3. Repeat your `up -d` command.

**Do not use `-f compose.custom.yaml` in a command.** Docker then ignores the line `COMPOSE_FILE` and
starts without all the other files, or not at all.

**At an update,** the [update commands](setup.md#apply-updates-to-an-existing-drive) copy only `.env`
into the new folder. They stop with `no such file or directory`. Copy your own files from the old folder
too (`sudo cp -p` for `mongodb_uri.txt`), and repeat your `up -d` command.

## Telegram bot access

The **Main Bot** is the bot that you chat with. It saves files only from people on your list,
and at first the list is empty. In **Settings → Bot imports**:

- **Add someone.** Ask them to send the bot a message. It answers with their Telegram user
  ID. Enter this number and choose **Add user**. It works from their next message.
- **Remove someone.** Their waiting imports stop. Imports that already run finish.

![The Bot imports page with two allowed users, the import folder and the encryption switches](assets/guides/bot-imports.jpg)

The same page sets the folder for new files, and **Encrypt bot imports**. With more than one
bot, TGDrive can put an unencrypted copy of a large file into your channel for a short time,
to load it faster. **Keep unencrypted copies out of the storage channel** prevents this.
[How this works](guides/import.md#pooled-bot-imports-and-temporary-copies)

**Connections → Main Bot** shows if the bot is connected, or the reason why not. **Change
token** switches to a new token or another bot.
[What happens to waiting imports](operations.md#switch-or-turn-off-the-main-bot). The Main Bot
needs [the same rights in the channel](setup.md#2-prepare-telegram) as every other bot. The
bot of your backup channel can't also be the Main Bot.

![The Main Bot in Connections with its status, the Change token button and the switch Receive files in Telegram](assets/guides/main-bot.jpg)

If the bot's messages have no **Open in TGDrive** button, set `PUBLIC_URL` in `.env` to the
address of your website.

## Public demo mode

> [!CAUTION]
> **Do not turn this on for your own drive.** Demo mode exists only to show TGDrive to the public, as on
> [tgdrive.nexgenbots.us](https://tgdrive.nexgenbots.us/). Everyone who opens the website is in, without a
> password, and can see, download, change and delete your files.
>
> Do you want to give somebody access? [Create a share link](guides/share.md).

You need this section only if you run a public showcase of TGDrive. Use a **separate** server or folder,
database, channel and bot for it, with sample files only. All visitors share the drive: each one can see,
change and delete what others uploaded, but not **Demo Files**. TGDrive never cleans up by itself.

> [!IMPORTANT]
> New in v2.3: anyone who opens the website is in, without a password. If your demo asked
> for one before, set `DEMO_OPEN=false` before you update to keep it. A drive without
> `DEMO_MODE=true` always asks for the password.

| Who | How they get in | What they can do |
| --- | --- | --- |
| Visitor | By opening the website. With `DEMO_OPEN=false`: with `ADMIN_PASSWORD`, which is not the owner's password in demo mode | Upload, change, copy (up to 1,000 items at once) and delete files, share them by link, and import URLs and torrents through your server. Run a [speed check](performance-tuning.md#speed-check-in-a-public-demo). Look at the settings, but change none. Tokens and the bot's user list stay hidden. No WebDAV, no backup download |
| Demo administrator | Chooses **Owner sign-in** in the sidebar, or opens `/?signin=1`, and enters `DEMO_ADMIN_PASSWORD` | Everything, like the owner of a normal drive |

1. Set up a new, empty drive only for the demo. Set a low **Temporary upload storage**, which limits the size of one
   file, and [a speed limit](#transfer-limits). There is no limit for the total, and you can't turn
   off imports. Torrents show your server's IP address to others.
2. Add this to `.env` and repeat your `up -d` command:

   ~~~dotenv
   DEMO_MODE=true
   # Only to ask visitors for ADMIN_PASSWORD:
   # DEMO_OPEN=false
   # At least 12 characters, and not the same as ADMIN_PASSWORD.
   DEMO_ADMIN_PASSWORD=<your-private-password>
   ~~~

3. Sign in as the demo administrator. TGDrive has made the folder **Demo Files** in **My Files**:
   put your samples there, and do not move or rename it.

Unless visitors sign in with it, choose a private `ADMIN_PASSWORD`: it is the owner password when you
turn demo mode off. A visit without a password lasts up to 6 hours, and longer while the page
is open. One network address can start 60 visits in five minutes.

If a file or folder named **Demo Files** exists already, turn demo mode off, rename it, and
turn demo mode on again. `DEMO_ADMIN_PASSWORD_HASH` can hold an Argon2id hash instead of the
password, and wins if both are set.

<a name="keep-sample-files-available"></a>

### Return to a private deployment

1. If visitors knew `ADMIN_PASSWORD`, set a new one.
2. Set `DEMO_MODE=false`, repeat your `up -d` command and sign in with `ADMIN_PASSWORD`. The
   demo administrator password no longer works.
