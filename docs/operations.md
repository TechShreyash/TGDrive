# Run, update and repair TGDrive

[Docs home](README.md) · [Good to know](good-to-know.md) · [Backup & recovery](backup-recovery.md) · [Configuration](configuration.md) · [v2.2 guide](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/operations.md)

| I want to… | Command or section |
| --- | --- |
| Restart | `docker compose restart app` |
| Stop | `docker compose stop app` |
| Read the server log | `docker compose logs --tail=100 app` |
| Update | [Upgrade and rollback](#upgrade-and-rollback) |
| Repair something | [Troubleshooting](#troubleshooting) |
| Know what happened to my uploads after a restart | [After a shutdown](#after-a-shutdown-crash-or-network-loss) |
| Move to a new server, or reinstall | [Move to another host](#move-to-another-host) |
| Set a new password | [Forgotten login password](#forgotten-login-password) |
| Change a bot or a token | [Connection changes](#connection-changes) |
| Get back a lost database or channel | [What you need after a loss](backup-recovery.md#what-you-need-after-a-loss) |

**On this page**

- [Run and monitor](#run-and-monitor)
- [After a shutdown, crash or network loss](#after-a-shutdown-crash-or-network-loss)
- [Two servers on one database](#two-servers-on-one-database)
- [If someone changed the Telegram channel](#if-someone-changed-the-telegram-channel)
- [What is saved where](#what-is-saved-where)
- [Move to another host](#move-to-another-host)
- [Connection changes](#connection-changes)
- [HTTPS and private configuration](#https-and-private-configuration)
- [Forgotten login password](#forgotten-login-password)
- [Upgrade and rollback](#upgrade-and-rollback)
  - [Upgrade from 2.2 or earlier](#upgrade-from-22-or-earlier)
- [Troubleshooting](#troubleshooting)
- [HTTP delivery and proxy configuration](#http-delivery-and-proxy-configuration)

## Run and monitor

Run the commands in the folder with `compose.yaml`. For `app`, the commands `stop`, `start`,
`restart` and `logs` need no `-f` files. For `up`, always use the same files as for
your installation. Forgot which? `docker compose ls` shows them. In Coolify, use **Stop**, **Restart**, **Logs** and
**Redeploy**.

TGDrive on your own computer stays off after a reboot, and on a server it starts again by
itself. Change this with `TGDRIVE_RESTART_POLICY` in `.env`: `no` or `unless-stopped`.

For an uptime monitor, use `https://<your address>/health/ready`. It fails when MongoDB or
Telegram can't be reached. Docker's **healthy** only means that the website answers, so you
can still open the app and repair a connection.

### Read useful logs

Start with [**Logs** in the app](guides/transfers.md#read-logs). It explains each problem.
The container log has more detail: search it for the job ID that **Details** shows there.

For one failure, set `LOG_LEVEL=DEBUG` in `.env`, repeat your `up -d` command, and set it
back to `INFO` afterwards. Read a log before you share it. TGDrive removes passwords and
links, but check for private details.

## After a shutdown, crash or network loss

Start TGDrive again and open **Transfers**. Files in **My Files** are not affected.

| What was running | What to do |
| --- | --- |
| Upload that the server had received completely | Nothing. It goes on by itself |
| Upload that was still arriving | Leave the tab open, or choose the same file again within 24 hours. A crash costs about 10 seconds of sending, and a file up to 32 MiB starts again. [All cases](guides/upload.md#recover-an-interrupted-upload) |
| URL import or torrent | It shows **Failed**. Check **My Files**, then import again what is missing |
| Extracting an archive | [Check what was saved, then extract again](guides/files.md#create-zips-and-extract-archives) |
| PDF password, or a file sent to the bot | Start it again, or send the file again |
| Permanent deletion, copying a large folder | Nothing. It goes on by itself |
| Backup | Nothing. It is made again |

- **Telegram asks to wait.** **Transfers** shows until when. A restart does not make it shorter.
- **MongoDB was away.** Changes pause and go on when it answers again.
- **The disk is full.** Free space, but never delete files in TGDrive's volumes by hand: they
  include unfinished uploads.

After a forced stop, the next start can wait up to a minute for the old one to end.

## Two servers on one database

Only one TGDrive can use a drive. A second one with the same `MONGODB_URI` waits about a
minute, then stops with **Another TGDrive installation owns this MongoDB database**, and
its restart policy tries again. When the first one is off, the second takes over. It works
on your real files, and uploads that were unfinished on the first server show **Failed**.

If a server keeps restarting with this message, find the other copy and stop it: an old
server, a laptop, or a second Coolify application. For a test drive, use a separate database, channel
and bot, and [separate data on the same computer](setup.md#build-from-the-repository-dev-or-local-edits).

## If someone changed the Telegram channel

- **A bot lost its rights.** Give them back in Telegram, then choose **Connections →
  Refresh**. Meanwhile, uploads go through your other bots.
- **The channel became public, or auto-delete is on.** Uploads stop until you change it back.
- **Messages were deleted.** The files in them no longer open, and a database backup can't bring
  them back. **Backups** lists these files by name after the weekly check. Upload the originals
  again. If you have no originals but a backup channel, you can
  [rebuild the whole drive from it](backup-recovery.md#main-channel-lost) in a new main channel. It
  then looks as in the last backup. There is no way to bring back only a few files.

## What is saved where

| Place | What is there |
| --- | --- |
| Telegram channel | Your files and the encrypted backups |
| MongoDB | Names, folders, share links, settings and the list of transfers |
| Volumes `tgdrive-data` and `tgdrive-cache` | Unfinished uploads, Telegram sessions, generated secrets, and the cache |
| `.env` | Your settings, passwords and the encryption key |

> [!WARNING]
> **`docker compose down -v` deletes the volumes**, with unfinished uploads and, if MongoDB
> runs [on the same server](setup.md#mongodb-on-the-same-server), your database. Use
> `docker compose stop`.

Docker finds the volumes by the project name `tgdrive`. Deleting the TGDrive folder does not
delete them.

<a name="save-these-somewhere-separate"></a>

[What to save outside the server](backup-recovery.md#what-to-save-outside-your-server)

<a name="reopen-after-losing-the-local-installation"></a>

## Move to another host

You do not upload anything again. The new server opens the same drive, if it uses **the same
`ENCRYPTION_KEY`** and the same channel. Where is your database?

**In Atlas, or on another server that stays:**

1. Wait until **Transfers** shows no unfinished work. Unfinished uploads do not move.
2. Stop the old TGDrive for good: `docker compose stop`.
3. On the new server, [get the Compose files](setup.md#get-the-compose-files) and copy your
   `.env` into the folder. In Atlas, allow the new server's IP address.
4. Start TGDrive [on the server](setup.md#hosting-beyond-your-machine) or
   [on your computer](setup.md#4-start-locally), and point your domain at it.
5. Sign in and download one file as a test. You need no backup file for this.

**On the old server:** the database does not come along, so move it with a backup.

1. When **Transfers** is empty, choose **Backups → Back Up Now**. Wait for the new date
   under **Last Confirmed Telegram Backup**, then choose **Download backup**.
2. Stop the old TGDrive and do steps 3 and 4 from above. The new database is empty.
3. Sign in. TGDrive finds the backup in your channel: choose **Restore drive**.
   [Details](backup-recovery.md#restore-after-losing-mongodb)

**The old server is gone, and `.env` too?** Create a new `.env` with the old
`ENCRYPTION_KEY`, `STORAGE_CHANNEL`, `API_ID`, `API_HASH` and `MAIN_BOT_TOKEN`, and the old
`MONGODB_URI` and `MONGODB_DATABASE` if that database still exists. The rest can be new:
`ADMIN_PASSWORD`, and `MONGODB_PASSWORD` and `MONGODB_ROOT_PASSWORD` if the new server gets its
own MongoDB. With a [ready-made image](setup.md#use-a-ready-made-image), do not forget
`TGDRIVE_IMAGE`: without it, an older TGDrive starts. Bots that you added in **Connections** come back from the database. If Atlas
paused your cluster, [resume it](https://www.mongodb.com/docs/atlas/pause-terminate-cluster/).

Never start with an empty database and a new key to "try whether it works".
[What you need after a loss](backup-recovery.md#what-you-need-after-a-loss)

<a name="emergency-database-restore"></a>
<a name="encrypted-telegram-backups"></a>
<a name="backups-and-database-restore"></a>

## Connection changes

Change bots and accounts in **Connections**. It works without a restart. Finish or cancel
all transfers before you remove, disable or replace an account.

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

| Problem | What to do |
| --- | --- |
| Token revoked (`TELEGRAM_CREDENTIALS_REVOKED`) | Save a new token for the same bot |
| Premium session ended (`TELEGRAM_CREDENTIALS_REVOKED`) | Sign in again with the same account |
| Rights are missing in the channel | [Give them back](setup.md#2-prepare-telegram), then choose **Refresh** |
| `TELEGRAM_RECONNECTING` | Wait. If it lasts, check the network of the server |
| `TELEGRAM_CONNECTION_UNAVAILABLE` | Choose **Refresh**, or save the account again |

Then choose **Retry** for failed transfers. An upload that had started must finish through
the account that started it, so repair that account instead of removing it.

## HTTPS and private configuration

A public drive needs an HTTPS address. [Set it up](setup.md#https-in-front-of-tgdrive)

### Can TGDrive run over HTTP?

Only on the computer that runs it, at `http://127.0.0.1:8000`. **From any other device, also
at home, use HTTPS.** Over plain HTTP, browsers block parts of uploading and playing, and
others in the network can read your password. `COOKIE_SECURE=false` does not change that.

You need a domain name for this, also at home. The address that Coolify makes for you, ending in
`sslip.io`, has no HTTPS. TGDrive on your own computer does not answer other devices at all.

### Protect a public deployment

- Use a password of 15 characters or more that you use nowhere else. TGDrive has no second
  factor.
- Limit the number of sign-in requests in your proxy too.
- Do not let a proxy or a CDN store private pages or share links.
- Leave `ALLOW_PRIVATE_REMOTE_URLS=false`, so that URL imports can't reach your own network.
- Open your address in a private window. You should see the sign-in page. From outside,
  port 8000 of the server must not answer.

[All security details](reference.md#security-and-privacy)

## Forgotten login password

You set the password in `.env`, so you need access to the server. The same steps change a
password that you know.

1. In `.env`, set a new `ADMIN_PASSWORD` with at least 12 characters. Delete the line
   `ADMIN_PASSWORD_HASH` if there is one, because it wins over the password. Keep the new
   password there.
2. Repeat your `up -d` command. In Coolify, change the variable and choose **Redeploy**. A
   restart alone does not read `.env`.
3. Sign in with the new password.

All browsers are signed out. **Share links and [WebDAV](guides/webdav.md) app passwords keep
working.** If somebody got into your drive, also revoke them in **Shared Links** and
**Settings → WebDAV**, and replace the bot tokens if they could be read.

Files and backups are not affected: `ENCRYPTION_KEY` is something else, and it can't be
changed. The demo administrator has [an own password](configuration.md#public-demo-mode).

<details>
<summary>If you later use an old password again</summary>

Browsers that were signed in with it can get in again, until their sign-in ends (24 hours by
default). To prevent this, wait a day, or set a new `SESSION_SECRET` in `.env`
(`openssl rand -hex 32`).

</details>

## Upgrade and rollback

1. [Make a backup](backup-recovery.md#how-backups-work), download it, and have your
   `ENCRYPTION_KEY` at hand.
2. Wait until **Transfers** shows no unfinished work.
3. Write down which version runs now, so that you can go back:

   ~~~bash
   # A build from source:
   git rev-parse HEAD
   # A ready-made image:
   docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' \
     "$(docker compose ps -q app)"
   ~~~

4. [Install the new version](setup.md#apply-updates-to-an-existing-drive).
5. Sign in, look at **Connections**, and download a file as a test.

**To go back to an earlier 2.3 version**, first wait until **Transfers** shows no unfinished
upload: the older version deletes what the server received. Also
[revoke renamed Download Links](backup-recovery.md#go-back-to-an-earlier-23-version). Then:

- **Ready-made image:** in `TGDRIVE_IMAGE`, replace `dev` after the colon with the long number
  from step 3, and repeat `up -d`.
- **Build from source:** run the commands below and repeat your build command. Later,
  `git switch dev` brings you back to the newest version.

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
2. [Create the new `ENCRYPTION_KEY`](setup.md#save-your-encryption-key), save it outside the
   server, and add it to your `.env`.
3. [Get the v2.3 files](setup.md#get-the-compose-files) in a new folder and copy your `.env`
   into it. Do not use the old Compose files. In Coolify, keep your application and change
   [its branch and image](setup.md#coolify).
4. Start v2.3 with the same MongoDB, channel and project name,
   [on your computer](setup.md#4-start-locally) or
   [on a server](setup.md#docker-compose-on-a-server). The log shows
   `TGDrive 2.2 catalog upgrade finished`.
5. Open some folders, download a file, and look at **Connections**.
6. Do you send files to your bot? Check **Connections → Main Bot**. The bot now needs
   [rights in the channel](setup.md#2-prepare-telegram), and stays off without them.
7. If you had a backup channel, [set it up again](backup-recovery.md#add-a-backup-channel).
8. [Make a new backup](backup-recovery.md#how-backups-work). Keep the v2.2 backup and its key.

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

## Troubleshooting

| Problem | What to do |
| --- | --- |
| TGDrive is slow | Run a [speed check](performance-tuning.md#run-a-speed-check). It names the slowest part |
| The website does not open | Read the log. Usually it can't reach MongoDB: check the address, the password, and **Network Access** in Atlas |
| Another installation owns the database | [Find and stop the other copy](#two-servers-on-one-database) |
| My drive is empty | Do not upload anything. Check `MONGODB_URI` and `MONGODB_DATABASE`, then [restore](backup-recovery.md#restore-after-losing-mongodb) |
| The image cannot be pulled, or the build is `Killed` | [Use a ready-made image](setup.md#use-a-ready-made-image) |
| Sign-in fails with **Cross-origin requests are not allowed** | Your proxy must send `Host` and `X-Forwarded-Proto`. [Trust its address](setup.md#https-in-front-of-tgdrive) if it runs elsewhere |
| An account in **Connections** shows an error | [Find its message](#revoked-tokens-removed-sessions-and-lost-channel-access) |
| A backup fails or can't be opened | [Check the backup](backup-recovery.md#how-backups-work) · [Error codes](backup-recovery.md#restore-after-losing-mongodb) |
| An upload waits for server space | [Make room](performance-tuning.md#diagnose-an-upload-space-wait) |
| An upload can't continue | [Recover it](guides/upload.md#recover-an-interrupted-upload) |
| An old transfer stays in the list after a reinstall | It is saved in this browser only. Choose **Cancel** |
| An archive can't be extracted | [Reasons and limits](guides/files.md#create-zips-and-extract-archives) |
| A video does not play or stops | [Video won't start](guides/files.md#video-wont-start-or-keeps-buffering) |
| Only the browser is slow, a download on the server is fast | [Check the proxy](#http-delivery-and-proxy-configuration) |
| A link that I copied from the address bar does not work for others | It needs your sign-in. [Create a share link](guides/share.md#share-and-revoke) |
| A revoked share still plays | The part that already arrived can't be taken back |

<a name="disposable-media-cache-and-preloads"></a>
<a name="tune-a-busy-installation"></a>
<a name="media-cache-and-slow-installations"></a>

To free disk space, remove files in **Preloads** or lower
[**Media disk cache**](configuration.md#cache-settings). TGDrive gets what it needs from
Telegram again.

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
