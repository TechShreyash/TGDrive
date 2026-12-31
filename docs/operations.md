# Run, update and repair TGDrive

[Docs home](README.md) · [Good to know](good-to-know.md) · [Backup & recovery](backup-recovery.md) · [Change settings](configuration.md)

Something does not work? Go to [Troubleshooting](#troubleshooting). Here you also find how to
update TGDrive, set a new password, and move your drive to another computer or server.
Lost your database or your channel? [Get your files back](backup-recovery.md#what-you-need-after-a-loss).

**On this page**

- [Run and monitor](#run-and-monitor)
- [Troubleshooting](#troubleshooting)
- [After a shutdown, crash or network loss](#after-a-shutdown-crash-or-network-loss)
- [Forgotten login password](#forgotten-login-password)
- [Upgrade and rollback](#upgrade-and-rollback)
  - [Upgrade from 2.2 or earlier](#upgrade-from-22-or-earlier)
- [Move to another host](#move-to-another-host)
- [If somebody saw your encryption key](#if-somebody-saw-your-encryption-key)
- [If someone changed the Telegram channel](#if-someone-changed-the-telegram-channel)
- [Two servers on one database](#two-servers-on-one-database)
- [What is saved where](#what-is-saved-where)
- [Connection changes](#connection-changes)
- [HTTPS and private configuration](#https-and-private-configuration)
- [HTTP delivery and proxy configuration](#http-delivery-and-proxy-configuration)

This page is for v2.3. For v2.2.0, use
[its own page](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/operations.md).

## Run and monitor

Type these commands in the folder with `compose.yaml`. In Coolify, use the buttons **Stop**,
**Restart**, **Logs** and **Redeploy**.

- **Restart:** `docker compose restart app`
- **Stop:** `docker compose stop`
- **Start again:** `docker compose start`
- **Use a changed `.env`:** `docker compose up -d`, and with `--build` at the end if you build
  TGDrive yourself. In these guides, this is **your start command**.
- **Read the server log:** `docker compose logs --tail=100 app`

**Does your `.env` have no line `COMPOSE_FILE`?** Then your start command also needs the `-f` files
of your installation, every time. `docker compose ls` shows them. You can
[write them into `.env`](setup-server.md#only-if-something-is-different) once instead.

TGDrive on your own computer stays off after a reboot, and on a server it starts again by
itself. Change this with `TGDRIVE_RESTART_POLICY` in `.env`: `no` or `unless-stopped`.

For a service that watches if your website is up, use `https://<your address>/health/ready`. It
fails when MongoDB or Telegram can't be reached. Docker's **healthy** only means that the website
answers, so you can still open the app and repair a connection.

### Read useful logs

Start with [**Logs** in the app](guides/transfers.md#read-logs). It explains each problem.
The server log has more detail: search it for the job ID that **Details** shows there.

For one failure, set `LOG_LEVEL=DEBUG` in `.env`, repeat your start command, and set it
back to `INFO` afterwards. Read a log before you share it. TGDrive removes passwords and
links, but check for private details.

## Troubleshooting

**The drive itself**

- **The website does not open.** Read the server log. Usually TGDrive can't reach MongoDB: check
  the address, the password, and **Network Access** in Atlas.
- **My drive is empty.** Do not upload anything. Check `MONGODB_URI` and `MONGODB_DATABASE`, then
  [restore it](backup-recovery.md#restore-after-losing-mongodb).
- **TGDrive is slow.** Run a [speed check](performance-tuning.md#run-a-speed-check). It names the
  slowest part.
- **Another installation owns the database.** [Find and stop the other
  copy](#two-servers-on-one-database).
- **Sign-in fails, or you are signed out after a reload.** [Check HTTPS and the
  proxy](setup-server.md#if-you-cannot-sign-in).
- **The image cannot be pulled, or the build is `Killed`.** [Use a ready-made
  image](setup-server.md#use-a-ready-made-image).
- **An account in Connections shows an error.** [Find its
  message](#revoked-tokens-removed-sessions-and-lost-channel-access).

**Files**

- **An upload can't continue.** [Recover it](guides/upload.md#recover-an-interrupted-upload).
- **An upload waits for server space.** [Make
  room](performance-tuning.md#diagnose-an-upload-space-wait).
- **An old transfer stays in the list after a reinstall.** It is saved in this browser only. Choose
  **Cancel**.
- **A video does not play or stops.** [Try these
  steps](guides/files.md#video-wont-start-or-keeps-buffering).
- **An archive can't be extracted.** [Reasons and
  limits](guides/files.md#create-zips-and-extract-archives).
- **A backup fails or can't be opened.** [Check the backup](backup-recovery.md#how-backups-work), or
  look up the [error code](backup-recovery.md#use-a-downloaded-backup).

**Links**

- **A link that I copied from the address bar does not work for others.** It needs your sign-in.
  [Create a share link](guides/share.md#share-and-revoke).
- **A revoked share still plays.** The part that already arrived can't be taken back.

<a name="disposable-media-cache-and-preloads"></a>
<a name="tune-a-busy-installation"></a>
<a name="media-cache-and-slow-installations"></a>

**The disk is full.** Remove files in **Preloads** or lower
[**Media disk cache**](configuration.md#cache-settings). TGDrive gets what it needs from
Telegram again. Never delete files in TGDrive's volumes by hand: they include unfinished uploads.

## After a shutdown, crash or network loss

Start TGDrive again and open **Transfers**. Files in **My Files** are not affected.

**These go on by themselves:** uploads that the server had received completely, permanent deletions,
copies of large folders, and backups.

**These need you:**

- **An upload that was still arriving.** Leave the tab open, or choose the same file again within 24
  hours. A crash costs about 10 seconds of sending, and a file up to 32 MiB starts again.
  [All cases](guides/upload.md#recover-an-interrupted-upload)
- **An import from a link or a torrent.** It shows **Failed**. Check **My Files**, then import again
  what is missing.
- **Extracting an archive.** [Check what was saved, then extract
  again](guides/files.md#create-zips-and-extract-archives).
- **A PDF password, or a file sent to the bot.** Start it again, or send the file again.

**Telegram asks to wait?** **Transfers** shows until when. A restart does not make it shorter.
**MongoDB was away?** Changes pause and go on when it answers again. After a forced stop, the next
start can wait up to a minute for the old one to end.

## Forgotten login password

You set the password in `.env`, so you need access to the computer or server. The same steps change
a password that you know.

1. In `.env`, set a new `ADMIN_PASSWORD` with at least 12 characters. Delete the line
   `ADMIN_PASSWORD_HASH` if there is one, because it wins over the password. Keep the new
   password there.
2. Repeat [your start command](#run-and-monitor). In Coolify, change the variable and choose
   **Redeploy**. A restart alone does not read `.env`.
3. Sign in with the new password.

All browsers are signed out. **Share links and [WebDAV](guides/webdav.md) app passwords, which
programs on your computers use, keep working.** If somebody got into your drive, also revoke them in
**Shared Links** and **Settings → WebDAV**, and replace the bot tokens if they could be read.

Files and backups are not affected: `ENCRYPTION_KEY` is something else, and it can't be
changed. The demo administrator has [an own password](configuration.md#public-demo-mode).

<details>
<summary>If you later use an old password again</summary>

Browsers that were signed in with it can get in again, until their sign-in ends (24 hours by
default). To prevent this, wait a day, or set a new `SESSION_SECRET` in `.env`
(`openssl rand -hex 32`).

</details>

## Upgrade and rollback

**To update,** follow the [update steps](setup.md#apply-updates-to-an-existing-drive). First
[make a backup](backup-recovery.md#make-a-backup-now), and have your `ENCRYPTION_KEY` at hand.
Afterwards, look at **Connections** and download a file as a test. From v2.2 or older, the
[steps are different](#upgrade-from-22-or-earlier).

**To go back to an earlier 2.3 version**, first wait until **Transfers** shows no unfinished
upload: the older version deletes what the server received. Also
[revoke renamed Download Links](backup-recovery.md#go-back-to-an-earlier-23-version). Then:

- **You downloaded TGDrive.** The update kept the old version in a folder with the date in its name.
  Go into that folder and repeat your start command.
- **You use a ready-made image.** Before you update, write down which one runs:

  ~~~bash
  docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' \
    "$(docker compose ps -q app)"
  ~~~

  To go back, put this long number into the line `TGDRIVE_IMAGE`, in place of `dev` after the colon,
  and repeat your start command.
- **You use Git.** Before you update, write down what `git rev-parse HEAD` shows. To go back, run the
  commands below and repeat your start command. Later, `git switch dev` brings you back to the
  newest version.

  ~~~bash
  git fetch --depth 1 origin <version>
  git checkout <version>
  ~~~

[What changes in an earlier build](release.md#upgrading-from-v23)

**To go back to v2.2**, stop v2.3 and restore the backup that you made with v2.2 into an empty
database. It needs the recovery key of v2.2, which is not your `ENCRYPTION_KEY`. The steps are in the
[v2.2 guide](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/backup-recovery.md).
v2.2 can't open the updated database or a backup from v2.3, so your later changes are not
there. Keep the updated database until you are sure. **You have no backup from v2.2?** Then there is
no way back. Stay on v2.3 and [tell us what is wrong](https://t.me/TechZBots_Support).

### Upgrade from 2.2 or earlier

This works for v2.0, v2.1 and v2.2. Your files, folders, Trash, stars, share links,
connections and settings stay.

1. In v2.2, save a confirmed
   [backup and its recovery key](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/backup-recovery.md#save-your-recovery-file-and-key)
   outside the server. The recovery key is a separate key of v2.2. Without both you can't go back.
   Then stop v2.2.
2. [Download v2.3](setup.md#1-install-docker-and-get-tgdrive) into a new folder and copy your old
   `.env` into it. Do not use the old Compose files. In Coolify, keep your application and change
   [its branch](setup-coolify.md#5-add-tgdrive-to-coolify) to **dev**, its Compose file to `/compose.yaml` and its
   [variables](setup-coolify.md#6-fill-in-the-settings) instead of steps 2, 4 and 5. Keep `MONGODB_URI`.
3. Create the new `ENCRYPTION_KEY` with the [commands of the installation](setup.md#3-fill-in-your-settings),
   point 5. They add it to your `.env`. Save it [outside the server](setup.md#save-your-encryption-key). The two
   MongoDB passwords do no harm.
4. Add these lines to `.env` too. **Do not add `compose.mongodb.yaml`:** it starts a new, empty
   database, and your drive is in the old one.

   On your own computer:

   ~~~dotenv
   COMPOSE_PATH_SEPARATOR=,
   COMPOSE_FILE=compose.yaml,compose.override.yaml,compose.source.yaml
   ~~~

   On a server:

   ~~~dotenv
   COMPOSE_PATH_SEPARATOR=,
   COMPOSE_FILE=compose.yaml,compose.server.yaml
   TGDRIVE_IMAGE=ghcr.io/techshreyash/tgdrive-deployment:dev
   ~~~

5. Start v2.3 with `docker compose up -d`. It must use the same MongoDB, channel and project name as
   before: if your old commands contained `-p` and a name, use them again. The log shows
   `TGDrive 2.2 catalog upgrade finished`.
6. Open some folders, download a file, and look at **Connections**.
7. Do you send files to your bot? Check **Connections → Main Bot**. The bot now needs
   [rights in the channel](setup.md#2-prepare-telegram), and stays off without them.
8. If you had a backup channel, [set it up again](backup-recovery.md#add-a-backup-channel).
9. [Make a new backup](backup-recovery.md#make-a-backup-now). Keep the v2.2 backup and its key.

Files uploaded by v2.2 stay unencrypted in Telegram. New uploads are encrypted.
[More about the update](release.md#upgrading-to-v23)

<details>
<summary>If the update stops halfway</summary>

Start v2.3 again. The update continues, and it does nothing on an updated drive.

Before it changes anything, TGDrive saves the old database in
`DATA_DIR/upgrade-2.2-<time>-<random>.json.gz`. The file is not encrypted, so keep it
private. If the log says that this copy is missing or unsafe, somebody moved or changed the file.
Stop, keep the database and the volumes, and put the same file back at the path in the log. Its
rights must be `600`. Do not replace it with a newer copy of the database.

The messages in your old backup channel stay. Its two old progress files get names that end in
`2.2-unused`. To open a v2.2 backup file instead of an old database, see
[older backups](backup-recovery.md#upgrade-or-restore-an-older-drive).

</details>

<a name="reopen-after-losing-the-local-installation"></a>

## Move to another host

A host is the computer or server that runs TGDrive. You do not upload anything again. The new one
opens the same drive, if it uses **the same `ENCRYPTION_KEY`** and the same channel. How you move
depends on where the database is.

**The database is on the old computer or server** (`compose.mongodb.yaml` or `compose.coolify.yaml`). It does not come along,
so you move it with a backup:

1. Wait until **Transfers** shows no unfinished work. Unfinished uploads do not move.
2. Choose **Backups → Back Up Now**. Wait for the new date under **Last Confirmed Telegram
   Backup**, then choose **Download backup** and keep the file.
3. Stop the old TGDrive for good: `docker compose stop`, or **Stop** in Coolify.
4. On the new host, follow the installation [on a server](setup-coolify.md) or [on a
   computer](setup.md). You already have a bot, a channel and settings, so in `.env` write **the
   values of your old `.env`**, above all the same `ENCRYPTION_KEY`, instead of new ones. The first
   lines, up to `MONGODB_URI`, come from the guide. In Coolify, write them into **Environment Variables**.
5. Sign in. TGDrive finds the backup in your channel: choose **Restore drive**.
   [Details](backup-recovery.md#restore-after-losing-mongodb)

**The database is in Atlas, or on another server that stays:**

1. Wait until **Transfers** shows no unfinished work, then stop the old TGDrive for good:
   `docker compose stop`.
2. In Atlas, allow the new host's IP address under **Network Access**.
3. Do step 4 from above. Here, `MONGODB_URI` keeps its old value too, and so does
   `MONGODB_DATABASE` if you have it. Point your domain at the new host. In Coolify, take
   [`/compose.yaml`](setup-coolify.md#the-database-is-in-atlas-or-somewhere-else): the other file starts an empty database.
4. Sign in and download one file as a test. You need no backup file for this.

### If the old server and `.env` are gone

Create a new `.env` with the old `ENCRYPTION_KEY` and `STORAGE_CHANNEL`. You find the other values again:
`API_ID` and `API_HASH` on [Telegram's API page](https://my.telegram.org/apps), `MAIN_BOT_TOKEN` in
BotFather with `/mybots`, and the channel ID [in the link of a message](setup.md#2-prepare-telegram). Add the old `MONGODB_URI` and `MONGODB_DATABASE` if that database still
exists. The passwords can be new: `ADMIN_PASSWORD`, and `MONGODB_PASSWORD` and
`MONGODB_ROOT_PASSWORD` for a new database. Do not forget the line `TGDRIVE_IMAGE` on a server:
without it, an older TGDrive starts. Bots that you added in **Connections** come back from the
database. If Atlas paused your cluster,
[resume it](https://www.mongodb.com/docs/atlas/pause-terminate-cluster/).

**Never start with an empty database and a new key to "try whether it works".**
[What you need after a loss](backup-recovery.md#what-you-need-after-a-loss)

<a name="emergency-database-restore"></a>
<a name="encrypted-telegram-backups"></a>
<a name="backups-and-database-restore"></a>

## If somebody saw your encryption key

You can't change the key, but it alone opens nothing. That person also needs to get into your
channel.

1. Remove people you do not trust from the channel, and turn on two-step verification for your
   Telegram account.
2. Did somebody see all of `.env`, or a backup file too? Get a new token for each bot from
   BotFather and save it in **Connections**. For `.env`, also change
   [`ADMIN_PASSWORD`](#forgotten-login-password) and the password of your Atlas user.
3. To be sure, start again with a new key: download all files that you want to keep, then
   [start a new drive](backup-recovery.md#start-a-new-drive) and upload them there.
   [rclone](guides/webdav.md), a free copy program, can download the whole drive.

## If someone changed the Telegram channel

- **A bot lost its rights.** Give them back in Telegram, then choose **Connections →
  Refresh**. Meanwhile, uploads go through your other bots.
- **The channel became public, or auto-delete is on.** Uploads stop until you change it back.
- **Messages were deleted.** The files in them no longer open, and a database backup can't bring
  them back. **Backups** lists these files by name after the weekly check. Upload the originals
  again. If you have no originals but a backup channel, you can
  [rebuild the whole drive from it](backup-recovery.md#main-channel-lost) in a new main channel. It
  then looks as in the last backup. There is no way to bring back only a few files.

## Two servers on one database

Only one TGDrive can use a drive. A second one with the same `MONGODB_URI` waits about a
minute, then stops with **Another TGDrive installation owns this MongoDB database**, and
its restart policy tries again. When the first one is off, the second takes over. It works
on your real files, and uploads that were unfinished on the first server show **Failed**.

If a server keeps restarting with this message, find the other copy and stop it: an old
server, a laptop, or a second Coolify application. For a test drive, use a separate database, channel
and bot, and [separate data on the same computer](development.md#run-your-own-build).

## What is saved where

- **Telegram channel:** your files and the encrypted backups.
- **MongoDB:** names, folders, share links, settings and the list of transfers.
- **Volumes `tgdrive-data` and `tgdrive-cache`:** unfinished uploads, Telegram sessions, generated
  secrets, and the cache. A volume is a place where Docker keeps data.
- **`.env`:** your settings, passwords and the encryption key.

> [!WARNING]
> **`docker compose down -v` deletes the volumes**, with unfinished uploads and, if MongoDB
> runs [on the same computer or server](setup-server.md#mongodb-on-the-same-server), your database.
> Use `docker compose stop`.

Docker finds the volumes by the project name `tgdrive`. Deleting the TGDrive folder does not
delete them.

<a name="save-these-somewhere-separate"></a>

[What to save outside the server](backup-recovery.md#what-to-save-outside-your-server)

## Connection changes

Change bots and accounts in **Connections**. It works without a restart. Finish or cancel
all transfers before you remove, disable or replace an account.
[Add more bots](setup.md#additional-bots-and-premium-accounts)

**A new channel ID does not move your files.** To store files in another channel, start
[a new drive](backup-recovery.md#start-a-new-drive) with its own database.

### Switch or turn off the Main Bot

The Main Bot receives the files that you send in Telegram. If you switch to another bot, or
turn off **Receive files in Telegram**, TGDrive cancels the imports that are not finished.
It first shows how many. Files already saved stay. Send the others again.

TGDrive checks a new bot before it changes anything. A new token for the *same* bot cancels
nothing.

If **Transfers** then shows **Review temporary copy**, TGDrive could not delete an
[unencrypted temporary copy](guides/import.md#pooled-bot-imports-and-temporary-copies) from
your channel. Delete that message yourself.

### Revoked tokens, removed sessions and lost channel access

**Connections** shows the problem of each account. After a network problem or a wait that
Telegram asks for, TGDrive connects again by itself.

- **`TELEGRAM_CREDENTIALS_REVOKED` for a bot:** its token ended. Save a new token for the same bot.
- **`TELEGRAM_CREDENTIALS_REVOKED` for a Premium account:** sign in again with the same account.
- **Rights are missing in the channel:** [give them back](setup.md#2-prepare-telegram), then choose
  **Refresh**.
- **`TELEGRAM_RECONNECTING`:** wait. If it lasts, check the network of the server.
- **`TELEGRAM_CONNECTION_UNAVAILABLE`:** choose **Refresh**, or save the account again.

Then choose **Retry** for failed transfers. An upload that had started must finish through
the account that started it, so repair that account instead of removing it.

## HTTPS and private configuration

A public drive needs an HTTPS address. Coolify [gets one by
itself](setup-coolify.md#7-add-your-address-and-deploy). Without Coolify, [set it
up](setup-server.md#6-give-your-drive-an-https-address).

### Can TGDrive run over HTTP?

Only on the computer that runs it, at `http://127.0.0.1:8000`. **From any other device, also
at home, use HTTPS.** Over plain HTTP, browsers block parts of uploading and playing, and
others in the network can read your password. `COOKIE_SECURE=false` does not change that.

You need a domain name for this, also at home. The address that Coolify makes for you, ending in
`sslip.io`, has no HTTPS. TGDrive on your own computer does not answer other devices at all.

### Protect a public deployment

- Use a password of 15 characters or more that you use nowhere else. TGDrive has no second
  factor.
- Open your address in a private window. You should see the sign-in page. From outside,
  port 8000 of the server must not answer: `http://<IP address of the server>:8000` should not open.
  With Coolify, this port shows the page of Coolify until you [close
  it](setup-coolify.md#8-open-and-protect-your-drive).
- If your proxy can do it, limit the number of sign-in requests there too. Caddy needs an extension for
  this. TGDrive itself blocks an address after five wrong passwords in five minutes.
- Do not let a proxy or a CDN (a service such as Cloudflare in front of your website) store private
  pages or share links.
- Leave `ALLOW_PRIVATE_REMOTE_URLS=false`, so that URL imports can't reach your own network.

[All security details](reference.md#security-and-privacy)

## HTTP delivery and proxy configuration

If a download is fast on the server but slow in your browser, look at the proxy or CDN in
between:

- Turn off caching and compression for TGDrive's address. The proxy must also pass on the headers
  `Range` and `Content-Length`.
- It must allow large and long requests. A browser sends pieces of 8 MiB, and
  [WebDAV sends whole files](guides/webdav.md#limits).
- Cloudflare's free plan allows 100 MB per request. If uploads fail, look for the blocked
  request under **Security Events**, and make an exception only for that address.
- Compare HTTP/2 with HTTP/3. TGDrive asks browsers not to use HTTP/3 (`Alt-Svc: clear`),
  because one 17.8 MB video took 94 seconds with it and 1 second with HTTP/2. A CDN can turn
  it on again: [Cloudflare's switch](https://developers.cloudflare.com/speed/optimization/protocol/http3/).

With Coolify, `compose.yaml` sets the `Alt-Svc` header at the proxy for you. Remove old
rules of your own.
