# Install TGDrive on a server with Coolify

[Docs home](README.md) · [Install on your own computer](setup.md) · [Which server do I need?](hosting.md) · [Server without Coolify](setup-server.md)

**This is the way we recommend for a server.** Coolify is a free website on your own server that runs
programs for you. It starts TGDrive and its database, gets the HTTPS certificate, and later updates
TGDrive with one click. Follow the steps from top to bottom.

**You need:**

- a new Linux server with 2 cores, 4 GB of memory and 40 GB of disk. Coolify itself wants 2 GB of the memory.
  Ubuntu LTS is the easiest choice. **Your server is smaller?** Then [install without Coolify](setup-server.md).
- a domain name, for an address such as `drive.example.com`
- a Telegram account

**On this page**

- [1. Install Coolify](#1-install-coolify)
- [2. Point your address at the server](#2-point-your-address-at-the-server)
- [3. Create the bot and the channel](#3-create-the-bot-and-the-channel)
- [4. Create your key and passwords](#4-create-your-key-and-passwords)
- [5. Add TGDrive to Coolify](#5-add-tgdrive-to-coolify)
- [6. Fill in the settings](#6-fill-in-the-settings)
- [7. Add your address and deploy](#7-add-your-address-and-deploy)
- [8. Open and protect your drive](#8-open-and-protect-your-drive)
- [Update, change and stop](#update-change-and-stop)
- [If something does not work](#if-something-does-not-work)
- [Large WebDAV copies](#large-webdav-copies)
- [Only if something is different](#only-if-something-is-different)

## 1. Install Coolify

You have Coolify already? Go on with [step 2](#2-point-your-address-at-the-server).

1. On the website of your server provider, look for **Firewall** or **Security group**. If there is one, allow
   incoming TCP connections to the ports 22, 80, 443, 8000, 6001 and 6002.
2. Connect to your server with SSH and type [Coolify's install
   command](https://coolify.io/docs/get-started/installation). It also installs Docker:

   ~~~bash
   curl -fsSL https://cdn.coollabs.io/coolify/install.sh | sudo bash
   ~~~

3. **Open `http://<IP address of the server>:8000` at once and create your account.** The first person who
   opens this page owns your server. Choose a strong password.
4. Coolify asks where it should run your programs. Choose the server that it is installed on.

## 2. Point your address at the server

Where you bought your domain name, add a DNS record of the type **A**: a name such as `drive`, and the IP
address of your server. It can take some time until it works, so do this first.

## 3. Create the bot and the channel

Do [step 2 of the other guide](setup.md#2-prepare-telegram) and come back with four values: the bot token, the
API ID, the API hash and the channel ID.

## 4. Create your key and passwords

On the server, paste all lines at once:

~~~bash
for name in ENCRYPTION_KEY MONGODB_PASSWORD MONGODB_ROOT_PASSWORD; do
  echo "$name=$(openssl rand -hex 32)"
done
~~~

You see three lines. Keep them for step 6.

> [!IMPORTANT]
> **Now copy the line `ENCRYPTION_KEY=…` into a password manager, outside the server.** Without this key, your
> files and backups are lost for good, and it can never be changed.
> [Why this key matters so much](setup.md#save-your-encryption-key)

**Do you want an old drive back?** Use your **old** `ENCRYPTION_KEY`, and in step 6 the old values of the bot and
the channel.

## 5. Add TGDrive to Coolify

1. In Coolify, open **Projects**, choose or add a project, and choose **+ New Resource**.
2. Choose **Public Git Repository**, and your server if Coolify asks.
3. Paste `https://github.com/TechShreyash/TGDrive/tree/dev` and choose **Check Repository**. The end of this
   address chooses the branch **dev**. You can't type it in the **Branch** box.
4. Set these, then choose **Continue**:

   | Setting | Value |
   | --- | --- |
   | **Build pack** | **Docker Compose** |
   | **Base directory** | `/` |
   | **Compose file** | `/compose.coolify.yaml` |

This file starts TGDrive and MongoDB together. Nobody can reach the database from the internet.

> [!WARNING]
> **Does your drive exist already, with its database somewhere else?** Then take `/compose.yaml`.
> `/compose.coolify.yaml` starts a new, empty database.

## 6. Fill in the settings

Open **Environment Variables** and switch to **Developer View**. Replace the whole text with this one, and write
each value directly after the `=`:

~~~dotenv
TGDRIVE_IMAGE=ghcr.io/techshreyash/tgdrive-deployment:dev
API_ID=
API_HASH=
MAIN_BOT_TOKEN=
STORAGE_CHANNEL=
ADMIN_PASSWORD=
ENCRYPTION_KEY=
MONGODB_PASSWORD=
MONGODB_ROOT_PASSWORD=
~~~

- Leave the first line as it is. Without it, Coolify looks for the published release, which can't be downloaded
  yet.
- The next four are the values from [step 3](#3-create-the-bot-and-the-channel). The channel ID keeps its minus
  sign.
- `ADMIN_PASSWORD` is the password that opens your drive. Everybody can reach the sign-in page, so take 15 or
  more letters and digits that you use nowhere else.
- The last three are the lines from [step 4](#4-create-your-key-and-passwords). **Never change them later.**

Choose **Save changes** in the bar at the bottom of the page, or nothing is saved. Keep a copy of the whole text
outside the server too: with it you can [open the same drive on a new
server](operations.md#move-to-another-host).

## 7. Add your address and deploy

1. Open **Domains** and choose **Add domain**. Choose the service **app** and the protocol **https**, enter your
   address, such as `drive.example.com`, and set the port to `8000`. Save. Visitors do not type this port: it
   tells Coolify where TGDrive answers. Coolify may add the same address with `www.` in front: without a DNS
   record for it, remove that one.
2. Choose **Deploy** and wait until Coolify shows the application as healthy. The first time takes some minutes.

## 8. Open and protect your drive

> [!IMPORTANT]
> **Do you want an old drive back?** Upload nothing and make no backup. Sign in, then go to [Restore the
> drive](backup-recovery.md#restore-the-drive).

1. Open your address, such as `https://drive.example.com`, and log in with `ADMIN_PASSWORD`.
2. Upload a small file with **New → Upload Files**, or the **+** button on a phone. In **Transfers**, wait for
   **Completed**. Then open the file in **My Files**. If you see it, **your drive works.**
3. Choose your timezone in **Settings → Timezone**. It starts as India (Asia/Kolkata), and links expire by this
   clock.
4. [Make your first backup](setup.md#6-make-your-first-backup).
5. **Protect Coolify too:** who gets into it can read everything in your drive. Turn on two-factor
   authentication for your account. Then give Coolify [its own https
   address](https://coolify.io/docs/knowledge-base/dns-configuration), and close the ports 8000, 6001 and 6002 in
   the firewall.
6. [Check the rest of the protection](operations.md#protect-a-public-deployment), then read [things that surprise
   people](good-to-know.md).

## Update, change and stop

- **Install the newest version:** wait until **Transfers** shows no unfinished work,
  [make a backup](backup-recovery.md#make-a-backup-now), and choose **Redeploy**.
- **Change a setting:** change it in **Environment Variables**, then choose **Redeploy**. A restart is not enough.
- **Stop and start:** use the buttons **Stop** and **Deploy**.
- **Read the log:** open **Logs** and choose **app**.

During a redeploy, your drive is away for a short time, because two containers cannot use one drive. Visitors
see **TGDrive is starting** while the new container waits for the old one, up to 65 seconds. If Coolify deploys by
itself after each change on GitHub, turn off **Auto Deploy** to choose the time yourself.

> [!WARNING]
> **If you delete the application in Coolify, keep its volumes.** One of them is your database, and another holds
> [unfinished uploads](operations.md#what-is-saved-where).

## If something does not work

- **The deployment stops with `Set API_ID`,** or another name. This variable is empty. Fill it in and deploy again.
- **Coolify can't load the Compose file.** It needs a new version of Coolify, because the file includes two
  others. Update Coolify, and check that Docker Compose on the server is 2.25 or newer: `docker compose version`.
- **`mongodb` never becomes healthy.** Usually a MongoDB password changed after the first start, or [the processor
  is too old](setup-server.md#mongodb-on-the-same-server). For an old processor, [use
  Atlas](#the-database-is-in-atlas-or-somewhere-else).
- **The page does not open, or the certificate is wrong.** Does your address point to the right server, and are the
  ports 80 and 443 open? Is the port of the domain `8000`?
- **Cross-origin requests are not allowed,** or you are signed out after a reload. Open the `https://` address, not
  the `http://` one.

[More problems and answers](operations.md#troubleshooting)

<a id="large-webdav-copies-on-coolify"></a>

## Large WebDAV copies

Uploads in the browser need no change. But Coolify's proxy, Traefik, ends each request after 60
seconds, and a program such as rclone uploads a whole file in one request. To allow long uploads:

1. In Coolify, open **Servers**, choose your server and open **Proxy**. Under **Traefik
   configuration**, find the list named `command`.
2. Add this line to the list, with the same indentation as the others:

   ~~~yaml
   - '--entrypoints.https.transport.respondingTimeouts.readTimeout=0'
   ~~~

3. Save, then choose **Restart Proxy**. All websites on this server are away for a few seconds.

## Only if something is different

### The database is in Atlas or somewhere else

Use [MongoDB Atlas](setup-server.md#mongodb-atlas) if the processor of your server can't run MongoDB, or if you want
the database to survive the loss of the server. Follow the steps above, with two changes:

- In step 5, the **Docker Compose Location** is `/compose.yaml`.
- In step 6, leave out `MONGODB_PASSWORD` and `MONGODB_ROOT_PASSWORD`, and add the line `MONGODB_URI=` with the
  address of your database. If it contains a `$`, open the variable in the normal view and turn on **Literal**.

**The database runs in Coolify too, but as another resource?** Then turn on **Connect to predefined network** under
**Advanced → Docker compose** for both, TGDrive and the database. Otherwise they can't see each other. In
`MONGODB_URI`, use the container name that Coolify shows for the database. It must be a [replica
set](reference.md#terms-used-here).

### You use TGDrive in Coolify already

Keep your application, its Compose file, variables and volumes: **Redeploy** is all you need. Do not switch to
`/compose.coolify.yaml`, because it starts a new, empty database. `/compose.prebuilt.yaml` still works.

<a id="coolify-with-the-docker-image-type"></a>

### Coolify with the Docker Image type

Prefer Compose: it sets storage, limits and shutdown for you. With the type **Docker Image**, set
these yourself. Finish all transfers before you add the volumes, because they start empty.

| Coolify setting | Value | Without it |
| --- | --- | --- |
| **Persistent Storage** | A volume at `/app/data` and another at `/app/cache` | Each deployment deletes unfinished uploads and Telegram sessions |
| **Consistent Container Names** | On | Two containers fight for the drive, and the deployment can fail |
| **Stop grace period** | `90` seconds | The next start can wait up to a minute longer |
| **Resource limits → Memory** | Empty, or a limit such as `2g` | Nothing: TGDrive adapts to the server or the limit |
| **Custom Docker options** | `--init --pids-limit 2048 --oom-score-adj 500 --cap-drop ALL --security-opt no-new-privileges:true` | Less protection |
| Variable | `TGDRIVE_PROXY_HOSTS=coolify-proxy` | All visitors share one login limit |
