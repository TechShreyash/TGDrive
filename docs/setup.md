# Install TGDrive on your computer

[Docs home](README.md) · [Install on a server](setup-coolify.md) · [How TGDrive works](new-user-guide.md)

Follow the six steps from top to bottom. At the end, your own drive runs on this computer and
your first file is in it. You need a Telegram account and nothing else: no domain name, no
database account, and no knowledge of Docker.

**Do you want to open the drive from your phone, or send links to other people?** This way can't
do that. You need a server and a domain name: [Install TGDrive on a server](setup-coolify.md).

**On this page**

- [1. Install Docker and get TGDrive](#1-install-docker-and-get-tgdrive)
- [2. Prepare Telegram](#2-prepare-telegram)
- [3. Fill in your settings](#3-fill-in-your-settings)
- [4. Start TGDrive](#4-start-tgdrive)
- [5. Open your drive](#5-open-your-drive)
- [6. Make your first backup](#6-make-your-first-backup)
- [Stop, start and update](#stop-start-and-update)
- [If setup stops](#if-setup-stops)
- [Additional bots and Premium accounts](#additional-bots-and-premium-accounts)
- [Only if you need another way](#only-if-you-need-another-way)

<a name="choose-your-installation"></a>

This guide installs v2.3, which works but is not officially released yet. The newest release is v2.2.0, with
[its own guide](https://github.com/TechShreyash/TGDrive/blob/v2.2.0/docs/setup.md). You have no drive yet? Then
stay here.
Stuck? [Ask in the Telegram group](https://t.me/TechZBots_Support).

<a id="before-you-start"></a>
<a id="get-the-compose-files"></a>
<a id="get-the-source"></a>

## 1. Install Docker and get TGDrive

Docker is a free program that runs TGDrive and its database for you.

1. Install Docker and start it:

   - **Windows:** [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/).
     Keep what the installer suggests: WSL 2 is a part of Windows that runs Linux programs. You may have
     to restart the computer. Then open **Docker Desktop** from the Start menu. You can skip its sign-in.
   - **macOS:** [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/).
     Open it once from **Applications**. You can skip its sign-in.
   - **Linux:** [Docker Engine](https://docs.docker.com/engine/install/). Then follow Docker's
     [steps after the installation](https://docs.docker.com/engine/install/linux-postinstall/),
     so that you can use it without `sudo`.

2. Open a terminal. On Windows, open **PowerShell** from the Start menu. On macOS, open
   **Terminal**.
3. Check that Docker works:

   ~~~bash
   docker compose version
   docker info
   ~~~

   You should see a version, which must be **2.24 or newer**, and then a long list about
   Docker. An error at the second command usually means that Docker is not running: open Docker Desktop
   and wait until it says that it runs. If it does not start, follow [Docker's help
   pages](https://docs.docker.com/desktop/troubleshoot-and-support/troubleshoot/).

4. Download TGDrive and go into its folder.

   **Windows PowerShell:**

   ~~~powershell
   curl.exe -fL -o tgdrive.tar.gz https://github.com/TechShreyash/TGDrive/archive/refs/heads/dev.tar.gz
   tar.exe -xzf tgdrive.tar.gz
   cd TGDrive-dev
   ~~~

   **macOS or Linux:**

   ~~~bash
   curl -fL -o tgdrive.tar.gz https://github.com/TechShreyash/TGDrive/archive/refs/heads/dev.tar.gz
   tar -xzf tgdrive.tar.gz
   cd TGDrive-dev
   ~~~

   Your terminal now shows `TGDrive-dev` in front of the cursor. **Type all later commands in
   this folder.** If you close the terminal, open a new one and type `cd TGDrive-dev` first.

## 2. Prepare Telegram

You collect four values here. Write them down, because step 3 asks for them.

1. **Bot token.** A bot is a Telegram account for programs. TGDrive uses one to store your
   files. Open [BotFather](https://t.me/BotFather) in Telegram, send `/newbot` and answer its
   two questions. It sends you a token such as `123456789:AAH…`.
2. **API ID and API hash.** Open [my.telegram.org/apps](https://my.telegram.org/apps) and sign
   in with your phone number. The code comes as a Telegram message. If the page asks for an
   application, enter any title and short name. Then copy **api_id** and **api_hash**.
3. **A private channel.** In Telegram, create a new **channel**, not a group, and choose
   **Private**. Use it only for TGDrive, and leave auto-delete off.
4. **Let the bot in.** Open the channel's settings, choose **Administrators**, add your bot by
   its user name and turn on these three rights:

   - **Post Messages** and **Delete Messages.** Without them, TGDrive does not use the bot.
   - **Edit Messages.** Without it, uploads work, but TGDrive can't pin its backups and won't
     find them when you need them.

5. **Channel ID.** Write any message in the channel. Right-click it, or tap it on a phone, choose
   **Copy Message Link** and paste the link somewhere. Take the number after `/c/` and put
   `-100` in front of it. Example: `https://t.me/c/1234567890/1` gives `-1001234567890`.

> [!IMPORTANT]
> From now on, leave the channel alone. **The messages in it are your files.** Do not delete or
> edit them, do not clear the history, do not change pinned messages, and add no other bots
> except those of this drive. A backup cannot bring back a deleted message.

**You install on a server?** Go back to [step 4 with Coolify](setup-coolify.md#4-create-your-key-and-passwords), or
[step 4 without Coolify](setup-server.md#4-fill-in-the-settings), now. What follows is for your own computer.

<a id="3-configure-your-drive"></a>

## 3. Fill in your settings

TGDrive reads its settings from a small text file with the name `.env`.

1. Create the file and open it in an editor.

   **Windows PowerShell:**

   ~~~powershell
   New-Item .env
   notepad .env
   ~~~

   **macOS or Linux:**

   ~~~bash
   touch .env
   chmod 600 .env
   nano .env
   ~~~

2. Paste this text into the editor:

   ~~~dotenv
   COMPOSE_PATH_SEPARATOR=,
   COMPOSE_FILE=compose.yaml,compose.override.yaml,compose.source.yaml,compose.mongodb.yaml
   TGDRIVE_RESTART_POLICY=no
   MONGODB_URI=mongodb://set-by-compose.mongodb.yaml

   API_ID=
   API_HASH=
   MAIN_BOT_TOKEN=
   STORAGE_CHANNEL=
   ADMIN_PASSWORD=
   ~~~

3. Fill it in. Write each value directly after the `=`, without spaces or quotes.

   - Leave the **first four lines** as they are. They say which parts Docker starts, and when.
   - `API_ID`, `API_HASH`, `MAIN_BOT_TOKEN` and `STORAGE_CHANNEL` are the values from
     [step 2](#2-prepare-telegram). The channel ID keeps its minus sign.
   - `ADMIN_PASSWORD` is the password that opens your drive. Invent one with at least 12
     letters and digits, better 15 or more. Use no other signs: some, such as `$`, have a special
     meaning here.
   - **Do you want an old drive back?** Take the old values, and add the line `ENCRYPTION_KEY=` with your
     **old** key.

4. Save and close the editor. In Notepad, press **Ctrl+S**. In nano, press **Ctrl+O**,
   **Enter** and **Ctrl+X**.
5. Let the computer invent three more secrets. These commands add them at the end of the file and then show
   the whole file. Values that are there already stay as they are. Paste all lines at once.

   **Windows PowerShell:** press **Enter** twice at the end.

   ~~~powershell
   Add-Content .env ""
   foreach ($name in "ENCRYPTION_KEY", "MONGODB_PASSWORD", "MONGODB_ROOT_PASSWORD") {
       if (-not (Select-String -Quiet "^$name=." .env)) {
           $bytes = New-Object byte[] 32
           [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
           Add-Content .env ("$name=" + (($bytes | ForEach-Object { $_.ToString("x2") }) -join ""))
       }
   }
   Get-Content .env
   ~~~

   **macOS or Linux:**

   ~~~bash
   echo >> .env
   for name in ENCRYPTION_KEY MONGODB_PASSWORD MONGODB_ROOT_PASSWORD; do
     grep -q "^$name=." .env || echo "$name=$(openssl rand -hex 32)" >> .env
   done
   cat .env
   ~~~

   You should see your values, and below them `ENCRYPTION_KEY`, `MONGODB_PASSWORD` and
   `MONGODB_ROOT_PASSWORD`, each with 64 letters and digits.

<a name="save-your-encryption-key"></a>

### Save your encryption key now

> [!IMPORTANT]
> **Stop here. Copy the line `ENCRYPTION_KEY=…` into a password manager, an app that keeps your
> passwords, or to another safe place that is not this computer.** Go on only when that is done.
>
> - The key locks your files in Telegram and your backups. **If you lose it, all of them are
>   gone for good.** Nobody can recover it.
> - It can never be changed. After a reinstall, on a new computer and for a restore, you need
>   exactly this key.
> - Keep it private. Somebody with the key and access to your channel can read your files.

Never change the two MongoDB passwords either: the database keeps the ones from its first start.

<details>
<summary>I did not save the key, but my drive still runs</summary>

It is in the file `.env` in the TGDrive folder. In Coolify, it is in the variables of the
application. Copy it now.

</details>

<a name="if-somebody-saw-your-key"></a>

[What to do if somebody saw your key](operations.md#if-somebody-saw-your-encryption-key) ·
[What exactly is encrypted](reference.md#stored-file-encryption)

<a id="4-start-locally"></a>

## 4. Start TGDrive

~~~bash
docker compose up -d --build
~~~

**This first start is the slow part.** Docker downloads what it needs and builds TGDrive. How
long that takes depends on your computer and your internet connection. As long as new lines
appear, all is well. Later starts are much faster.

When you can type again, look at the result:

~~~bash
docker compose ps
~~~

You should see two lines, with `app` and `mongodb` in the column **SERVICE**, and both should say **healthy** in the column
**STATUS**. If one says **starting**, wait a minute and type the command again. If `app` is
missing, go to [If setup stops](#if-setup-stops).

## 5. Open your drive

> [!IMPORTANT]
> **Do you want an old drive back?** Upload nothing. Sign in, then go to [Restore the
> drive](backup-recovery.md#restore-the-drive).

1. Open [http://127.0.0.1:8000](http://127.0.0.1:8000) in your browser. The address works only
   on this computer. Log in with your `ADMIN_PASSWORD`.
2. In **My Files**, choose **New → Upload Files** and pick a small file.

   ![The New menu with Upload Files at the top](assets/guides/upload-menu.jpg)

3. Open **Transfers** and wait until the file says **Completed**. It is now in your Telegram
   channel. If it fails, the line says why.
4. Go back to **My Files**, open the file and choose **Download**. If you get your file back,
   **your drive works.**
5. Open **Settings → Timezone** and choose yours. It starts as India (Asia/Kolkata), and links
   expire by this clock.

## 6. Make your first backup

The database knows the names and folders of your files. If you lose it, you need a backup to get them
back.

1. Open **Backups** in the sidebar, under **Tools and settings** (on a phone, tap **More** first), and choose **Back Up Now**.
2. Wait until **Last Confirmed Telegram Backup** shows today's date. TGDrive keeps this backup
   in your channel, and makes new ones by itself from now on.
3. Under **Backups and recovery**, choose **Download backup**. Save the file on another device
   or in another cloud, but not next to your key.

**On a server?** Go back to [step 8 with Coolify](setup-coolify.md#8-open-and-protect-your-drive), or [step 7 without
Coolify](setup-server.md#7-open-and-protect-your-drive).

**Finished. Now read [things that surprise people](good-to-know.md).** It takes four minutes and
can save your files.

<a name="find-your-telegram-user-id"></a>
<a name="features-and-settings-after-setup"></a>
<a name="optional-independent-channel-protection"></a>

What you can do next: [upload files and folders](guides/upload.md) ·
[show TGDrive as a drive letter or folder on this computer](guides/webdav.md) ·
[start TGDrive by itself](#start-tgdrive-by-itself) · [send files to your bot](configuration.md#telegram-bot-access) ·
[keep a second copy of all files](backup-recovery.md#add-a-backup-channel) ·
[everything else](README.md#use-your-drive)

## Stop, start and update

These commands are for your own computer. On a server, use [the buttons of
Coolify](setup-coolify.md#update-change-and-stop) or [the commands
there](setup-server.md#stop-start-and-update-on-a-server). Type them in the folder `TGDrive-dev`. Your files
stay in all cases.

- **Stop:** `docker compose stop`
- **Start again:** `docker compose start`. Do this after a restart of the computer too, when
  Docker runs.
- **Change a setting:** open the file with `notepad .env` on Windows, or `nano .env` on macOS and Linux. Save
  it, then type `docker compose up -d --build`. A restart does not read the file again.

> [!WARNING]
> **Never type `docker compose down -v`.** It deletes your database and
> [unfinished uploads](operations.md#what-is-saved-where). The same happens if you delete the volumes in
> Docker Desktop, reset it to factory defaults, or uninstall it.

### Start TGDrive by itself

TGDrive stays off after a restart of the computer until you start it. To change that:

1. In the folder `TGDrive-dev`, open `.env` as above and change the line `TGDRIVE_RESTART_POLICY=no` to
   `TGDRIVE_RESTART_POLICY=unless-stopped`. An older `.env` may not have this line: then add it. Save the
   file, and type `docker compose up -d --build`.
2. On Windows and macOS, open Docker Desktop, choose **Settings → General** and turn on **Start Docker
   Desktop when you sign in to your computer**.

After the next sign-in, wait a minute or two before you open your drive.

### Apply updates to an existing drive

Do you come from v2.0, v2.1 or v2.2? Then follow
[the update from 2.2 or earlier](operations.md#upgrade-from-22-or-earlier) instead.

You do not have to update. New versions are announced [in Telegram](https://t.me/TechZBots).

1. [Make a backup](#6-make-your-first-backup) and wait until **Transfers** shows no unfinished
   work.
2. In the folder `TGDrive-dev`, paste all lines for your system at once. They get the new version, keep
   the old folder under a new name with today's date, and copy your `.env` into the new one. After an
   error, they stop.

   **Windows PowerShell:** close other windows that show this folder first. Press **Enter** twice at the end.

   ~~~powershell
   & {
       $ErrorActionPreference = "Stop"
       $old = "TGDrive-" + (Get-Date -Format "yyyy-MM-dd-HHmm")
       cd ..
       curl.exe -fL -o tgdrive.tar.gz https://github.com/TechShreyash/TGDrive/archive/refs/heads/dev.tar.gz
       if ($LASTEXITCODE) { throw "The download failed. Nothing has changed." }
       Rename-Item TGDrive-dev $old
       tar.exe -xzf tgdrive.tar.gz
       Copy-Item "$old/.env" TGDrive-dev/.env
       cd TGDrive-dev
       docker compose up -d --build
   }
   ~~~

   **macOS or Linux:**

   ~~~bash
   old="TGDrive-$(date +%Y-%m-%d-%H%M)"
   cd .. &&
     curl -fL -o tgdrive.tar.gz https://github.com/TechShreyash/TGDrive/archive/refs/heads/dev.tar.gz &&
     mv TGDrive-dev "$old" &&
     tar -xzf tgdrive.tar.gz &&
     cp "$old/.env" TGDrive-dev/.env &&
     cd TGDrive-dev &&
     docker compose up -d --build
   ~~~

3. Sign in and download one file as a test. Then you can delete the old folder: Docker keeps your database
   somewhere else, and your `.env` is in the new folder. Until then, the old folder is your way [back to the
   older version](operations.md#upgrade-and-rollback).

Did you get TGDrive with Git? Type `git pull` instead, and then the command that you start
TGDrive with. On a server, `--build` at the end does no harm. In Coolify, choose **Redeploy**. Old builds stay on the disk: `docker image prune`
and `docker builder prune` remove them and do not touch your data.

## If setup stops

Read the last lines of the log. It names a wrong setting:

~~~bash
docker compose logs --tail=100 app
~~~

- **A Docker command fails at once.** Is Docker running? On Linux, did you do the
  [steps after the installation](https://docs.docker.com/engine/install/linux-postinstall/)?
- **`no configuration file provided`.** You are in another folder. Type `cd TGDrive-dev`.
- **`docker compose up` stops with `missing a value: Set API_ID`,** or another name. This value is empty in
  `.env`, and the log does not show it. Fill it in and type the same command again.
- **The build stops with `Killed` or exit code 137.** The computer has too little memory to
  build. Use the [ready-made image](setup-server.md#use-a-ready-made-image).
- **The image cannot be pulled (`denied` or `not found`).** Check the line `COMPOSE_FILE`: with
  `compose.source.yaml` in it, Docker builds TGDrive and pulls nothing.
- **`mongodb` never becomes healthy.** Read `docker compose logs --tail=100 mongodb`. Either
  the MongoDB passwords in `.env` changed after the first start, or your processor is too old:
  MongoDB 8 needs an x86-64 processor with AVX, or ARMv8.2-A or newer. For an old processor,
  use a free database [at MongoDB Atlas](setup-server.md#mongodb-atlas). Did it work before, and nothing
  else helps? Then the disk may be full, or the database damaged. Delete nothing and [restore
  it](backup-recovery.md#restore-after-losing-mongodb).
- **The port is already in use,** on your own computer. Add `PORT=8001` to `.env`, type
  `docker compose up -d` (`docker compose start` is not enough), and open
  [http://127.0.0.1:8001](http://127.0.0.1:8001).
- **The bot cannot use the channel.** Check the token, the channel ID, that the channel is
  private and auto-delete is off, and [the three rights of the bot](#2-prepare-telegram).
- **The page says Storage recovery and File changes are paused.** The channel holds the backup of an earlier
  drive. Do you want that drive back? [Restore it](backup-recovery.md#restore-the-drive). For a new drive, make
  a new private channel, add the bot, and put its ID into `.env`. The new drive also needs [an empty
  database](backup-recovery.md#use-the-old-channel-or-database-again).
- **Your existing drive is missing.** `MONGODB_URI` or `MONGODB_DATABASE` points to another
  database. **Do not start a new drive in its place.**
- **A changed setting has no effect.** [See which value counts](configuration.md#settings-in-env).

On a server: [problems with signing in and HTTPS](setup-server.md#if-you-cannot-sign-in).
Later: [more problems and answers](operations.md#troubleshooting).

<a name="reinstall-or-move-to-another-machine"></a>

## Additional bots and Premium accounts

You do not need this to begin. More bots speed up files of 256 MiB or more, and many files at
once. A small upload is not faster. [Measured speeds](speed.md#more-bots)

1. Create the bot with BotFather. Add it to the **same channel** as an administrator with
   [the same three rights](#2-prepare-telegram).
2. In TGDrive, choose **Connections → Add Storage Bot**, paste the token and choose
   **Verify and Save**. No restart is needed.

Finish all transfers before you remove or replace a bot.

A Telegram Premium account is optional: **Connections → Connect Premium Account**. It does
not raise the size limit, and its speed was not measured.

## Only if you need another way

Skip this if the steps above worked.

<a id="hosting-beyond-your-machine"></a>
<a id="docker-compose-on-a-server"></a>
<a id="https-in-front-of-tgdrive"></a>
<a id="other-hosting"></a>

- **Your drive should be open from everywhere:**
  [install it on a server with Coolify](setup-coolify.md), or [without](setup-server.md).

<a id="use-a-ready-made-image"></a>

- **Your computer or server is too small to build:**
  [use the ready-made image](setup-server.md#use-a-ready-made-image).

<a id="1-prepare-mongodb"></a>
<a id="mongodb-on-the-same-server"></a>
<a id="mongodb-atlas"></a>

- **The database should be somewhere else:** [MongoDB on the same server, or
  Atlas](setup-server.md#1-choose-where-the-database-runs). The steps above already put MongoDB on
  the same computer.

<a id="coolify"></a>
<a id="large-webdav-copies-on-coolify"></a>
<a id="coolify-with-the-docker-image-type"></a>

- **You use Coolify:** [install with Coolify](setup-coolify.md), and [allow large copies with
  rclone or WebDAV](setup-coolify.md#large-webdav-copies).

<a id="build-from-the-repository-dev-or-local-edits"></a>
<a id="deploy-your-custom-image-to-another-machine"></a>
<a id="coolify-with-a-manually-built-image"></a>

- **You want a test drive or your own build:**
  [run your own build](development.md#run-your-own-build).
- **You already have a drive on another computer:** [move it](operations.md#move-to-another-host).
  Do not start a new one.
- **You work in Ubuntu inside Windows (WSL):** use the Linux commands, and keep the folder in
  Ubuntu's own file system.
