# Set up TGDrive

[Docs home](README.md) · [How TGDrive works](new-user-guide.md)

Build **v2.3 from `dev`**, upload a sample, and check that your download matches.

You'll need Docker Compose, an empty MongoDB database, a Telegram bot, and a
new private channel.

<a name="choose-your-installation"></a>

- **Install on your computer.** Start at [Before you start](#before-you-start) and follow steps 1–5.
- **Install on a server.** Follow the prerequisites and steps 1–3, then deploy with
  [Coolify](#coolify) or [Docker Compose](#docker-compose-on-a-server). Both cover small
  servers with 512 MB or 1 GB of memory.
- **Use v2.2.0.** Follow the [published setup guide](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/setup.md).
- **Already have a drive?** Start with [upgrade and rollback](operations.md#upgrade-and-rollback).

[Compare hosting options](hosting.md#local-computer-or-server) · [Ask for setup help](https://t.me/TechZBots_Support)

<details>
<summary>Contents</summary>

- [Before you start](#before-you-start)
  - [Get the Compose files](#get-the-source)
- [1. Prepare MongoDB](#1-prepare-mongodb)
  - [MongoDB on the same server](#mongodb-on-the-same-server)
  - [MongoDB Atlas](#mongodb-atlas)
- [2. Prepare Telegram](#2-prepare-telegram)
- [3. Configure your drive](#3-configure-your-drive)
- [4. Start locally](#4-start-locally)
  - [Build from the repository, dev or local edits](#build-from-the-repository-dev-or-local-edits)
    - [Deploy your custom image to another machine](#deploy-your-custom-image-to-another-machine)
- [5. Open your drive](#5-open-your-drive)
- [Apply updates to an existing drive](#apply-updates-to-an-existing-drive)
- [If setup stops](#if-setup-stops)
- [Reinstall or move to another machine](#reinstall-or-move-to-another-machine)
- [Additional bots and Premium accounts](#additional-bots-and-premium-accounts)
- [Hosting beyond your machine](#hosting-beyond-your-machine)
  - [Coolify](#coolify)
  - [Coolify with a manually built image](#coolify-with-a-manually-built-image)
  - [Coolify with the Docker Image type](#coolify-with-the-docker-image-type)
  - [Docker Compose on a server](#docker-compose-on-a-server)
    - [Use a ready-made image](#use-a-ready-made-image)
    - [HTTPS in front of TGDrive](#https-in-front-of-tgdrive)
  - [Other hosting](#other-hosting)
- [Features and settings after setup](#features-and-settings-after-setup)
- [Optional independent channel protection](#optional-independent-channel-protection)

</details>

## Before you start

Install Docker with **Compose 2.24 or newer**, then start it:

| System | Install | Terminal |
| --- | --- | --- |
| Windows | [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/), default WSL 2 backend, **Linux containers** | PowerShell |
| macOS | [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/) | Terminal |
| Linux | [Docker Engine](https://docs.docker.com/engine/install/) and the [Compose plugin](https://docs.docker.com/compose/install/linux/) | Your usual terminal |

These commands must work before continuing:

~~~bash
docker info
docker compose version
~~~

Use `docker compose` with a space. For Linux permission errors, follow Docker's
[post-installation steps](https://docs.docker.com/engine/install/linux-postinstall/).
Windows users can stay in PowerShell. If you choose WSL, enable
[Docker's WSL integration](https://docs.docker.com/desktop/features/wsl/) and keep
the project in Ubuntu's filesystem; use the same terminal/folder consistently.

<a id="get-the-source"></a>

### Get the Compose files

With Git installed, clone the development branch from PowerShell, WSL, Linux,
or macOS:

~~~bash
git clone --branch dev --depth 1 https://github.com/TechShreyash/TGDrive.git
cd TGDrive
~~~

You can also [download the dev source ZIP](https://github.com/TechShreyash/TGDrive/archive/refs/heads/dev.zip).
Extract it and open a terminal in the directory containing `compose.yaml`.
Run the rest of this guide from that directory. Keep a separate development
drive when testing alongside an existing installation.

## 1. Prepare MongoDB

MongoDB stores your file index and settings; Telegram stores file contents.
Choose where it runs:

| Option | Good for | Speed |
| --- | --- | --- |
| [Same server](#mongodb-on-the-same-server) | A server with at least 1 GB of memory, better 2 GB | Fastest |
| [MongoDB Atlas](#mongodb-atlas) | Small servers, or no database to look after | Depends on the distance |

The distance matters, because each action makes several database requests one after
another. **Each 10 ms between TGDrive and MongoDB adds about 10 ms to opening a
folder**, 70 ms to moving a file and 110 ms to storing a small one.
[How to check it](performance-tuning.md#database-distance).

Any other MongoDB must be a **[replica set](reference.md#terms-used-here)**, not a
standalone container. Start its container with `--ulimit nofile=64000:64000`: Docker often
allows only 1,024 open files, and MongoDB stops when it needs more.

### MongoDB on the same server

`compose.mongodb.yaml` adds a MongoDB container next to TGDrive. It is a replica set
with one member. It has its own login for TGDrive and publishes no port.

**This file is for a new drive.** The new database starts empty. If you already have a
drive in another MongoDB, such as Atlas, keep using it, or first
[move its data](backup-recovery.md#restore-after-losing-mongodb). Your old files stay in
the old database.

1. When you [create `.env`](#3-configure-your-drive), add two passwords. Create each one
   with `openssl rand -hex 24`. Use only letters and digits.

   ~~~dotenv
   MONGODB_PASSWORD=<48-hex-characters>
   MONGODB_ROOT_PASSWORD=<another-48-hex-characters>
   ~~~

2. Leave the `MONGODB_URI` line as it is. The extra file replaces it.
3. Add `-f compose.mongodb.yaml` at the end of the files in **every** Compose command in
   this guide. For example, on a server with a [ready-made image](#use-a-ready-made-image):

   ~~~bash
   docker compose -f compose.yaml -f compose.server.yaml -f compose.mongodb.yaml up -d
   ~~~

The first start takes about a minute longer. TGDrive waits until the database is ready.

> [!IMPORTANT]
> - Keep both passwords. MongoDB uses the values from its first start.
> - `docker compose down -v` deletes the database.
> - The database is lost with the server. [Confirm a backup](backup-recovery.md#how-backups-work)
>   and keep your `ENCRYPTION_KEY` elsewhere, so you can
>   [restore the drive](backup-recovery.md#restore-after-losing-mongodb).

MongoDB 8 needs an x86-64 processor with AVX, or ARMv8.2-A or newer. Some cheap virtual
servers and the Raspberry Pi 4 lack this, and MongoDB then stops at once. Use Atlas there.

To install MongoDB updates, run `pull mongodb` and then `up -d` with the same files.

**On Coolify**, create a separate **Docker Compose** resource on the same server. Paste
the `mongodb` service and its two volumes from `compose.mongodb.yaml`, and set both
passwords as variables. Turn on **Connect To Predefined Network** and deploy. Then set
this address in TGDrive, with the container name that Coolify shows for the database:

~~~dotenv
MONGODB_URI=mongodb://tgdrive:<MONGODB_PASSWORD>@<container-name>:27017/tgdrive?directConnection=true
~~~

### MongoDB Atlas

> [!NOTE]
> Catalog capacity depends on names, search tokens, file parts, indexes and saved
> work; there is no reliable files-per-tier ceiling. Monitor the provider's storage,
> traffic and operation quotas before they fill. TGDrive's database-size reading
> is not Atlas's quota meter; see [Atlas limits and monitoring](https://www.mongodb.com/docs/atlas/reference/free-shared-limitations/).

1. [Create an Atlas cluster](https://www.mongodb.com/docs/atlas/tutorial/deploy-free-tier-cluster/)
   in the region closest to the machine running TGDrive, and a
   **database user** with read/write access.
2. In **Network Access**, allow your TGDrive machine's public IP.
3. Open **Connect → Drivers**, copy the URI and replace its password placeholder.
   [Encode reserved password characters](https://www.mongodb.com/docs/manual/reference/connection-string/).

Keep the URI private. Use a dedicated database; the default name is `tgdrive`.
Update the IP allowlist when your network changes; avoid allowing every IP.

## 2. Prepare Telegram

1. Create a bot with [BotFather](https://t.me/BotFather) and save its **bot token**.
2. Create an application at [Telegram's API page](https://my.telegram.org/apps)
   and save its **API ID** and **API hash**.
3. Create a dedicated **private broadcast channel**, with no public username and
   message auto-delete **Off**. Do not use a group.
4. Add the bot as a channel administrator with **Post Messages**, **Delete
   Messages** and **Edit Messages**. Editing rights are required to pin database
   backups for recovery, including without an independent backup channel.
   Leave unrelated administrator rights off.
5. Send one identification message and use **Copy Message Link**. From a link
   like `https://t.me/c/1234567890/1`, your channel ID is `-1001234567890`:
   prepend `-100` to the number after `/c/`.

> [!IMPORTANT]
> Make file changes through TGDrive. Do not edit/delete storage messages, clear
> channel history, change recovery pins or add moderation bots. Keep enabled
> accounts' channel access. A database backup cannot restore deleted file bytes.

## 3. Configure your drive

Copy the template once. **Windows PowerShell:**

~~~powershell
Copy-Item .env.example .env
~~~

**Linux, WSL or macOS:**

~~~bash
cp .env.example .env
chmod 600 .env
~~~

Open `.env` in a text editor and fill in:

| Setting | Value |
| --- | --- |
| `MONGODB_URI` | Your private Atlas/replica-set connection URI. Leave it unchanged with [MongoDB on the same server](#mongodb-on-the-same-server) |
| `API_ID` / `API_HASH` | From Telegram's API page |
| `MAIN_BOT_TOKEN` | Your bot's token. Change it later in **Connections** |
| `STORAGE_CHANNEL` | Your channel's negative numeric ID |
| `ADMIN_PASSWORD` | A unique web password: 12 characters minimum, 15+ recommended |
| `ENCRYPTION_KEY` | Generate the 64-character key below. [Save a copy off the server](#save-your-encryption-key). |

<a name="save-your-encryption-key"></a>

For a new drive, generate the key once and paste the result into `.env`.

**Windows PowerShell:**

~~~powershell
$keyBytes = New-Object byte[] 32
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$rng.GetBytes($keyBytes)
$rng.Dispose()
-join ($keyBytes | ForEach-Object { $_.ToString('x2') })
~~~

**Linux, WSL, or macOS with OpenSSL:**

~~~bash
openssl rand -hex 32
~~~

> [!IMPORTANT]
> **`ENCRYPTION_KEY` is the only key for everything.** It encrypts all your
> TGDrive files stored in Telegram and your `.tgdb` database backup files.
> The owner must always keep a copy in a password manager outside the server.
> It **cannot be changed** later—not even when moving TGDrive to another server,
> reinstalling, or restoring. **Losing it means permanently losing all your
> TGDrive data**—neither encrypted files nor `.tgdb` backups can be recovered.
> [Encryption coverage](reference.md#stored-file-encryption) ·
> [Off-host recovery material](backup-recovery.md#save-off-host-recovery-material)

Keep `.env` private. Remove placeholder angle brackets, single-quote values
containing `$`, and open the file in an editor to make changes. Leave
`SESSION_SECRET` unset for a new installation so TGDrive can generate and retain
it. [Optional settings and hashed passwords](reference.md#configuration).

## 4. Start locally

Build and start the current checkout. Run both commands from the folder
containing `compose.yaml` and your `.env`.

~~~bash
docker compose -f compose.yaml -f compose.override.yaml -f compose.source.yaml up -d --build
docker compose -f compose.yaml -f compose.override.yaml -f compose.source.yaml ps
~~~

The first build downloads Docker layers and locked dependencies. Wait for
`app` to be running and healthy. Healthy means that the website answers. It stays
healthy when Telegram or MongoDB has a problem later, so that you can still open the app
and repair it. For monitoring, use [`/health/ready`](api.md#session-configuration-health-and-assets).
The local override binds to `127.0.0.1:8000`
by default. Docker must stay on to serve the drive. If startup stops,
[check the logs and prerequisites](#if-setup-stops).

| Later action | Command |
| --- | --- |
| Stop | `docker compose stop app` |
| Start the existing container | `docker compose start app` |
| Restart | `docker compose restart app` |
| Rebuild after updating the source or apply an edited `.env` | Repeat the build-and-start command above. |

The first three commands operate on the existing local container in the same
Compose project. Let **Stop** finish its graceful shutdown. For automatic
restart when Docker starts, set `TGDRIVE_RESTART_POLICY=unless-stopped` and
repeat the build-and-start command.

> [!WARNING]
> Keep `.env`, both named volumes, and the Compose project name. Removing the
> volumes with `docker compose down -v` deletes local keys and recovery state.

### Build from the repository, dev or local edits

For local edits, follow [Start locally](#4-start-locally). The source override
builds the current working tree into `tgdrive:local`. For a released tag, open
its version of this guide before building. Use the same three Compose files
from the local start command for `logs --tail=100 app`.

For a checkout on a server behind your own HTTPS proxy, see
[Docker Compose on a server](#docker-compose-on-a-server). For a test drive,
use a separate project, port, database, and Telegram channel.

#### Deploy your custom image to another machine

Build on a development machine or CI so the deployment server only needs to
pull the finished image. Use a registry and repository you can publish to.
Choose the deployment server's platform, commonly `linux/amd64` or
`linux/arm64`, and give each build a distinct tag so you can roll back.

~~~bash
docker login registry.example.com
docker buildx build --platform linux/amd64 \
  --tag registry.example.com/myteam/tgdrive:custom-1 --push .
~~~

Set `TGDRIVE_IMAGE=registry.example.com/myteam/tgdrive:custom-1` in the
deployment's environment. For a private image, configure pull credentials on
the deployment host. In Coolify, use `/compose.yaml` and choose **Redeploy**.
For a server with its own HTTPS proxy, run

~~~bash
docker compose -f compose.yaml -f compose.server.yaml up -d
docker compose -f compose.yaml -f compose.server.yaml ps
~~~

Open the drive through its normal URL and confirm your change. To roll back,
set `TGDRIVE_IMAGE` to the previous tag and run the same redeploy step.
If you publish test builds from GitHub's `dev` branch, the
[manual dev workflow](#coolify-with-a-manually-built-image) provides a stable
test tag that you can reuse across builds.

## 5. Open your drive

1. Open [http://127.0.0.1:8000](http://127.0.0.1:8000) for a local install or your
   configured HTTPS URL on a server. Sign in with `ADMIN_PASSWORD`.
2. Create a plain-text file named `tgdrive-check.txt` with a short line of text.
   In **My Files**, choose **New → Upload Files** and select that file.
   In **Transfers**, wait for **Completed**. The file should appear in **My Files**.
3. Open the sample from **My Files** and choose **Download** in the preview
   toolbar. Save the copy to a different directory so you can compare it with
   the original.
4. Compare the SHA-256 hashes. In the examples, replace the paths with the original
   and downloaded file paths. Both hashes should match.

   For the commands below, the terminal is open in the original file’s folder
   and the browser saved the copy in Downloads.

   **Windows PowerShell:**

   ~~~powershell
   Get-FileHash -Algorithm SHA256 -LiteralPath './tgdrive-check.txt', "$HOME/Downloads/tgdrive-check.txt"
   ~~~

   **Linux or WSL:**

   ~~~bash
   sha256sum ./tgdrive-check.txt "$HOME/Downloads/tgdrive-check.txt"
   ~~~

   **macOS:**

   ~~~bash
   shasum -a 256 ./tgdrive-check.txt "$HOME/Downloads/tgdrive-check.txt"
   ~~~

5. [Create and confirm a backup](backup-recovery.md#how-backups-work), then
   [save the off-host recovery material](backup-recovery.md#save-off-host-recovery-material).

<a name="find-your-telegram-user-id"></a>

6. To save files by sending them to your bot, send it any message in Telegram.
   It replies with your numeric Telegram user ID. Open **Settings → Bot
   imports**, enter that ID and choose **Add user**. No one can send files to the
   bot until you do. [Bot access and saving options](configuration.md#telegram-bot-access)

You're ready to [use TGDrive](README.md#use-tgdrive). For larger transfers, review
[upload and disk budgets](configuration.md#transfer-limits).

## Apply updates to an existing drive

Review the [upgrade and rollback steps](operations.md#upgrade-and-rollback).
Keep your database, Telegram channel, keys, project name and volumes.

1. In the folder with `compose.yaml`, run `git pull`. If you use the source ZIP,
   extract the new one to a new folder and copy your `.env` into it. Docker finds your
   volumes by the project name `tgdrive`, not by the folder.
2. Repeat the command that started TGDrive, with the same `-f` files:
   the [build command](#4-start-locally) for a build, or `up -d` for a
   [ready-made image](#use-a-ready-made-image). In Coolify, choose **Redeploy**.

Old builds stay on the disk. To free the space, run `docker image prune` and
`docker builder prune`. Neither touches your volumes. Versions 2.0–2.2 also need the
[backup-key upgrade](operations.md#upgrade-from-22-or-earlier).

## If setup stops

For a local development build, read the latest application logs:

~~~bash
docker compose -f compose.yaml -f compose.override.yaml -f compose.source.yaml logs --tail=100 app
~~~

| Problem | First check |
| --- | --- |
| Docker command fails | Start Docker; check Linux user permissions |
| The image cannot be pulled (`denied` or `not found`) | [Build from source](#4-start-locally), or set `TGDRIVE_IMAGE` to a [ready-made image](#use-a-ready-made-image) |
| The build stops with `Killed` or exit code 137 | The server has too little memory to build. Use a [ready-made image](#use-a-ready-made-image) |
| Database connection fails | URI password, Atlas IP allowlist, cluster availability |
| `mongodb` never becomes healthy | Read `logs mongodb`. Changed passwords or a processor without AVX are the usual causes |
| Bot cannot use the channel | Token, channel ID, private broadcast channel, auto-delete off, bot permissions |
| Existing drive is missing | Database name; **do not initialize a replacement** |
| Port already in use | Set a free `PORT` in `.env`, recreate and open that localhost port |
| Sign-in over HTTPS fails with **Cross-origin requests are not allowed** | Your proxy must send `Host` and `X-Forwarded-Proto`. If it runs in a container or on another server, [trust its address](#https-in-front-of-tgdrive) |
| Login disappears on reload | Local HTTP needs `COOKIE_SECURE=false`; hosted access needs HTTPS |
| Edited setting has no effect | Recreate; saved dashboard preferences override matching startup defaults |

More help: [Troubleshooting](operations.md#troubleshooting).

## Reinstall or move to another machine

[Reopen the existing drive](operations.md#reopen-after-losing-the-local-installation)
using the **same MongoDB database and the exact same original `ENCRYPTION_KEY`**.
The encryption key cannot be changed when moving to another server.
**Do not initialize the drive again.**

## Additional bots and Premium accounts

After setup, add bots through **Connections → Add Storage Bot**.
First add each bot as an administrator of the same channel with **Post Messages**,
**Delete Messages** and **Edit Messages**. TGDrive needs the last one to pin backups.
Paste the BotFather token and choose **Verify and Save**. TGDrive uses the
bot’s Telegram name and username and enables the connection when it is saved.
You can add accounts at any time. Finish pending transfers before removing or
replacing one.

Premium is optional. Use **Connections → Connect Premium Account** to sign in,
or its advanced controls to import an authorized session. All accounts use the
same **2000 MiB** document cap and [automatic splitting](guides/upload.md#upload-a-large-file).
With the standard **File split size**, a file of 256 MiB or more goes through up to
four accounts at once, which is [usually much faster](performance.md#automatic-parts).
Premium clients are preferred when available; extra accounts do not guarantee
more speed or bypass Telegram cooldowns. A live Premium speedup has not been measured.

## Hosting beyond your machine

Server deployments need HTTPS, persistent storage and the same MongoDB/Telegram
preparation above. For deployment choices, see [Self-hosting](hosting.md).

### Coolify

1. Create a public Git application from `https://github.com/TechShreyash/TGDrive`
   on **dev** for v2.3 testing. Under **General → Build pipeline**, choose **Docker Compose**,
   **Base Directory** `/` and **Docker Compose Location** `/compose.yaml`.
2. Enter the [required variables](#3-configure-your-drive) in **Environment Variables**.
   Choose **Literal** for values containing `$`. Set `TGDRIVE_IMAGE` to the
   [ready-made v2.3 image](#use-a-ready-made-image) or to one that
   [you built](#coolify-with-a-manually-built-image).
3. Under **Domains**, add an HTTPS domain for **app**, including its internal
   port, such as `https://drive.example.com:8000`. Point DNS at the server.
4. Choose **Deploy**, confirm the container is healthy, then complete
   [first login and backup](#5-open-your-drive).

Use **Redeploy** to pull the newest image under your configured tag. Turn off
Git auto-deploy to update on your own schedule. Preserve the existing Coolify
application, variables and volumes when switching to the image-based Compose
file. Older installations using `/compose.prebuilt.yaml` can keep that path.
Only one container can own a drive. A Docker Compose application stops the old
container before it starts the new one. The new container answers
its health check at once and shows a **TGDrive is starting** page. It waits up to
65 seconds for the old container to stop, then opens the drive. If the old one is
still running after that, the new one exits and its restart policy tries again.
Expect a short break rather than a zero-downtime update.
A normal stop takes less than 30 seconds. A container that is killed earlier keeps
its ownership for about 20 seconds more, and the next one has to wait for that. With a new
data volume it is up to a minute.
[Coolify Compose guide](https://coolify.io/docs/applications/builds/docker-compose).

### Coolify with a manually built image

Set this variable **once** in a separate test deployment. Use its own database,
Telegram channel and persistent volumes.

~~~dotenv
TGDRIVE_IMAGE=ghcr.io/techshreyash/tgdrive-deployment:dev
~~~

1. Turn off **Auto Deploy** for this application.
2. In GitHub, go to **Actions → Build deployment image → Run workflow** and select
   **dev**. The workflow must be available on the default branch and on dev.
   Run it only when you want a testing checkpoint. It publishes the same
   `:dev` tag and also records the exact commit tag and digest for rollback.
3. After the build succeeds, choose **Redeploy**. The server pulls the image
   published under `:dev`. Forks use their own `ghcr.io/<owner>/<repo>-deployment:dev`
   package. Set package visibility to **Public** for anonymous pulls, or sign in
   to the private registry on the deployment server. For a local test drive,
   `docker compose up -d` applies the same image tag.

For one-click deployment from the same run, create a GitHub environment called
`tgdrive-dev` restricted to the dev branch. Store the test application's
authenticated deploy hook as `COOLIFY_DEV_DEPLOY_WEBHOOK` and a Coolify
deploy-only API token as `COOLIFY_DEV_API_TOKEN`. Select **Redeploy the dev
application in Coolify after publishing**. Check Coolify's deployment log
after it accepts the request.
[Coolify deploy webhooks](https://coolify.io/docs/core/automation/deploy-webhooks).

The workflow waits for [passing CI](development.md#deployment-images-need-passing-ci) on
the same commit and stops if CI failed.

### Coolify with the Docker Image type

`/compose.yaml` sets storage, limits and shutdown for you. Coolify's **Docker Image**
type knows none of this, so prefer Docker Compose. If you use the image type, set these
yourself:

| Coolify setting | Value | Without it |
| --- | --- | --- |
| **Persistent Storage** | A volume at `/app/data` and another at `/app/cache` | Each deployment deletes unfinished uploads, Telegram sessions and the cache |
| **Consistent Container Names** | On | Coolify starts the new container while the old one still uses the drive. The new one cannot start, so the deployment can fail |
| **Stop grace period** | `90` seconds | A forced stop makes the next start wait about a minute longer |
| **Resource limits → Memory** | Empty, or a limit such as `2g` | Nothing: TGDrive sizes itself for the server or the limit |
| **Custom Docker options** | `--init --pids-limit 2048 --oom-score-adj 500 --cap-drop ALL --security-opt no-new-privileges:true` | Less protection |
| Variable | `TGDRIVE_PROXY_HOSTS=coolify-proxy` | All visitors share one login limit |
| Variable | `TGDRIVE_AUTO_SECRETS=true` | You must set `SESSION_SECRET` yourself |

Finish active transfers before you add the volumes, because they start empty.

### Docker Compose on a server

Get the [Compose files](#get-the-source) on the server and prepare `.env` as above. Then
choose by the size of your server:

| Server | MongoDB | TGDrive |
| --- | --- | --- |
| 512 MB, 1 CPU | [Atlas](#mongodb-atlas) | [Ready-made image](#use-a-ready-made-image) |
| 1 GB, 1 CPU | [Atlas](#mongodb-atlas). The [same server](#mongodb-on-the-same-server) works too, but it is tight | [Ready-made image](#use-a-ready-made-image) |
| 4 GB, 2 CPU | [Same server](#mongodb-on-the-same-server) | Build from source, or a ready-made image |

You do not need to tune TGDrive for any of them.
[What each size can do](hosting.md#choose-a-server-size).

1. On a server with 1 GB or less, add 1 GB of swap space first:

   ~~~bash
   sudo fallocate -l 1G /swapfile
   sudo chmod 600 /swapfile
   sudo mkswap /swapfile
   sudo swapon /swapfile
   echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
   ~~~

2. Start TGDrive. For a build from source:

   ~~~bash
   docker compose -f compose.yaml -f compose.server.yaml -f compose.source.yaml up -d --build
   ~~~

   For a [ready-made image](#use-a-ready-made-image), leave out
   `-f compose.source.yaml` and `--build`. For
   [MongoDB on the same server](#mongodb-on-the-same-server), add
   `-f compose.mongodb.yaml` after the other files. Keep the same files in every later
   Compose command.
3. Put [HTTPS in front of TGDrive](#https-in-front-of-tgdrive).
4. At the public domain, complete [first login and backup](#5-open-your-drive).
   Container health alone does not verify DNS, TLS or file access.

#### Use a ready-made image

Building needs much more memory and disk space than running TGDrive. On a server with less
than 2 GB of memory the build can stop. For v2.3 testing, a finished image for x86-64 and
ARM64 is available. Add it to `.env`:

~~~dotenv
TGDRIVE_IMAGE=ghcr.io/techshreyash/tgdrive-deployment:dev
~~~

Then start it without `compose.source.yaml`:

~~~bash
docker compose -f compose.yaml -f compose.server.yaml up -d
~~~

Each `up -d` pulls the newest image under this tag. The image is built by hand, so it can
be older than `dev`. Without `TGDRIVE_IMAGE`, `compose.yaml` asks for the latest
release, which is not v2.3 yet.

#### HTTPS in front of TGDrive

TGDrive listens only on `127.0.0.1:8000` of the server. A reverse proxy on the same server
gives it a public HTTPS address. It must keep the `Host` header and send the visitor's
address and protocol.

1. Point the DNS name of your drive at the server and open ports 80 and 443.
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
   refuses upload chunks.

TGDrive trusts a proxy on the server itself without further settings. If you set
`FORWARDED_ALLOW_IPS` in `.env`, your value replaces that; remove the line to go back.

A proxy in a container needs a shared private network with `app:8000`. Put the address of
that container in `FORWARDED_ALLOW_IPS`. [More about public access](operations.md#https-and-private-configuration).

This setup keeps secure cookies on, publishes loopback only and restarts unless
stopped. Preserve project name/volumes and use the same `-f` arguments for
`stop`, `restart app` and `up -d`.

### Other hosting

Use Docker Compose, persistent storage and one worker per drive. Sleeping hosts,
replaced disks or short upload/request timeouts can interrupt transfers.

## Features and settings after setup

Start with [Using TGDrive](README.md#use-tgdrive) for uploads, sharing and bot imports.
[Configuration](configuration.md) covers cache, limits and timezone;
[deployment variables](reference.md#configuration) cover sessions, proxy trust and backups.

## Optional independent channel protection

Under **Backups → Backups and recovery → Set up backup channel**, add
a separate private channel and backup bot. Wait for **Backup confirmed**, then
download the updated recovery file and retain the original `ENCRYPTION_KEY`.
Follow
[backup-channel setup](backup-recovery.md#add-a-backup-channel)
for account separation, permissions and recovery limits. Both channels still
depend on Telegram.
