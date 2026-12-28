# Configuration and safe tuning

[Docs home](README.md) · [Setup](setup.md) · [Configuration reference](reference.md)

Choose how much retained cache and temporary staging TGDrive may use before
large uploads or playback on a shared host. Leave **Automatic** selected for bounded
defaults, or save lower ceilings to leave more room for other applications.
**Settings** also holds playback preloading, split size, bot imports and timezone.
[Look up exact settings and defaults](reference.md#configuration).

| I want to… | Where |
| --- | --- |
| See what TGDrive chose and why | **Performance → Tuning → Automatic tuning** ([how it works](performance.md#automatic-tuning)) |
| Limit resource use on a shared host | [Cache ceilings](#cache-settings) · [Transfer limits](#transfer-limits) · [Docker limits](#cap-tgdrive-with-docker-limits) |
| Turn playback preloading on or off | [Cache settings](#cache-settings) |
| Split files into smaller Telegram documents | [Transfer limits](#transfer-limits) |
| Change displayed dates | [Timezone](#timezone) |
| Choose who can use the bot | [Telegram bot access](#telegram-bot-access) |
| Change credentials or hosting behavior | [Deployment-only settings](#deployment-only-settings) |
| Run a shared demo with locked settings | [Public demo mode](#public-demo-mode) |

## Change, discard or restore

| Action | Effect |
| --- | --- |
| **Save changes** | Saves this page; unsaved values on other pages remain drafts. |
| **Discard changes** | Reloads this page's saved values. |
| **Restore defaults** | Loads built-in values for this page; review and save to apply. |

If another session changes settings first, reload before saving.

## Cache settings

| Setting | Default | Meaning |
| --- | --- | --- |
| Preload during playback | On | Prepare upcoming original audio/video bytes. Off still allows requested-range read-ahead and manual **Preload file**. |
| Media memory cache | Automatic: [follows the server](performance.md#sizes-for-your-server) | Lower it to leave more RAM for other work; zero disables this payload-retention tier. |
| Media disk cache | Automatic: a tenth of the disk, 10–100 GiB | Limit retained media bytes on disk; zero disables this payload-retention tier. |
| Disk cache retention | 24 hours | Expire disposable disk chunks after inactivity; reading a chunk refreshes its expiry. Minimum: 1 minute. |
| Stream working memory | Automatic: [follows the server](performance.md#sizes-for-your-server) | Temporary shared read buffers, separate from retained RAM cache. Custom ceilings start at 2 MiB; there is no Disabled mode. |
| Keep disk space free, under **Advanced storage protection** | Automatic: the larger of 1 GiB and 5% of the disk | [Free space](reference.md#file-capacity-staging-and-work-limits) that TGDrive leaves on the disks of the cache and of unfinished uploads. |

Choose **Save changes** after editing cache settings. TGDrive adapts within that
ceiling rather than reserving the full amount in advance. Clearing or expiring
cache leaves Telegram originals and MongoDB records intact. Choose Minutes,
Hours or Days for disk retention; capacity or free-space pressure can evict
chunks sooner. This setting does not change RAM retention or protected backup
archives. Stream buffers start at a small part of the ceiling and can grow when
foreground reads wait and measured headroom permits. Their ceiling does not
reserve RAM or cap total process memory.
See [preloading](guides/transfers.md#preload-a-file-for-smoother-playback-and-downloads).

**Regenerate Thumbnails, Posters, and Storyboards** creates missing preview images,
or replaces all of them, in the background after confirmation. See [rebuild progress and limits](thumbnails.md#rebuild-existing-thumbnails).

<a name="upload-size-and-available-disk-space"></a>
<a name="upload-splitting"></a>
<a name="url-downloads"></a>

## Transfer limits

| Setting | Default | Meaning |
| --- | --- | --- |
| Concurrent transfers | Automatic: one for each CPU core, 2–32 | Live limit (custom `1–64`, seeded from `MAX_CONCURRENT_TRANSFERS`) for simultaneous URL full-speed downloads, torrent imports and uploads; twice as many upload chunks can arrive at once, if the server has the memory. Applies immediately without restarting while pressure scaling stays active. |
| Temporary upload storage | Automatic: half of the disk, at least 16 GiB | Space for unfinished uploads, imports and archive work. It also limits the largest file. A custom value must be positive. |
| File split size | 2000 MiB | TGDrive's maximum document size for every account. At the default (0 means the same), files from 256 MiB are divided between up to four bots, which send at the same time. A size from 1 to 1999 is used exactly as entered. Uploads with a saved plan keep their document sizes. |

If a transfer is already waiting, [check current upload space and reservations](performance-tuning.md#diagnose-an-upload-space-wait) before changing a ceiling.

Save before starting more work. A lower **Temporary upload storage** limit preserves unchanged
or shrinking claims for already admitted work. New or growing claims must fit
the new ceiling, other reservations and actual free space. Encrypted bot imports
reserve their declared size when their turn starts and share this budget with
browser uploads and other imports. Queued bot files hold source metadata rather
than reserving disk for the whole batch. An active bot import waits for staging
space before downloading; cancelling it releases its place. Startup values set uploads per bot
and Telegram request ceilings. [Staging policy](performance.md#automatic-tuning).

**File transfer speeds** has two independent controls: **Upload from server**
for outgoing file payloads and **Download to server** for incoming file payloads.
Each starts **Unlimited**. To leave network headroom, select **Custom limit**,
enter decimal **Mbps** and save. Measure speed where TGDrive runs and start
around 80% of each measured direction, then adjust during normal work. This
starting point does not guarantee lower latency. Saved speeds apply during
transfers and load again after restart. Storage clients and the Main Bot share
the same file payload budgets, including after a client is replaced.
[Coverage and tradeoffs](performance.md#file-transfer-speed-limits).

## Cap TGDrive with Docker limits

The saved ceilings do not cap whole-process memory or every disk write. Use
Docker limits too when sharing a server.

In a VM or WSL, the data filesystem can report more free space than its physical
backing drive. Check host free space too. Optional deployment-owned backing
probes let TGDrive check that filesystem as well; a missing required measurement
refuses new writes rather than falling back to the larger guest value. These
are observed headroom checks, not an atomic quota against other applications.
[Backing-probe setup and scope](reference.md#deployment-variables-outside-application-settings).

The Compose files set no memory limit, because TGDrive measures the server and sizes
itself. To give it a fixed amount, set `TGDRIVE_MEMORY_LIMIT` in `.env`, for example `2g`,
and repeat your `up -d` command. TGDrive then sizes itself for that amount. Below `1g`,
very large archives and pictures can fail.
[Choose a server size](hosting.md#choose-a-server-size).

To limit the processor too, add this to your own Compose file:

~~~yaml
services:
    app:
        cpus: 2
~~~

<details>
<summary>What the ceilings cover and how tuning applies them</summary>

Thumbnails, Posters, and Storyboards share a separate disk cache of 512 MiB to 8 GiB, and
protected recovery files are separate. No ceiling guarantees that other host
applications leave space available.

Earlier managed resource variables seed startup; saved owner ceilings bound
the live governor budgets. Save applies reductions immediately; growth can wait
for the normal five-second governor pass. Configured concurrency ceilings remain,
apart from the preload CPU cap. Pacing and queue size keep their startup values.
Disk retention and the stream-memory ceiling are saved in **Settings → Cache**. See
[which settings are managed](reference.md#performance-and-cache-settings).

</details>

## Timezone

The default is **Asia/Kolkata (UTC+05:30)**. Use a valid timezone name such as
`Europe/London` or `UTC`, then choose **Save changes**. A live **Current time** preview shows the entered
timezone before you save. This controls displayed
dates and share expiry across the installation; stored timestamps remain UTC.
Until the browser has loaded this setting, dates use the browser's own timezone
and a custom share expiry cannot be entered.

## Deployment-only settings

Use the private `.env` or hosting environment for initial setup and values
without app controls, including MongoDB access, owner credentials, session
policy, proxy trust and demo mode. See [Setup](setup.md) and the
[variable reference](reference.md#configuration) for exact names and bounds.

After editing Docker environment values, recreate the container or redeploy.
Restarting the existing container alone does not load the edited values.
Saved dashboard preferences still take precedence over startup defaults.

| Variable | Use |
| --- | --- |
| `MONGODB_URI` | The private MongoDB address. |
| `MONGODB_URI_FILE` | Path to a file that holds the address, such as a Docker secret. Used only when `MONGODB_URI` is empty. Startup waits up to 30 seconds for the file. [Use it with Docker Compose](#keep-the-mongodb-address-in-a-file). |

MongoDB is required for every deployment. Invalid configuration or failed
database access stops startup; no local database is substituted. A pristine
database is initialized automatically.
See [startup and recovery boundaries](architecture.md#lifecycle).

### Keep the MongoDB address in a file

`compose.yaml` stops when `MONGODB_URI` is empty. To use a file instead:

1. Leave the example `MONGODB_URI` line in `.env`. The extra file below replaces it.
2. Save the address in `mongodb_uri.txt` next to `compose.yaml`. The container runs as
   user 10001 and must be able to read this file. Never commit it.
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

4. Add `-f compose.secret.yaml` at the end of the files in every Compose command.

## Telegram bot access

**Connections → Main Bot** shows the bot you chat with and whether it is
connected.

![The Main Bot card in Connections, showing a connected bot, the Receive files in Telegram switch and Change token](assets/guides/main-bot.jpg)

Choose **Change token** to replace its token or switch to another bot.
TGDrive checks the bot, then uses it without a restart. Turn off **Receive files
in Telegram** to stop accepting files; files sent while it is off are not saved.
Switching bots or turning the bot off cancels pending imports, and TGDrive tells
you how many before it does.
[What happens to pending imports](operations.md#switch-or-turn-off-the-main-bot).

`MAIN_BOT_TOKEN` applies until you first save a change to the bot there. After
that TGDrive uses only the saved token, and later edits to the variable have no
effect.

The Main Bot needs the same storage channel permissions as a Storage Bot: **Post
Messages** and **Delete Messages**. Without them it stays off, and Connections
shows the reason. Once you fix them it starts by itself; choose **Refresh** to
check right away. Your Channel Backup bot cannot also be the Main Bot.

Your bot accepts [files sent in Telegram](guides/import.md#upload-through-your-telegram-bot)
only from **Allowed users**. Manage them in **Settings → Bot imports**:

- **Add someone.** Ask them to send the bot a message. It replies with their
  Telegram user ID. Enter that ID and an optional nickname, then choose
  **Add user**. It works from their next message, without a restart.
- **Remove someone.** Their queued imports stop. Imports already running finish.

`TELEGRAM_ADMIN_IDS` is optional. It supplies the list until your first change on
this page. After that TGDrive uses only the saved list, and later edits to the
variable have no effect. With no allowed users, the bot accepts no files. Public
demo visitors cannot see the list.

![The Bot imports page with two allowed users, the import folder and the encryption switches](assets/guides/bot-imports.jpg)

The same page sets the folder and **Encrypt bot imports**. With encryption on and
two or more accounts connected, TGDrive can post a
[temporary unencrypted copy](guides/import.md#pooled-bot-imports-and-temporary-copies)
in the storage channel. Turn on **Keep unencrypted copies out of the storage
channel** to receive every file through the Main Bot only, which can be slower
for large files. Each choice applies to files sent after you change it.

The bot's **Open in TGDrive** button uses the website address once it has been
saved; set `PUBLIC_URL` to supply it earlier. Installations that only set
`BOT_TOKENS` can add a Main Bot in **Connections**. Exact names: [Telegram accounts](reference.md#telegram-accounts).

## Public demo mode

Use a **separate database, Telegram channel and credentials** for a public demo.
Visitors share one drive and can permanently delete files outside **Demo Files**.
Demo mode does not isolate visitors, reset content or add quotas.

Configure accounts, limits and backups first. Then set `DEMO_MODE=true` in the
deployment environment and recreate/redeploy; the default is `false`.

Visitors sign in with `ADMIN_PASSWORD`. To let everyone in without a password,
also set `DEMO_OPEN=true`: anyone who opens the website then lands in the drive.

| Who | How they get in | Access |
| --- | --- | --- |
| Visitor | Signs in with `ADMIN_PASSWORD`. With `DEMO_OPEN=true`: only opens the website. | Settings and management stay read-only. Files outside Demo Files remain editable. |
| Demo administrator | Chooses **Owner sign-in** in the sidebar, or opens `/?signin=1`, and uses `DEMO_ADMIN_PASSWORD`. | Settings, backups and sample files, except database archive restoration. Keep this password private. |

`ADMIN_PASSWORD` (or `ADMIN_PASSWORD_HASH`) stays required with
`DEMO_OPEN=true`, although visitors no longer need it. Choose a private one then:
it becomes the owner password when you turn demo mode off.

The administrator password works only in demo mode. Without it, nobody can manage
the demo from the website. Add a **different private password of at least 12
characters**:

```dotenv
DEMO_MODE=true
DEMO_OPEN=true  # Leave out to ask visitors for ADMIN_PASSWORD
DEMO_ADMIN_PASSWORD=<your-different-private-password>
DEMO_ADMIN_PASSWORD_HASH=
```

Replace the placeholder and recreate/redeploy. A compatible Argon2id hash is
optional; a populated `_HASH` always overrides plaintext. To use plaintext in
Coolify, clear the hash variable's **Value**, save and redeploy if deletion is
unavailable. Always sign in with the password, not its hash.
[Password storage and reset](operations.md#forgotten-login-password).

The demo variables are deployment-only and are not restored from the database.
**Log Out** as the administrator returns to a normal visit. Password logins use the
configured session lifetime, **24 hours** by default.

A visit without a password lasts up to **6 hours** and the open page extends it. It
is kept only in the visitor's browser, never in the database. One network address
can start 60 visits in five minutes. Only the website's own page starts a visit:
API calls, files, share links, embeds and health checks do not.

Visitors can look at **Settings**, **Connections** and **Backups** but cannot change
settings/accounts, start Premium login, refresh connections, manage backups or
download backup files. These restrictions apply to direct API requests too;
credentials remain private. If the settings fail to load, **Try Again** appears
instead of them; file features remain accessible.

Normal file features and background work continue with their usual limits.
Anyone who opens the website can use them, so set
[upload and storage limits](reference.md#file-capacity-staging-and-work-limits)
that you can afford. Database archive restoration
is disabled for **every login** in demo mode; use a separate private deployment
for [recovery](backup-recovery.md#restore-after-losing-mongodb).

### Keep sample files available

TGDrive creates **Demo Files** in **My Files** when demo mode starts. Sign in
with the full-access password to populate it with sample videos, images,
documents and other file types. Visitors can browse, preview and download its
contents. Attempts to upload, rename, move, delete or otherwise edit this folder
or its descendants are rejected, with a popup directing visitors to **My Files**
for their own changes. These restrictions also apply to direct API requests.

The protected identity survives a full-access user's rename or move. Keep it in
the root with its default name so visitors can find it. Only a full-access user
can remove its samples; demo mode does not supply or regenerate sample content.
If the reserved folder is missing, the next demo startup recreates an empty one.
If another file or folder already uses the name **Demo Files**,
[return to a private deployment safely](#return-to-a-private-deployment), rename
that item, then enable demo mode again. Existing content is preserved.

Use disposable content outside the protected folder. Closing a visitor's browser
follows the [usual transfer rules](guides/transfers.md#what-upload-progress-means).

### Return to a private deployment

1. Restrict public access. If `ADMIN_PASSWORD` was ever published for visitors,
   replace it with a private owner password or hash. Follow the
   [password-change instructions](operations.md#forgotten-login-password).
2. Set `DEMO_MODE=false` and recreate/redeploy. Sign in with the private owner
   password.

The usual owner password grants full access once demo mode is off. The separate
`DEMO_ADMIN_*` password does not become the normal owner credential. Demo variables
cannot be changed in the app.

The visitor instructions for TGDrive's own demo are in the
[FAQ](faq.md#can-i-try-tgdrive-before-installing-it).
