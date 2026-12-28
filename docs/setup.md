# Set up TGDrive

[Docs home](README.md) · [How TGDrive works](new-user-guide.md) · [Which server do I need?](hosting.md)

You need Docker, a MongoDB database, a Telegram bot and a private Telegram channel. Steps
1 to 3 prepare them. Then you start TGDrive [on your computer](#4-start-locally), or on a
server with [Docker Compose](#docker-compose-on-a-server) or [Coolify](#coolify).

**On this page**

- [Before you start](#before-you-start)
- [1. Prepare MongoDB](#1-prepare-mongodb)
- [2. Prepare Telegram](#2-prepare-telegram)
- [3. Configure your drive](#3-configure-your-drive)
- [4. Start locally](#4-start-locally)
- [5. Open your drive](#5-open-your-drive)
- [Apply updates to an existing drive](#apply-updates-to-an-existing-drive)
- [If setup stops](#if-setup-stops)
- [Additional bots and Premium accounts](#additional-bots-and-premium-accounts)
- [Hosting beyond your machine](#hosting-beyond-your-machine)

| I want to… | Command or section |
| --- | --- |
| Create the encryption key | `openssl rand -hex 32`, or the [PowerShell command](#save-your-encryption-key) |
| Start on this computer | [Start locally](#4-start-locally) |
| Start on a server | [Docker Compose](#docker-compose-on-a-server) or [Coolify](#coolify) |
| Skip the build on a small server | [Use a ready-made image](#use-a-ready-made-image) |
| Get a public HTTPS address | [HTTPS in front of TGDrive](#https-in-front-of-tgdrive) |
| Install a newer version | [Apply updates](#apply-updates-to-an-existing-drive) |
| React when somebody saw my key | [Somebody saw your key?](#if-somebody-saw-your-key) |
| Move an existing drive | [Move to another host](operations.md#move-to-another-host) |
| Find out why it does not start | [If setup stops](#if-setup-stops) |

<a name="choose-your-installation"></a>

This guide installs v2.3. For the published release, use the
[v2.2.0 guide](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/setup.md).
Stuck? [Ask in the Telegram group](https://t.me/TechZBots_Support).

## Before you start

Install Docker with **Compose 2.24 or newer**, then start it:

| System | Install | Terminal |
| --- | --- | --- |
| Windows | [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) with the WSL 2 backend and **Linux containers** | PowerShell |
| macOS | [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/) | Terminal |
| Linux | [Docker Engine](https://docs.docker.com/engine/install/) and the [Compose plugin](https://docs.docker.com/compose/install/linux/) | Your usual terminal |

Both commands must work before you go on. If Linux says that you have no permission, follow
Docker's [post-installation steps](https://docs.docker.com/engine/install/linux-postinstall/).

~~~bash
docker info
docker compose version
~~~

<a id="get-the-source"></a>

### Get the Compose files

v2.3 is on the branch `dev`:

~~~bash
git clone --branch dev --depth 1 https://github.com/TechShreyash/TGDrive.git
cd TGDrive
~~~

Without Git, [download the ZIP](https://github.com/TechShreyash/TGDrive/archive/refs/heads/dev.zip)
and extract it. Run all commands of this guide in the folder that contains `compose.yaml`.
If you work in WSL, keep this folder in Ubuntu's own file system.

## 1. Prepare MongoDB

MongoDB stores the names, folders and settings of your drive. Choose where it runs:

| Option | Good for | Speed |
| --- | --- | --- |
| [Same server](#mongodb-on-the-same-server) | A server with at least 1 GB of memory, better 2 GB | Fastest |
| [MongoDB Atlas](#mongodb-atlas) | Small servers, or no database to look after | Depends on the distance |

Pick a place close to TGDrive: [a distant database makes every click slow](performance-tuning.md#database-distance).

Only if you already run your own MongoDB: it must be a
**[replica set](reference.md#terms-used-here)**, and its container needs
`--ulimit nofile=64000:64000`, or it can stop.

### MongoDB on the same server

`compose.mongodb.yaml` adds a MongoDB container next to TGDrive. Nobody can reach it from
the internet.

**Use this file only for a new drive.** The new database is empty. If your drive is in
another MongoDB, such as Atlas, keep using that one, or
[move its data](backup-recovery.md#restore-after-losing-mongodb).

1. When you [create `.env`](#3-configure-your-drive), add two passwords. Create each one
   with `openssl rand -hex 24`:

   ~~~dotenv
   MONGODB_PASSWORD=<48-hex-characters>
   MONGODB_ROOT_PASSWORD=<another-48-hex-characters>
   ~~~

2. Leave the `MONGODB_URI` line as it is. The extra file replaces it.
3. Add `-f compose.mongodb.yaml` after the other files in **every** Compose command of this
   guide, for example:

   ~~~bash
   docker compose -f compose.yaml -f compose.server.yaml -f compose.mongodb.yaml up -d
   ~~~

The first start takes about a minute longer.

> [!IMPORTANT]
> - Never change these two passwords on this server. MongoDB keeps the ones from its first
>   start. On a new server with an empty database you can use new ones.
> - `docker compose down -v` deletes the database, and it is lost if the server breaks.
>   [Make a backup](backup-recovery.md#how-backups-work) and keep it elsewhere.

MongoDB 8 needs an x86-64 processor with AVX, or ARMv8.2-A or newer. Some cheap servers and
the Raspberry Pi 4 lack this, and MongoDB stops at once. Use Atlas there.

To update MongoDB, run `pull mongodb` and then `up -d` with the same files.

**On Coolify**, create a separate **Docker Compose** resource on the same server. Paste the
`mongodb` service and its two volumes from `compose.mongodb.yaml`, and set both passwords
as variables. Turn on **Connect To Predefined Network** and deploy. Then use this address
in TGDrive, with the container name that Coolify shows for the database:

~~~dotenv
MONGODB_URI=mongodb://tgdrive:<MONGODB_PASSWORD>@<container-name>:27017/tgdrive?directConnection=true
~~~

### MongoDB Atlas

1. [Create a cluster](https://www.mongodb.com/docs/atlas/tutorial/deploy-free-tier-cluster/)
   in the region closest to TGDrive, and a **database user** that can read and write.
2. In **Network Access**, allow the public IP address of the machine that runs TGDrive.
   Update it when your address changes. Do not allow every address.
3. Open **Connect → Drivers**, copy the address and put in your password.
   [Encode special characters](https://www.mongodb.com/docs/manual/reference/connection-string/)
   in it.

A free cluster has little space. Watch its limits in Atlas, because the size that TGDrive
shows is not what Atlas counts.
[Atlas limits](https://www.mongodb.com/docs/atlas/reference/free-shared-limitations/)

## 2. Prepare Telegram

1. Create a bot with [BotFather](https://t.me/BotFather) and save its **bot token**.
2. Create an application on [Telegram's API page](https://my.telegram.org/apps) and save its
   **API ID** and **API hash**.
3. Create a new **private channel** only for TGDrive. Do not use a group. Leave
   auto-delete **Off**.
4. Add the bot to the channel as an administrator with these three rights:

   | Right | Without it |
   | --- | --- |
   | **Post Messages** | TGDrive does not use the bot |
   | **Delete Messages** | TGDrive does not use the bot |
   | **Edit Messages** | Uploads work, but backups can't be pinned, so TGDrive can't find them after you lose the database |

5. Send a message in the channel and choose **Copy Message Link**. Take the number after
   `/c/` and put `-100` in front. For `https://t.me/c/1234567890/1`, the channel ID is
   `-1001234567890`.

> [!IMPORTANT]
> From now on, leave the channel alone. The messages in it are your files. Do not delete or
> edit them, do not clear the history, do not change pinned messages, and add no other bots.
> A backup cannot bring back a deleted message.

## 3. Configure your drive

Copy the template.

**Windows PowerShell:**

~~~powershell
Copy-Item .env.example .env
~~~

**Linux, WSL or macOS:**

~~~bash
cp .env.example .env
chmod 600 .env
~~~

Open `.env` in a text editor and replace each value, including its `<` and `>`:

| Setting | Value |
| --- | --- |
| `MONGODB_URI` | Your Atlas address. Leave it unchanged with [MongoDB on the same server](#mongodb-on-the-same-server) |
| `API_ID`, `API_HASH` | From Telegram's API page |
| `MAIN_BOT_TOKEN` | The token of your bot |
| `STORAGE_CHANNEL` | Your channel ID, with the minus sign |
| `ADMIN_PASSWORD` | The password of your drive: at least 12 characters, better 15 |
| `ENCRYPTION_KEY` | A key that you create in the next step |

Put a value that contains `$` in single quotes. Keep `.env` private.
[All other settings](reference.md#configuration)

<a name="save-your-encryption-key"></a>

**Create the encryption key** and paste it into `.env`.

With OpenSSL, on Linux, WSL or macOS:

~~~bash
openssl rand -hex 32
~~~

In Windows PowerShell:

~~~powershell
$keyBytes = New-Object byte[] 32
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$rng.GetBytes($keyBytes)
$rng.Dispose()
-join ($keyBytes | ForEach-Object { $_.ToString('x2') })
~~~

> [!IMPORTANT]
> **Save this key now, in a password manager or somewhere else outside the server.**
>
> - It locks your files in Telegram and your backup files. If you lose it, both are gone
>   for good. Nobody can recover it.
> - It can never be changed. Use the same key after a reinstall, on a new server and for a
>   restore. TGDrive does not start with another key.
> - Keep it private. Somebody with the key and access to your channel can read your files.
>
> [What is encrypted](reference.md#stored-file-encryption)

**You did not save it, but the drive still runs?** It is in `.env` on the server, or in the
variables in Coolify. Copy it now.

<a name="if-somebody-saw-your-key"></a>

**Somebody saw your key?** You can't change it, but the key alone opens nothing. That person also
needs to get into your channel.

1. Remove people you do not trust from the channel, and turn on two-step verification for your
   Telegram account.
2. Did somebody see all of `.env`, or a backup file too? Get a new token for each bot from
   BotFather and save it in **Connections**. For `.env`, also change
   [`ADMIN_PASSWORD`](operations.md#forgotten-login-password) and the password of your Atlas user.
3. To be sure, start again with a new key: download all files that you want to keep, then
   [start a new drive](backup-recovery.md#start-a-new-drive) and upload them there.
   [rclone](guides/webdav.md#rclone) can download the whole drive.

## 4. Start locally

These commands build TGDrive and start it on your own computer. For a server, go to
[Docker Compose on a server](#docker-compose-on-a-server) or [Coolify](#coolify).

~~~bash
docker compose -f compose.yaml -f compose.override.yaml -f compose.source.yaml up -d --build
docker compose -f compose.yaml -f compose.override.yaml -f compose.source.yaml ps
~~~

The first build takes a while. When `app` is **healthy**, [open your drive](#5-open-your-drive).

| Later action | Command |
| --- | --- |
| Stop | `docker compose stop app` |
| Start again | `docker compose start app` |
| Restart | `docker compose restart app` |
| Use a changed `.env` or new source files | Repeat the build command above |

To start TGDrive together with Docker, add `TGDRIVE_RESTART_POLICY=unless-stopped` to `.env`
and repeat the build command.

> [!WARNING]
> Never run `docker compose down -v`. It deletes the volumes with
> [unfinished uploads and secrets](operations.md#what-is-saved-where).

### Build from the repository, dev or local edits

The build command uses the files in your folder, also with your own edits.

**For a test drive on the same computer**, use another folder. Its `.env` needs another database,
channel, bot and `PORT`. Start every command with `docker compose -p tgdrive-test`, so that Docker
keeps the data of the two drives apart.

<a name="deploy-your-custom-image-to-another-machine"></a>

<details>
<summary>Build an image on one machine and run it on another</summary>

Choose the platform of the server, `linux/amd64` or `linux/arm64`, and a new tag for each
build, so that you can go back:

~~~bash
docker login registry.example.com
docker buildx build --platform linux/amd64 \
  --tag registry.example.com/myteam/tgdrive:custom-1 --push .
~~~

On the server, set `TGDRIVE_IMAGE=registry.example.com/myteam/tgdrive:custom-1` and start it
like a [ready-made image](#use-a-ready-made-image). A private image also needs
`docker login` on the server. To go back, set the previous tag and start again.

</details>

## 5. Open your drive

1. Open [http://127.0.0.1:8000](http://127.0.0.1:8000), or your HTTPS address on a server.
   Sign in with `ADMIN_PASSWORD`.
2. In **My Files**, choose **New → Upload Files** and pick a small file. In **Transfers**,
   wait for **Completed**.
3. Open the file from **My Files**, choose **Download**, and check that the copy is the
   same as the original.

   <details>
   <summary>Compare every byte</summary>

   Both lines must show the same hash. Replace the two paths with yours.

   - **Windows PowerShell:** `Get-FileHash -Algorithm SHA256 -LiteralPath './photo.jpg', "$HOME/Downloads/photo.jpg"`
   - **Linux or WSL:** `sha256sum ./photo.jpg "$HOME/Downloads/photo.jpg"`
   - **macOS:** `shasum -a 256 ./photo.jpg "$HOME/Downloads/photo.jpg"`

   </details>

4. [Make your first backup](backup-recovery.md#how-backups-work) and save it
   [together with your key](backup-recovery.md#what-to-save-outside-your-server).
5. In **Settings**, set your **Timezone**. It starts as India (Asia/Kolkata), and links
   expire by this clock.

<a name="find-your-telegram-user-id"></a>

6. To save files by sending them to your bot, send it any message in Telegram. It answers
   with your user ID. Enter this number in **Settings → Bot imports** and choose
   **Add user**. Until then, the bot accepts files from nobody.

**Your drive runs. Read this next: [things that surprise people](good-to-know.md).** It
takes four minutes and can save your files.

<a name="features-and-settings-after-setup"></a>
<a name="optional-independent-channel-protection"></a>

After that: [use TGDrive](README.md#use-tgdrive) · [change settings](configuration.md)

## Apply updates to an existing drive

From v2.0, v2.1 or v2.2, follow [these steps](operations.md#upgrade-from-22-or-earlier)
instead.

1. [Make a backup](backup-recovery.md#how-backups-work) and wait until **Transfers** shows
   no unfinished work.
2. In the folder with `compose.yaml`, run `git pull`. If you use the ZIP, extract the new
   one to a new folder and copy your `.env` into it. Docker finds your data by the project
   name `tgdrive`, not by the folder.
3. Repeat the command that started TGDrive, with the same `-f` files. `docker compose ls` shows
   which ones you used. In Coolify, choose **Redeploy**.

Old builds stay on the disk. `docker image prune` and `docker builder prune` remove them
and do not touch your data. [Go back to an older version](operations.md#upgrade-and-rollback)

## If setup stops

Read the last lines of the log:

~~~bash
docker compose logs --tail=100 app
~~~

| Problem | What to check |
| --- | --- |
| Docker command fails | Is Docker running? On Linux, may your user use it? |
| The image cannot be pulled (`denied` or `not found`) | [Build from source](#4-start-locally), or set `TGDRIVE_IMAGE` to a [ready-made image](#use-a-ready-made-image) |
| The build stops with `Killed` or exit code 137 | The server has too little memory to build. Use a [ready-made image](#use-a-ready-made-image) |
| Database connection fails | The password in the address, **Network Access** in Atlas, and whether the cluster runs |
| `mongodb` never becomes healthy | Read `docker compose -f compose.yaml -f compose.mongodb.yaml logs mongodb`. Usually a changed password or a processor without AVX |
| Bot cannot use the channel | Token, channel ID, private channel, auto-delete off, [bot rights](#2-prepare-telegram) |
| Your existing drive is missing | `MONGODB_URI` and `MONGODB_DATABASE`. **Do not start a new drive in its place** |
| Port already in use | Set another `PORT` in `.env` and repeat the start command |
| Sign-in over HTTPS fails with **Cross-origin requests are not allowed** | Your proxy must send `Host` and `X-Forwarded-Proto`. If it runs in a container or on another server, [trust its address](#https-in-front-of-tgdrive) |
| You are signed out after a reload | A server needs HTTPS. [HTTP or HTTPS?](operations.md#can-tgdrive-run-over-http) |
| A changed setting has no effect | [Which value counts](configuration.md#settings-in-env) |

[More problems and answers](operations.md#troubleshooting)

<a name="reinstall-or-move-to-another-machine"></a>

## Additional bots and Premium accounts

More bots speed up files of 256 MiB or more, and many files at once. A small upload is not
faster. [Measured speeds](performance.md#automatic-parts)

1. Create the bot with BotFather. Add it to the **same channel** as an administrator with
   [the same three rights](#2-prepare-telegram).
2. In TGDrive, choose **Connections → Add Storage Bot**, paste the token and choose
   **Verify and Save**. No restart is needed.

Finish all transfers before you remove or replace a bot.

A Telegram Premium account is optional: **Connections → Connect Premium Account**. It does
not raise the size limit, and its speed was not measured.

## Hosting beyond your machine

Do steps 1 to 3 first. Then choose by the size of your server:

| Server | MongoDB | TGDrive |
| --- | --- | --- |
| 512 MB, 1 CPU | [Atlas](#mongodb-atlas) | [Ready-made image](#use-a-ready-made-image) |
| 1 GB, 1 CPU | [Atlas](#mongodb-atlas). The [same server](#mongodb-on-the-same-server) works too, but it is tight | [Ready-made image](#use-a-ready-made-image) |
| 4 GB, 2 CPU | [Same server](#mongodb-on-the-same-server) | Build from source, or a ready-made image |

<a name="other-hosting"></a>

Other platforms need Docker Compose, a disk that stays, and one running copy of TGDrive.
Hosts that sleep or cut long requests interrupt uploads.

### Docker Compose on a server

1. On a server with 1 GB or less, add 1 GB of swap space first:

   ~~~bash
   sudo fallocate -l 1G /swapfile
   sudo chmod 600 /swapfile
   sudo mkswap /swapfile
   sudo swapon /swapfile
   echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
   ~~~

2. [Get the Compose files](#get-the-compose-files) and prepare `.env`, as above.
3. Start TGDrive with a [ready-made image](#use-a-ready-made-image), or build it:

   ~~~bash
   docker compose -f compose.yaml -f compose.server.yaml -f compose.source.yaml up -d --build
   ~~~

   Add `-f compose.mongodb.yaml` for [MongoDB on the same server](#mongodb-on-the-same-server).
   Use the same files in every later `up` command.
4. Put [HTTPS in front of TGDrive](#https-in-front-of-tgdrive).
5. [Open your drive](#5-open-your-drive) at its public address.

#### Use a ready-made image

Building needs much more memory than running, and can stop on a server with less than 2 GB.
There is a finished image of v2.3 for x86-64 and ARM64. Add it to `.env`:

~~~dotenv
TGDRIVE_IMAGE=ghcr.io/techshreyash/tgdrive-deployment:dev
~~~

Then start without `compose.source.yaml`:

~~~bash
docker compose -f compose.yaml -f compose.server.yaml up -d
~~~

Keep this line in `.env`: without it you get the published release, which is not v2.3 yet.
Each `up -d` installs the newest finished image. The very latest changes can be missing from it
for some days.

#### HTTPS in front of TGDrive

TGDrive listens only on `127.0.0.1:8000` of the server. A reverse proxy gives it a public
HTTPS address.

1. Point the DNS name of your drive at the server and open the ports 80 and 443.
2. If you have no proxy yet, install [Caddy](https://caddyserver.com/docs/install). It gets
   the certificate by itself. Put this in `/etc/caddy/Caddyfile` with your own name, then
   run `sudo systemctl reload caddy`:

   ~~~text
   drive.example.com {
       reverse_proxy 127.0.0.1:8000
   }
   ~~~

   With nginx, send `Host`, `X-Forwarded-For` and `X-Forwarded-Proto`, and set
   `client_max_body_size 0` and `proxy_request_buffering off`. Its default limit of 1 MB
   refuses uploads.

A proxy on the server itself needs no more settings. If your proxy runs in a container, put it
into a private Docker network with TGDrive, send requests to `app:8000`, and write the proxy's
IP address into `.env` as `FORWARDED_ALLOW_IPS`.
[Check your public address](operations.md#https-and-private-configuration)

### Coolify

1. Create a public Git application from `https://github.com/TechShreyash/TGDrive` on the
   branch **dev**. Under **General → Build pipeline**, choose **Docker Compose**, with
   **Base Directory** `/` and **Docker Compose Location** `/compose.yaml`.
2. Enter the [settings from step 3](#3-configure-your-drive) in **Environment Variables**.
   Choose **Literal** for values with `$`. Set `TGDRIVE_IMAGE` to the
   [ready-made image](#use-a-ready-made-image).
3. Under **Domains**, add an HTTPS address for **app** with the port 8000, such as
   `https://drive.example.com:8000`. Point its DNS name at the server.
4. Choose **Deploy**. When the container is healthy, [open your drive](#5-open-your-drive).

**Redeploy** installs the newest image. Your website is away for a short time, because two
containers cannot use one drive: visitors see **TGDrive is starting** while the new
container waits for the old one, up to 65 seconds. Turn off Git auto-deploy to choose the
time yourself. When you switch an old installation to this Compose file, keep the same
application, variables and volumes. `/compose.prebuilt.yaml` still works.

#### Large WebDAV copies on Coolify

Uploads in the browser need no change. But Coolify's proxy, Traefik, ends each request after 60
seconds, and a program such as rclone uploads a whole file in one request. To allow long uploads:

1. In Coolify, open **Servers**, choose your server and open **Proxy**. Under **Traefik
   configuration**, find the list named `command`.
2. Add this line to the list, with the same indentation as the others:

   ~~~yaml
   - '--entrypoints.https.transport.respondingTimeouts.readTimeout=0'
   ~~~

3. Save, then choose **Restart Proxy**. All websites on this server are away for a few seconds.

<a name="coolify-with-a-manually-built-image"></a>

<details>
<summary>Build and publish your own test image with GitHub Actions</summary>

Use a separate test application with its own database, channel and volumes.

1. Fork TGDrive. In GitHub, open **Actions → Build deployment image → Run workflow** and
   select **dev**. It waits for [passing CI](development.md#deployment-images-need-passing-ci)
   on the same commit. It publishes the tag `:dev`, and records the exact commit tag and digest.
2. Set the package to **Public**, or sign in to the registry on the server.
3. Set `TGDRIVE_IMAGE=ghcr.io/<owner>/<repo>-deployment:dev` in Coolify, turn off
   **Auto Deploy**, and choose **Redeploy** after each build.

To deploy from the same run, create a GitHub environment `tgdrive-dev`, limited to the dev
branch. Save Coolify's deploy hook as `COOLIFY_DEV_DEPLOY_WEBHOOK` and a deploy-only API
token as `COOLIFY_DEV_API_TOKEN`. Then select **Redeploy the dev application in Coolify
after publishing**.
[Coolify deploy webhooks](https://coolify.io/docs/core/automation/deploy-webhooks)

</details>

### Coolify with the Docker Image type

Prefer Docker Compose: `/compose.yaml` sets storage, limits and shutdown for you. With the
type **Docker Image**, set these yourself. Finish all transfers before you add the volumes,
because they start empty.

| Coolify setting | Value | Without it |
| --- | --- | --- |
| **Persistent Storage** | A volume at `/app/data` and another at `/app/cache` | Each deployment deletes unfinished uploads and Telegram sessions |
| **Consistent Container Names** | On | Two containers fight for the drive, and the deployment can fail |
| **Stop grace period** | `90` seconds | The next start can wait up to a minute longer |
| **Resource limits → Memory** | Empty, or a limit such as `2g` | Nothing: TGDrive adapts to the server or the limit |
| **Custom Docker options** | `--init --pids-limit 2048 --oom-score-adj 500 --cap-drop ALL --security-opt no-new-privileges:true` | Less protection |
| Variable | `TGDRIVE_PROXY_HOSTS=coolify-proxy` | All visitors share one login limit |
| Variable | `TGDRIVE_AUTO_SECRETS=true` | You must set `SESSION_SECRET` yourself |
