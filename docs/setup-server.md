# Install TGDrive on a server

[Docs home](README.md) · [Install on your own computer](setup.md) · [Which server do I need?](hosting.md)

With a server, your drive is open all day, from every device, and you can send links to other
people. Follow the steps from top to bottom.

**You need:** a Linux server that you can reach with a terminal (SSH), a domain name such as
`drive.example.com`, and a Telegram account. 1 GB of memory is enough for one person.
[Choose a server size](hosting.md#choose-a-server-size)

**On this page**

- [1. Choose where the database runs](#1-choose-where-the-database-runs)
- [2. Prepare the server](#2-prepare-the-server)
- [3. Create the bot and the channel](#3-create-the-bot-and-the-channel)
- [4. Fill in the settings](#4-fill-in-the-settings)
- [5. Start it](#5-start-it)
- [6. Give your drive an HTTPS address](#6-give-your-drive-an-https-address)
- [7. Open and protect your drive](#7-open-and-protect-your-drive)
- [Stop, start and update on a server](#stop-start-and-update-on-a-server)
- [If you cannot sign in](#if-you-cannot-sign-in)
- [Only if you use Coolify](#only-if-you-use-coolify)
- [Only if something is different](#only-if-something-is-different)

## 1. Choose where the database runs

TGDrive keeps the names, folders and settings of your files in a database, MongoDB. Look at the
memory of your server:

- **2 GB or more:** let MongoDB run [on the same server](#mongodb-on-the-same-server). This is the
  fastest, and there is nothing to prepare. Go on with [step 2](#2-prepare-the-server).
- **1 GB or less:** use a free database [at MongoDB Atlas](#mongodb-atlas). With 1 GB, the same
  server works too, but it is tight.

You don't know? Type `free -h` on the server and look at **total**. Atlas has one more advantage: if your
server breaks, the names and folders are complete. With MongoDB on the same server, they come back from the
automatic backup in Telegram, which can miss about the last 15 minutes.

### MongoDB on the same server

You only add a few lines in [step 4](#4-fill-in-the-settings). Nobody can reach this database from
the internet.

- **Use it only for a new drive.** The new database is empty. If your drive is in another MongoDB,
  such as Atlas, keep using that one, or
  [move its data](backup-recovery.md#restore-after-losing-mongodb).
- **Does the server break? Then your drive comes back from Telegram.** TGDrive saves a copy of this database
  there by itself: about 10 minutes after your last change, or about every 15 minutes while you change things
  all the time. Very large drives are [saved less often](backup-recovery.md#how-backups-work). What you did
  after the last copy is lost. For [the way back](backup-recovery.md#restore-after-losing-mongodb) you need your
  `ENCRYPTION_KEY`: [keep it and `.env` outside the server](backup-recovery.md#what-to-save-outside-your-server).
- **`docker compose down -v` deletes this database.** Use `docker compose stop` to stop TGDrive.
- **Never change its two passwords on this server.** MongoDB keeps the ones from its first start.
  On a new server with an empty database you can use new ones.
- **Some cheap servers and the Raspberry Pi 4 can't run it.** MongoDB 8 needs an x86-64 processor
  with AVX, or ARMv8.2-A or newer. Without that, it stops at once. Use Atlas there. On an x86-64 server,
  `grep -c avx /proc/cpuinfo` shows `0` if AVX is missing.
- **To update MongoDB,** run `docker compose pull mongodb` and then `docker compose up -d`.

### MongoDB Atlas

Atlas is a website that runs a MongoDB database for you. The smallest size is free.

1. Make an account and [create a free
   cluster](https://www.mongodb.com/docs/atlas/tutorial/deploy-free-tier-cluster/). A cluster is what Atlas
   calls your database server. Choose the region, the place in the world, that is closest to your server: [a distant database makes every click
   slow](performance-tuning.md#database-distance).
2. In **Database Access**, create a **database user** with the right to read and write to any database. This is not your Atlas
   account. Give it a password of letters and digits
   only. [Other signs must be encoded](https://www.mongodb.com/docs/manual/reference/connection-string/).
3. In **Network Access**, allow the public IP address of your server. It is the address that you use
   for SSH, and your provider shows it. Do not allow every address.
   If the address changes later, update it here.
4. Open **Connect → Drivers** and copy the address. It begins with `mongodb+srv://` and contains
   `<db_password>`. Put the password of the database user there, and remove the signs `<` and `>` too. You need it in [step 4](#4-fill-in-the-settings).

A free cluster has little space. Watch its limits in Atlas, because the size that TGDrive
shows is not what Atlas counts.
[Atlas limits](https://www.mongodb.com/docs/atlas/reference/free-shared-limitations/)

## 2. Prepare the server

Connect to your server with SSH, and type all commands there.

1. **Install Docker** with the guide for [Ubuntu](https://docs.docker.com/engine/install/ubuntu/#install-using-the-repository),
   [Debian](https://docs.docker.com/engine/install/debian/#install-using-the-repository) or [another
   Linux](https://docs.docker.com/engine/install/). Of the ways that it shows, take the one with the
   `apt` repository. Then allow your user to use Docker, close SSH and connect again:

   ~~~bash
   sudo usermod -aG docker $USER
   ~~~

   Now `docker compose version` must work and say **2.24 or newer**.
2. **Only with 1 GB of memory or less,** add 1 GB of swap space. That is disk space that helps out
   when the memory is full:

   ~~~bash
   sudo fallocate -l 1G /swapfile
   sudo chmod 600 /swapfile
   sudo mkswap /swapfile
   sudo swapon /swapfile
   echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
   ~~~

3. **Download TGDrive** and go into its folder. Type all later commands there. After a new SSH
   connection, type `cd TGDrive-dev` first:

   ~~~bash
   curl -fL -o tgdrive.tar.gz https://github.com/TechShreyash/TGDrive/archive/refs/heads/dev.tar.gz
   tar -xzf tgdrive.tar.gz
   cd TGDrive-dev
   ~~~

## 3. Create the bot and the channel

This is the same as on a computer. Do [step 2 of the other guide](setup.md#2-prepare-telegram) and
come back with four values: the bot token, the API ID, the API hash and the channel ID.

## 4. Fill in the settings

1. Create the settings file and open it:

   ~~~bash
   touch .env
   chmod 600 .env
   nano .env
   ~~~

2. Paste one of these two texts. In most terminals, you paste with a right-click or **Ctrl+Shift+V**.

   **With MongoDB on the same server:**

   ~~~dotenv
   COMPOSE_PATH_SEPARATOR=,
   COMPOSE_FILE=compose.yaml,compose.server.yaml,compose.mongodb.yaml
   TGDRIVE_IMAGE=ghcr.io/techshreyash/tgdrive-deployment:dev
   MONGODB_URI=mongodb://set-by-compose.mongodb.yaml

   API_ID=
   API_HASH=
   MAIN_BOT_TOKEN=
   STORAGE_CHANNEL=
   ADMIN_PASSWORD=
   ~~~

   **With Atlas:**

   ~~~dotenv
   COMPOSE_PATH_SEPARATOR=,
   COMPOSE_FILE=compose.yaml,compose.server.yaml
   TGDRIVE_IMAGE=ghcr.io/techshreyash/tgdrive-deployment:dev
   MONGODB_URI=

   API_ID=
   API_HASH=
   MAIN_BOT_TOKEN=
   STORAGE_CHANNEL=
   ADMIN_PASSWORD=
   ~~~

3. Fill it in. Write each value directly after the `=`, without spaces or quotes.

   - **With Atlas,** `MONGODB_URI` gets the address from [step 1](#mongodb-atlas).
   - Leave the other lines above `API_ID` as they are.
   - `ADMIN_PASSWORD` is the password that opens your drive. Everybody can reach the sign-in page,
     so take 15 or more letters and digits that you use nowhere else.
   - **Do you want an old drive back?** Take the old values, and add the line `ENCRYPTION_KEY=` with your
     **old** key.

4. Press **Ctrl+O**, **Enter** and **Ctrl+X** to save and close.
5. Let the server invent the encryption key and two passwords for MongoDB. These commands add them at the end of
   the file and then show the whole file. Values that are there already stay as they are. Atlas does not need the two
   passwords; they do no harm.

   ~~~bash
   echo >> .env
   for name in ENCRYPTION_KEY MONGODB_PASSWORD MONGODB_ROOT_PASSWORD; do
     grep -q "^$name=." .env || echo "$name=$(openssl rand -hex 32)" >> .env
   done
   cat .env
   ~~~

> [!IMPORTANT]
> **Now copy the line `ENCRYPTION_KEY=…` into a password manager, outside the server.** Without
> this key, your files and backups are lost for good, and it can never be changed.
> [Why this key matters so much](setup.md#save-your-encryption-key)
>
> Save a copy of the whole `.env` too: `cat .env` shows it, so that you can copy it. With it you can [open
> the same drive on a new server](operations.md#move-to-another-host). Keep it apart from the backup files
> that you download later.

<a id="docker-compose-on-a-server"></a>

## 5. Start it

~~~bash
docker compose up -d
docker compose ps
~~~

You should see `app`, and `mongodb` if it runs here, and each should say **healthy** in the column
**STATUS**. If it says **starting**, wait a minute and type the second command again.

Is `app` missing, or does it restart again and again? `docker compose logs --tail=100 app` shows why. With Atlas, it
is usually the password in the address, or the IP address in **Network Access**. For other reasons, see [If setup
stops](setup.md#if-setup-stops).

<a name="use-a-ready-made-image"></a>

### Use a ready-made image

The line `TGDRIVE_IMAGE` in `.env` makes Docker download a finished TGDrive v2.3, for x86-64 and
ARM64. Building it needs much more memory than running it, and can stop with `Killed` on a server
with less than 2 GB.

- **Keep this line.** Without it Docker looks for the published release, which can't be downloaded yet (`denied`).
- Each `docker compose up -d` installs the newest finished image. The very latest changes can be
  missing from it for some days.
- **On your own computer,** add the same line to `.env` and take `compose.source.yaml,` out of the
  line `COMPOSE_FILE`. Then type `docker compose up -d`.
- **To build on the server instead,** add `compose.source.yaml` to the line `COMPOSE_FILE` after
  `compose.server.yaml`, with a comma.

<a id="https-in-front-of-tgdrive"></a>

## 6. Give your drive an HTTPS address

TGDrive now runs, but only this server can reach it. A **reverse proxy** is a program that receives
visitors at your public `https://` address and passes them on to TGDrive. Caddy is the easiest one:
it also gets the certificate by itself.

1. Where you bought your domain name, add a DNS record of the type **A**: a name such as `drive`,
   and the IP address of your server. Does the name still point to an old server? Change its record.
2. Let visitors through the firewall, a filter that blocks connections. They come in through two numbered
   doors, the ports **80** and **443**. Leave port 8000 closed.

   - On the website of your provider, look for **Firewall** or **Security group**. If there is one, allow
     incoming TCP connections to 80 and 443.
   - On the server, type `sudo ufw status`. If it says **active**, type `sudo ufw allow 80,443/tcp`. If it
     says **inactive**, or the command does not exist, you have nothing to do. Do not turn it on now: you could
     lock yourself out of SSH.

3. [Install Caddy](https://caddyserver.com/docs/install#debian-ubuntu-raspbian) with the commands of its
   guide. Copy the text below into a text editor on your computer, put your own
   name in place of `drive.example.com`, and paste the result into the terminal. It replaces Caddy's example
   settings:

   ~~~bash
   sudo tee /etc/caddy/Caddyfile <<'END'
   drive.example.com {
       reverse_proxy 127.0.0.1:8000
   }
   END
   sudo systemctl reload caddy
   ~~~

   The last command shows nothing if all is well.
4. Open your address in a browser, also on your phone. You should see the sign-in page. A new DNS record can
   take some time: if the page does not open, wait and try again.

**You use Caddy already for other websites?** Add the three lines with your name to your Caddyfile instead of
replacing it.

**You use nginx already?** Put this into the `server` block of your name, the one with `listen 443 ssl`. Without
it, nginx refuses uploads over 1 MB, and TGDrive refuses the sign-in:

~~~nginx
client_max_body_size 0;

location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_request_buffering off;
    proxy_buffering off;
    proxy_read_timeout 1h;
}
~~~

`sudo nginx -t` checks the file, and `sudo systemctl reload nginx` uses it.

**Your proxy runs in a container?** Put it into a private Docker network with TGDrive, send requests
to `app:8000`, and write the proxy's IP address into `.env` as `FORWARDED_ALLOW_IPS`. A proxy on the
server itself needs no more settings.

## 7. Open and protect your drive

> [!IMPORTANT]
> **Do you want an old drive back?** Upload nothing and make no backup. Sign in, then go to [Restore the
> drive](backup-recovery.md#restore-the-drive).

1. Open your address, such as `https://drive.example.com`, and log in with `ADMIN_PASSWORD`.
2. Upload a small file with **New → Upload Files**, or the **+** button on a phone. In **Transfers**, wait for
   **Completed**. Then open the file in **My Files**. If you see it, **your drive works.**
3. Choose your timezone in **Settings → Timezone**. It starts as India (Asia/Kolkata), and links expire by this
   clock.
4. [Make your first backup](setup.md#6-make-your-first-backup). Do this with Atlas too.
5. [Check that your server is well protected](operations.md#protect-a-public-deployment), then read [things that
   surprise people](good-to-know.md).

## Stop, start and update on a server

Type these commands in the folder `TGDrive-dev`. TGDrive starts again by itself after a reboot of the server.

- **Stop:** `docker compose stop`
- **Start again:** `docker compose start`
- **Change a setting:** open the file with `nano .env` and save it, then type `docker compose up -d`. A restart does
  not read the file again.
- **Install the newest version:** follow [Apply updates](setup.md#apply-updates-to-an-existing-drive) with the
  commands for Linux.
- **With Atlas:** if TGDrive was off for a long time, Atlas can pause a free cluster.
  [Resume it](https://www.mongodb.com/docs/atlas/pause-terminate-cluster/) there. Nothing is lost.

> [!WARNING]
> **Never type `docker compose down -v`.** It deletes [unfinished uploads](operations.md#what-is-saved-where) and,
> if MongoDB runs on this server, your database.

## If you cannot sign in

- **The page does not open.** Does `docker compose ps` say **healthy**? Does your name point to the
  right IP address, and are the ports 80 and 443 open? `sudo journalctl -u caddy --since today` shows
  problems with the certificate.
- **Cross-origin requests are not allowed.** Your proxy must send `Host` and `X-Forwarded-Proto`. If
  it runs in a container or on another server, [TGDrive must trust its
  address](#6-give-your-drive-an-https-address).
- **You are signed out after a reload.** You opened an `http://` address. A server needs
  `https://`. [Can TGDrive run over HTTP?](operations.md#can-tgdrive-run-over-http)
- **The log says that TGDrive can't connect to the database.** With Atlas, check the password in the
  address, the IP address in **Network Access**, and whether the cluster runs.

## Only if you use Coolify

Coolify is a website on your own server that installs programs for you. If you don't have it, skip
this part.

### Coolify

Prepare [the bot and the channel](setup.md#2-prepare-telegram) and [a database](#mongodb-atlas) first.
For MongoDB on the same server, see [below](#mongodb-in-coolify).

1. Create a public Git application from `https://github.com/TechShreyash/TGDrive` on the
   branch **dev**. Under **General → Build pipeline**, choose **Docker Compose**, with
   **Base Directory** `/` and **Docker Compose Location** `/compose.yaml`.
2. In **Environment Variables**, enter these. Choose **Literal** for values with `$`:

   ~~~dotenv
   TGDRIVE_IMAGE=ghcr.io/techshreyash/tgdrive-deployment:dev
   MONGODB_URI=
   API_ID=
   API_HASH=
   MAIN_BOT_TOKEN=
   STORAGE_CHANNEL=
   ADMIN_PASSWORD=
   ENCRYPTION_KEY=
   ~~~

   [What each value means](#4-fill-in-the-settings). **Save the `ENCRYPTION_KEY` outside the
   server.**
3. Under **Domains**, add an HTTPS address for **app** with the port 8000, such as
   `https://drive.example.com:8000`. Point its DNS name at the server.
4. Choose **Deploy**. When the container is healthy, [open your drive](#7-open-and-protect-your-drive).

**Redeploy** installs the newest image. Your website is away for a short time, because two
containers cannot use one drive: visitors see **TGDrive is starting** while the new
container waits for the old one, up to 65 seconds. Turn off Git auto-deploy to choose the
time yourself. When you switch an old installation to this Compose file, keep the same
application, variables and volumes. `/compose.prebuilt.yaml` still works.

### MongoDB in Coolify

Create a separate **Docker Compose** resource on the same server. Paste the `mongodb` service and
its two volumes from [`compose.mongodb.yaml`](../compose.mongodb.yaml), and set `MONGODB_PASSWORD`
and `MONGODB_ROOT_PASSWORD` as variables. Turn on **Connect To Predefined Network** and deploy. Then
use this address in TGDrive, with the container name that Coolify shows for the database:

~~~dotenv
MONGODB_URI=mongodb://tgdrive:<MONGODB_PASSWORD>@<container-name>:27017/tgdrive?directConnection=true
~~~

[What to know about this database](#mongodb-on-the-same-server)

### Large WebDAV copies on Coolify

Uploads in the browser need no change. But Coolify's proxy, Traefik, ends each request after 60
seconds, and a program such as rclone uploads a whole file in one request. To allow long uploads:

1. In Coolify, open **Servers**, choose your server and open **Proxy**. Under **Traefik
   configuration**, find the list named `command`.
2. Add this line to the list, with the same indentation as the others:

   ~~~yaml
   - '--entrypoints.https.transport.respondingTimeouts.readTimeout=0'
   ~~~

3. Save, then choose **Restart Proxy**. All websites on this server are away for a few seconds.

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

## Only if something is different

- **You installed TGDrive earlier, with `-f` files in each command.** That still works. Use the same
  files in every `up` command; `docker compose ls` shows them. Or write them into `.env` once, as in
  [step 4](#4-fill-in-the-settings), and leave them out from then on.
- **You run your own MongoDB already.** It must be a
  [replica set](reference.md#terms-used-here), the mode of MongoDB that TGDrive needs to save
  several changes safely together. Its container needs `--ulimit nofile=64000:64000`, or it can
  stop.
- **Another platform than Docker or Coolify.** It needs Docker Compose, a disk that stays, and one
  running copy of TGDrive. Hosts that sleep or cut long requests interrupt uploads.
- **You changed the code.** [Run your own build](development.md#run-your-own-build).
