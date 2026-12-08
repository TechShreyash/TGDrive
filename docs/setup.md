# Set up TGDrive

[Docs home](README.md) · [New-user essentials](new-user-guide.md) · Next: [Using TGDrive](usage.md)

Choose [where to install](#choose-your-installation), then follow its path below.
For self-hosting or setup help, ask in the [support group](https://t.me/TechZBots_Support).

Docker Compose downloads a prebuilt TGDrive image with Python, the website
and preview and import tools. Published release images support Linux AMD64
and ARM64, including Docker Desktop running Linux containers. For a **new v2 drive**, use an empty
MongoDB database and a new private Telegram channel; v1 catalogs are not imported.
**Already running 2.0–2.2?** Don't start over: add `ENCRYPTION_KEY` and follow
[upgrade from 2.0–2.2](operations.md#upgrade-from-22-or-earlier).

<details>
<summary>Contents</summary>

- [Choose your installation](#choose-your-installation)
- [Before you start](#before-you-start)
  - [Get the Compose files](#get-the-source)
- [1. Prepare MongoDB](#1-prepare-mongodb)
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
  - [Docker Compose on a server](#docker-compose-on-a-server)
  - [Other hosting](#other-hosting)
- [Features and settings after setup](#features-and-settings-after-setup)
- [Optional independent channel protection](#optional-independent-channel-protection)

</details>

## Choose your installation

| Run it on | Follow this path |
| --- | --- |
| Your computer | Complete the prerequisites and steps 1–5 below. Docker must stay running. |
| A server managed by Coolify | Complete the prerequisites and steps 1–3, then [deploy with Coolify](#coolify) and [verify your drive](#5-open-your-drive). |
| A server with your own HTTPS proxy | Complete the prerequisites and steps 1–3, then use [server Compose](#docker-compose-on-a-server) and [verify your drive](#5-open-your-drive). |

A sleeping or stopped host cannot serve transfers, backups or share links. Use
a server for access while your computer is off.
[Compare hosting options](hosting.md#local-computer-or-server).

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

This guide describes **2.3**. Choose a published version from
[GitHub Releases](https://github.com/TechShreyash/TGDrive/releases) and use the
Compose files and setup guide from that tag. The
[v2.2.0 setup guide](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/setup.md)
covers its older backup-key model.

Download **Source code (zip)** or **Source code (tar.gz)** from the release
and extract it. With Git, clone the tag instead. Replace `vX.Y.Z` with the
tag you selected.

~~~bash
git clone --branch vX.Y.Z --depth 1 https://github.com/TechShreyash/TGDrive.git
cd TGDrive
~~~

Run the remaining commands from that checkout or the extracted TGDrive directory.
The default Compose configuration pulls the stable prebuilt image.

<details>
<summary>Pin an installation to a fixed release</summary>

Choose a published application version from the
[release list](https://github.com/TechShreyash/TGDrive/releases). In your private
`.env`, set `TGDRIVE_IMAGE=ghcr.io/techshreyash/tgdrive:X.Y.Z` using the published
image version. A registry digest pins the exact image bytes. Review the guide
for the chosen version before downgrading an existing drive.

</details>

## 1. Prepare MongoDB

MongoDB stores your file index and settings; Telegram stores file contents.
[MongoDB Atlas](https://www.mongodb.com/docs/atlas/tutorial/deploy-free-tier-cluster/)
is the simplest option. Self-hosted MongoDB must be a **[replica set](reference.md#terms-used-here)**, not a
standalone container. TGDrive's Compose files do not include MongoDB.

> [!NOTE]
> Catalog capacity depends on names, search tokens, file parts, indexes and saved
> work; there is no reliable files-per-tier ceiling. Keep the database near the
> TGDrive server to reduce network latency. Monitor the provider's storage,
> traffic and operation quotas before they fill. TGDrive's database-size reading
> is not Atlas's quota meter; see [Atlas limits and monitoring](https://www.mongodb.com/docs/atlas/reference/free-shared-limitations/).

1. Create an Atlas cluster in the **same cloud region as your TGDrive server**,
   and a **database user** with read/write access.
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
| `MONGODB_URI` | Your private Atlas/replica-set connection URI |
| `API_ID` / `API_HASH` | From Telegram's API page |
| `MAIN_BOT_TOKEN` | Your bot's token |
| `TELEGRAM_ADMIN_IDS` | Your numeric Telegram user ID, not `@username`; comma-separate multiple users. [Find your ID](#find-your-telegram-user-id) |
| `STORAGE_CHANNEL` | Your channel's negative numeric ID |
| `ADMIN_PASSWORD` | A unique web password: 12 characters minimum, 15+ recommended |
| `ENCRYPTION_KEY` | 64 hex characters from `openssl rand -hex 32`. [Save a copy off the server](#save-your-encryption-key) |

Keep `.env` private. Remove placeholder angle brackets, single-quote values
containing `$`, and do not shell-source the file. Leave `SESSION_SECRET` unset
for a new installation: TGDrive generates and preserves it. **Never replace an
existing drive's keys.**
[Optional settings and hashed passwords](reference.md#configuration).

<a name="save-your-encryption-key"></a>

> [!IMPORTANT]
> `ENCRYPTION_KEY` protects new encrypted uploads and current backups. Store it
> in a password manager outside the server. Losing it prevents opening the drive,
> its encrypted files and current backups. Never change it for an existing drive.
> [Encryption coverage](reference.md#stored-file-encryption) ·
> [Off-host recovery material](backup-recovery.md#save-off-host-recovery-material)

<a name="find-your-telegram-user-id"></a>

<details>
<summary>Find your numeric Telegram user ID</summary>

Before first startup:

1. Send `/start` privately to your new bot; it does not need to reply.
2. Open `https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getUpdates`, replacing the
   placeholder with your token.
3. Find your message in `result` and copy **`message.from.id`** into
   `TELEGRAM_ADMIN_IDS`. Use the sender's ID, not the bot/channel ID.

Keep this token-bearing URL and its response private. If `result` is empty,
send a fresh message and refresh; use a bot not already running elsewhere.
For multiple allowed users, repeat with each user and comma-separate their IDs.
Only listed users can send files to this bot.

</details>

## 4. Start locally

Run **one active installation and one worker per drive**. From the configured
project folder, on any supported system:

~~~bash
docker compose up -d
~~~

Compose checks the registry and downloads missing image layers. The first pull
needs internet access. The default image is `ghcr.io/techshreyash/tgdrive:latest`.

TGDrive initializes a new empty database or reopens an existing drive. Database
connection/authentication failures stop startup; correct access and try again.
Existing or incomplete state is preserved for explicit recovery.

Closing the terminal keeps TGDrive running, but Docker must stay on. Local
containers do not restart automatically by default.

| Later action | Command |
| --- | --- |
| Start the existing container | `docker compose start app` |
| Pull and apply an update | `docker compose up -d` |
| Stop | `docker compose stop` |
| Restart | `docker compose restart app` |
| Apply edited `.env` | `docker compose up -d app` |

Let Stop finish its graceful shutdown (up to 60 seconds). For automatic restart
after Docker starts, set `TGDRIVE_RESTART_POLICY=unless-stopped` and recreate.

> [!WARNING]
> Keep `.env`, both named volumes and the same Compose project name. Never use
> `docker compose down -v` or volume prune as a repair: they remove keys,
> unfinished uploads and recovery journals. Data lives in Docker volumes,
> not host `data/` and `cache/` folders.

### Build from the repository, dev or local edits

To build a tagged release, a development checkout or your local changes,
start Docker and run these commands from the extracted source or checkout with your
[configured .env](#3-configure-your-drive). The source override builds the
current working tree, including saved edits, into `tgdrive:local`. Docker
Buildx uses the repository's Dockerfile to package the backend and website.

~~~bash
docker compose -f compose.yaml -f compose.override.yaml -f compose.source.yaml up -d --build
docker compose -f compose.yaml -f compose.override.yaml -f compose.source.yaml ps
~~~

Repeat the build command after editing the code. Docker reuses eligible cached
layers and Compose recreates the `app` container when the image changes. If
startup fails, use the same files with `logs --tail=100 app`. Open the drive
and check the behavior you changed.

For a checkout on a server behind your own HTTPS proxy, use
`compose.server.yaml` in place of `compose.override.yaml` in both commands.
When updating an existing drive, keep its Compose project name, volumes, database,
Telegram channel and original `ENCRYPTION_KEY`. If you run a second instance
for testing, give it a separate project, port, database and Telegram channel.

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

1. Open [http://127.0.0.1:8000](http://127.0.0.1:8000) and sign in with your web password.
2. Open **Connections → Refresh** and check your bot.
3. Upload and download a small sample; stop/start TGDrive and confirm it still opens.
4. Under **Backups**, choose **Back Up Now**.
   Check **Last Confirmed Telegram Backup** and verify that the newest recovery file is actually
   pinned in Telegram. Fix pin permissions before relying on automatic discovery.
   Choose **Download backup** and keep the file outside Telegram with the
   [off-host recovery material](backup-recovery.md#save-off-host-recovery-material).
   [Recovery guide](backup-recovery.md#how-backups-work).

You're ready to [upload files](usage.md#upload-files-or-folders). Keep originals
until **Completed**; interrupted browser uploads may need them again.
Before large imports, review [upload and disk budgets](configuration.md#transfer-limits).
Review resource ceilings before heavy use on a shared host. Auto caps media-payload
disk cache at 10 GiB, retained RAM cache at 256 MiB and temporary staging at 16 GiB;
choose lower ceilings if needed. VM/WSL free-space readings can exceed physical
backing-disk headroom, so also check host free space. Optional
[backing probes](reference.md#deployment-variables-outside-application-settings)
add measured write guards; these are not atomic quotas. Ceilings do not cap
whole-process memory or all disk writes. [Resource scope](configuration.md#cap-tgdrive-with-docker-limits).

## Apply updates to an existing drive

Review the [upgrade and rollback steps](operations.md#upgrade-and-rollback).
Use `docker compose up -d` from the configured folder, or **Redeploy** in
Coolify. The same image tag picks up the latest published version. Keep the
database, Telegram channel, original `ENCRYPTION_KEY`, project and volumes.
For a local source build, [repeat the build command with the source override](#build-from-the-repository-dev-or-local-edits).
When moving from the old source-building setup, update the Compose file once.
Versions 2.0–2.2 also need the [backup-key upgrade](operations.md#upgrade-from-22-or-earlier).

## If setup stops

| Problem | First check |
| --- | --- |
| Docker command fails | Start Docker; check Linux user permissions |
| Database connection fails | URI password, Atlas IP allowlist, cluster availability |
| Bot cannot use the channel | Token, channel ID, private broadcast channel, auto-delete off, bot permissions |
| Existing drive is missing | Database name; **do not initialize a replacement** |
| Port already in use | Set a free `PORT` in `.env`, recreate and open that localhost port |
| Login disappears on reload | Local HTTP needs `COOKIE_SECURE=false`; hosted access needs HTTPS |
| Edited setting has no effect | Recreate; saved dashboard preferences override matching startup defaults |

More help: [Troubleshooting](operations.md#troubleshooting).

## Reinstall or move to another machine

[Reopen the existing drive](operations.md#reopen-after-losing-the-local-installation)
using the same MongoDB database. **Do not initialize it again.**

## Additional bots and Premium accounts

After setup, add bots through **Connections → Add storage bot**.
First add each bot as a channel administrator with **Post Messages** and
**Delete Messages** and **Edit Messages** in the same channel, including pin
permission for any account that publishes backups.
Paste the BotFather token and choose **Verify and Save**. TGDrive uses the
bot’s Telegram name and username and enables the connection when it is saved.
You can add accounts at any time. Finish pending transfers before removing or
replacing one.

Premium is optional. Use **Connections → Connect Premium account** to sign in,
or its advanced controls to import an authorized session. All accounts use the
same **2000 MiB** document cap and [automatic splitting](usage.md#files-above-2-gb).
Premium clients are preferred when available; extra accounts do not guarantee
more speed or bypass Telegram cooldowns. A live Premium speedup has not been measured.

## Hosting beyond your machine

Server deployments need HTTPS, persistent storage and the same MongoDB/Telegram
preparation above. For deployment choices, see [Self-hosting](hosting.md).

### Coolify

1. Create a public Git application from `https://github.com/TechShreyash/TGDrive`
   on **main**. Under **General → Build pipeline**, choose **Docker Compose**,
   **Base Directory** `/` and **Docker Compose Location** `/compose.yaml`.
2. Enter the [required variables](#3-configure-your-drive) in **Environment Variables**.
   Choose **Literal** for values containing `$`. Set `TGDRIVE_IMAGE` only to
   override the stable image.
3. Under **Domains**, add an HTTPS domain for **app**, including its internal
   port, such as `https://drive.example.com:8000`. Point DNS at the server.
4. Choose **Deploy**, confirm the container is healthy, then complete
   [first login and backup](#5-open-your-drive).

Use **Redeploy** to pull the newest image under your configured tag. Turn off
Git auto-deploy to update on your own schedule. Preserve the existing Coolify
application, variables and volumes when switching to the image-based Compose
file. Older installations using `/compose.prebuilt.yaml` can keep that path.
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

### Docker Compose on a server

Prepare `.env` as above. Name **both files explicitly** to avoid the laptop override:

~~~bash
docker compose -f compose.yaml -f compose.server.yaml up -d
~~~

1. Forward HTTPS to host `127.0.0.1:8000`, preserving Host and forwarding the
   scheme/client headers. A containerized proxy needs a shared private network
   with `app:8000`, or its documented host-access route.
2. Set `FORWARDED_ALLOW_IPS` to the proxy source addresses the app actually sees;
   do not use `*`. Follow [proxy setup](operations.md#https-and-private-configuration).
3. At the public domain, complete [first login and backup](#5-open-your-drive).
   Container health alone does not verify DNS, TLS or file access.

This setup keeps secure cookies on, publishes loopback only and restarts unless
stopped. Preserve project name/volumes and use the same `-f` arguments for
`stop`, `restart app` and `up -d`.

### Other hosting

Use Docker Compose, persistent storage and one worker per drive. Sleeping hosts,
replaced disks or short upload/request timeouts can interrupt transfers.

## Features and settings after setup

Start with [Using TGDrive](usage.md) for uploads, sharing and bot imports.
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
