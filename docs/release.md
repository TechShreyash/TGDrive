# TGDrive v2 release verification

[Docs home](README.md) · [Setup](setup.md) · [Development](development.md)

For maintainers publishing **2.0.0** and later releases. For installation, use
[Setup](setup.md) for the prebuilt image and GitHub's tagged source.

Run the [development checks](development.md#validation-commands) before release.
Agents need owner approval for each specific push, including the release tag.
See the [owner approval rules](../AGENTS.md#owner-approval-rules).

**Contents**

- [Choose the deployment](#choose-the-deployment)
- [Version every published update](#version-every-published-update)
- [Prepare the source release](#prepare-the-source-release)
- [Verify a downloaded source archive](#verify-a-downloaded-source-archive)
- [Fresh-install smoke checks](#fresh-install-smoke-checks)
- [Owner-run device checklist](#owner-run-device-checklist)
- [Playback, preview and archive checks](#playback-preview-and-archive-checks)
- [Owner-run sharing checklist](#owner-run-sharing-checklist)
- [Owner-run transfers and staging checklist](#owner-run-transfers-and-staging-checklist)
- [Owner-run bot import checklist](#owner-run-bot-import-checklist)
- [Upgrade notes](#upgrade-notes)

## Choose the deployment

| Deployment | Runtime | Guide |
| --- | --- | --- |
| On-demand laptop | `compose.yaml` with automatically loaded `compose.override.yaml` | [Windows/macOS/Linux Docker](setup.md#4-start-locally) |
| Coolify server | `compose.yaml` selected explicitly | [Coolify](setup.md#coolify) |
| Server with an HTTPS proxy you manage | `compose.yaml` plus `compose.server.yaml` | [Server Compose](setup.md#docker-compose-on-a-server) |

Fresh installs need a MongoDB replica set and dedicated private Telegram channel.
Restarts/reinstalls reuse the database, identity, secrets and persistent storage;
local journals do not replace MongoDB. See [Setup](setup.md) and [Operations](operations.md).

## Version every published update

Every update published to `main` gets a new semantic version, immutable annotated
tag and matching GitHub release, starting with **2.0.0 / `v2.0.0`**. Development
commits can accumulate on `dev` for one release. Promote stable updates to `main`
after review and [required CI checks](development.md#when-github-checks-run).
Use a published tag to reproduce a release; `dev` may be unstable.

Find the preceding application release with
`git describe --tags --abbrev=0 --match 'v[0-9]*.[0-9]*.[0-9]*'`; viewer-package
tags do not define TGDrive's version or comparison range.

| Change | Next version after `2.0.0` |
| --- | --- |
| Fixes, documentation or maintenance | `2.0.1` |
| Features, including breaking changes with documented upgrade steps | `2.1.0` |
| A new major version, only when the owner decides | `3.0.0` |

`pyproject.toml` is the version authority. Keep `tgdrive/__init__.py`, the
frontend `package.json` and both root version entries in `package-lock.json`,
the TGDrive project entry in `uv.lock`, and the Docker image version label in
sync. CI checks the same metadata. Run the version check to inspect it:

```bash
python3 scripts/check_release_version.py
```

Name the target version in the release PR, describe the changes and compatibility
requirements, and link the actual validation results. After merging and checking
the final `main` commit, create an **annotated** `vX.Y.Z` tag on that commit.
Never tag an unmerged `dev` revision as the final release. A published tag is
immutable: fix a release with a new version instead of moving its tag.
User-facing GitHub documentation links point to `main`; release download links
pin the corresponding tag. Reserve `dev` links for contributor instructions.

Pushing the tag starts release CI. **Publish image** accepts successful
same-repository tag-push CI, including the full Chromium profile, when the
annotated application tag identifies the tested SHA in main history and
matches the application version.

The publisher builds on native AMD64 and ARM64 runners, runs the
[candidate smoke check](development.md#source-releases) on both images by
digest and publishes `ghcr.io/techshreyash/tgdrive:X.Y.Z`. It advances
eligible `:latest` and minor-version tags after both checks pass. The first
release needs the `tgdrive` registry package set to **Public**. Confirm an
anonymous manifest read and both architectures before announcing installation.
Re-running a completed publish reuses the exact image and rechecks both
architectures by digest before advancing aliases.

Normal dev pushes run CI. Use **Build deployment image** on dev when a test
checkpoint is needed. It updates `tgdrive-deployment:dev` and supports optional
Coolify redeploy. [Testing deployments](setup.md#coolify-with-a-manually-built-image).

The GitHub release must link its PR, exact commit and (after the first release)
comparison with the previous tag, and explain upgrade requirements and known
limits. GitHub provides ZIP and tar.gz downloads for the tag.

## Prepare the source release

Start from a clean, reviewed revision without discarding local work. Tag the
final merged `main` commit after checks.

Patched viewer packages (Movi, PDF.js) and the Movi source archive live on
separate `viewer-<package>-<version>` pre-releases. `npm ci` downloads the
pinned packages and verifies their integrity. The
[viewer packages guide](../website/vendor/README.md) documents source access,
patch provenance and licenses. Publish a viewer release before an application
release that requires it.

- [ ] Synchronize the release version using the policy above. Review the user
  guides against the implemented settings and defaults.
- [ ] In **Actions → CI → Run workflow**, select the release branch and suite
  **`all`**. Review quality/security, Python, frontend, full Chromium, container
  and GitHub source archive results for the exact candidate commit.
- [ ] Perform the [fresh-install smoke checks](#fresh-install-smoke-checks)
  from a clean clone of the candidate commit or its GitHub source archive.
  Record the commit, commands, environment and results in the release PR.
- [ ] Create the annotated tag on the final merged `main` commit. Substitute
  the chosen version in this example.

~~~bash
git switch main
git pull --ff-only origin main
python3 scripts/check_release_version.py --tag v2.3.0
git tag -a v2.3.0 -m "Release TGDrive 2.3.0"
~~~

- [ ] With approval for the specific tag push, push the tag to `origin`.
  Tag-push CI downloads GitHub's archive for that commit, extracts it into a
  clean directory, checks the tag against the version metadata, installs locked
  dependencies, builds the frontend and the Compose image, and runs the tests.
  Tag-push CI also runs the full Chromium profile. The CI run must pass before
  image publication.
- [ ] After verifying the tagged image, publish the GitHub release for that
  tag. Describe changes, upgrade requirements and known limitations. Coolify
  users building from source select the same tag.

## Verify a downloaded source archive

Open the chosen tag in [GitHub Releases](https://github.com/TechShreyash/TGDrive/releases)
and download **Source code (zip)** or **Source code (tar.gz)**. Extract it to a
clean folder and open a terminal in the extracted TGDrive directory.

With the Python and Node versions in [Development](development.md), check the
version and build from that directory. Substitute the tag you downloaded.

~~~bash
python3 scripts/check_release_version.py --tag v2.3.0
uv sync --frozen
npm ci --prefix website
npm run build --prefix website
~~~

Continue with [Setup](setup.md) to run TGDrive using Docker.

## Fresh-install smoke checks

Use disposable databases, channels and files. Keep credentials and private
evidence out of public docs and reports.

<details>
<summary>Checks with disposable databases, channels and files</summary>

- [ ] **Local Docker:** on Windows, macOS and Linux, confirm automatic first setup, sign in on
  localhost, upload/download a small file, stop/start, and reopen it. Check that
  configuration and volumes persist. These are separate platform checks.
- [ ] **Hosted:** verify HTTPS login, private-file denial without authentication,
  a scoped share and revocation. Confirm the direct app port is not public.
- [ ] **Transfers:** check a split file's original checksum, an interrupted upload,
  retry/reselection guidance, and server processing after browser acceptance.
- [ ] **Channel protection:** verify required bot permissions and that public or
  auto-delete settings produce an actionable error. Restore the correct state.
- [ ] **Recovery:** save a confirmed backup and its original `ENCRYPTION_KEY`
  off-host. On a fresh host, use explicit owner credentials and an empty
  disposable database to restore it. Deny pin permission, restore permission,
  restart and check discovery of the intended restore point. Test a wrong key
  before activation; confirm it cannot replace the destination. Verify
  independent-channel recovery separately when enabled.
- [ ] **Upgrade/rollback:** preserve a tagged-v2.2 archive and its matching old
  key. Rehearse a version-compatible restore into isolated MongoDB, then upgrade
  that surviving database and verify files/shares. Retain rollback material until
  the new restore point verifies.
- [ ] **Private reporting:** confirm that the entry point in
  [SECURITY.md](../SECURITY.md) accepts private reports; a policy file alone does
  not enable GitHub private vulnerability reporting.

Automated tests and synthetic browser checks do not certify real Telegram,
Coolify, DNS/TLS, every codec/device or sustained throughput. Record what was actually checked in the release PR. See the
[validation boundaries](roadmap.md#before-public-release). A documented release
procedure is not a claim that publication or all live checks have occurred.

</details>

## Owner-run device checklist

Automated Chromium tests cannot verify real mobile feel, Safari quirks, or
assistive speech output. Before promoting a release to `main`, check these on
physical devices:

- [ ] **Physical phone input:** tap, scroll, swipe, and long-press actions in
  List and Grid views (including **Move**, selection mode, and action menus) on
  a real phone; confirm touch targets feel responsive and do not accidentally
  trigger scrolling or navigation.
- [ ] **iOS Safari:** open **My Files**, switch List/Grid, play a video with a
  **Poster** and **Storyboard**, open a PDF, and verify scrolling, safe-area
  insets, modals, and the mobile navigation drawer.
- [ ] **Software keyboards:** open search, **Rename**, inline **New Folder** in
  **Move** / **Bot imports**, and password prompts; confirm the on-screen keyboard
  does not obscure the active input or submit button and dismisses cleanly.
- [ ] **Screen-reader speech:** verify spoken labels and announcements with
  VoiceOver (iOS/macOS) or TalkBack (Android) for file rows/tiles, selection
  state, **Move** / **New Folder**, viewer controls, and regeneration progress
  status.

## Playback, preview and archive checks

Automated tests play short generated videos in Chromium. They can't check hardware
decoding, Safari, a phone, or a long video that comes from Telegram. Use a hosted drive
and your own files. The [codec table](formats.md#video-and-audio-codecs) must match what
you find.

- [ ] **Must play:** on Chrome for desktop, Chrome for Android and Safari on iPhone, play
  H.264, and HEVC in 8-bit and 10-bit up to 1080p. Use AAC, AC-3 and E-AC-3 sound, in MP4
  and MKV. HEVC counts only on devices that decode it in hardware: choose **Playback
  Diagnostics** and read the **Video decoding** line.
- [ ] **Test and document:** try VP9, AV1, 4K, HDR, DTS, TrueHD and older formats. Write
  down what happened. A failure here does not hold the release back, but correct the codec
  table.
- [ ] **Hosted playback (required before the release):** play an MKV of about 48 minutes
  past the tenth minute, first uncached and then cached. It passes if the sound never runs
  on past a frozen or late picture, and every wait recovers in sync. Choose **Copy
  Report** for every wait.
- [ ] **Hosted archives:** create a password-protected ZIP and extract it. Enter a wrong
  password once, then choose **Retry** with the right one. Extract one 7z or RAR that has
  an empty file inside, and check the number of skipped items in **Transfers**.
- [ ] **Phone and Safari:** scrub a video with a **Storyboard** and look at the pictures.
  Read a PDF, turn the connection off and on, and choose **Try again**. Leave the tab
  while a video plays: it pauses, and it goes on from the same place when you return and
  choose **Play**.

## Owner-run sharing checklist

Automated tests cannot verify Safari's clipboard and cookie rules, real download
managers, or your proxy. Before promoting a release to `main`, check these over
production HTTPS with disposable files, on iPhone and Mac Safari, Chrome,
Firefox and Edge:

- [ ] **One-tap copying:** copy a **Share Link**, **Embed Link** and **Download
  Link** from **Shared Links**, and create one from **Copy Download Link**. Each
  must reach the clipboard on the first tap. When a browser refuses, TGDrive
  shows the address to copy by hand.
- [ ] **Passwords:** unlock a protected link on its page and in an embed on
  another website. Check Safari both before and after 26.2. Where the embed
  can't stay unlocked, **Open in a new tab** must work.
- [ ] **Downloads:** download through both link kinds, then pause and resume a
  **Download Link** in a download manager and compare the checksum.
- [ ] **Expiry and revocation:** let a link expire, and revoke another, while a
  video plays and a file downloads. New requests must be refused with the shared
  unavailable message.
- [ ] **Visitor search on a phone:** open a shared folder signed out, search for
  something in a subfolder, open it and go back to the results.
- [ ] **Search engines:** confirm `X-Robots-Tag: noindex` reaches the browser
  through your proxy on the home page, a shared page and a downloaded file.

## Owner-run transfers and staging checklist

Automated tests and synthetic browser checks cannot verify real Telegram throughput, live container restarts, or sustained staging pressure. Before promoting a release to `main`, check these against a disposable staging installation:

- [ ] **Split files and checksums:** upload a file larger than `2000 MiB` (or a lower `UPLOAD_SPLIT_MIB`), download it back, and verify the SHA-256 checksum matches the original.
- [ ] **Live speed limits:** configure separate **Upload from server** and **Download to server** speed limits and adjust them during active transfers; confirm the new limits take effect live without restarting.
- [ ] **Browser interruption and reselection:** interrupt a browser file and folder upload mid-transfer, reopen **Transfers**, reselect the originals, and verify acknowledged bytes are preserved rather than re-sent.
- [ ] **Server restart under mixed load:** restart the server while a browser **Upload Receipt**, a URL/torrent import, and an archive/PDF **Workspace Job** are in flight; verify that uploads continue, also one that was still arriving, and store each file once, other unfinished work settles as `Failed`, staging space is reclaimed, already-published files remain intact, and a fresh retry succeeds cleanly.
- [ ] **Transfer surfaces and history:** check the desktop floating panel, the phone compact progress bar, and **Transfers** numbered history pagination and **Clear history** behavior across pages and filters.

## Owner-run bot import checklist

Automated tests use a synthetic Telegram client. Check these with a disposable
bot, private channel and drive, and record the results with the release:

- [ ] **Many files at once:** forward 50 or more files in one go. The chat shows one progress message that stays at the bottom, then one summary, and every file appears in the drive once.
- [ ] **Encrypted imports during playback:** import several files with encryption on while a video plays. Playback stays smooth, and the SHA-256 checksum of each downloaded file matches its original.
- [ ] **Temporary copies:** with two or more accounts, confirm that each temporary copy leaves the storage channel after its import. Turn on **Keep unencrypted copies out of the storage channel**, import again, and confirm that no unencrypted copy appears.
- [ ] **Restart during imports:** restart the server mid-import. The summary lists the files to send again, saved files stay, and sending one again saves it once. A file sent while the server was stopped is imported after the start.
- [ ] **Live changes:** change the Main Bot token, turn the bot off with imports pending and back on, and add and remove an allowed user. Each applies without a restart, and turning the bot off shows the number of imports it cancels. A file sent while the bot was off is not imported.
- [ ] **Accounts and cooldowns:** with a Premium account connected, confirm that imports use it, and that an account Telegram has paused is skipped until its wait ends.
- [ ] **Long outage:** disconnect several accounts from Telegram for at least 30 minutes. Connections shows them reconnecting, and imports continue afterwards without a restart.

## Upgrade notes

<a name="upgrading-from-v23"></a>

### Upgrading from an earlier 2.3 build

This is for drives that already ran a 2.3 test build from `dev`. TGDrive now chooses its sizes from the CPU cores and memory of your server. You do not
need to change anything.

- **Concurrent transfers:** earlier builds saved their default of 2 with every settings change, so a
  saved 2 becomes **Automatic**: one for each CPU core, 2–32. Any other number stays. To
  use 2 again, open **Settings → Transfer limits**, change **Concurrent transfers** from
  **Automatic** to **Custom limit**, enter 2 and save.
- **Container memory:** the Compose files no longer limit TGDrive to 2 GB. It leaves about
  a third of the server's memory to other programs. A `TGDRIVE_MEMORY_LIMIT` in your
  `.env` still applies.
- **Going back to an earlier build** needs no step for these settings, also with a new
  backup. It runs at most 8 transfers and uses 2 when the setting is on Automatic. This
  version uses your own number again after you return, unless you saved other performance
  settings in the earlier build.

### Upgrading to v2.3

#### Links

Links you already sent keep working. **Shared Links** now lists **Share Links**
and **Download Links** in separate tabs. New Download Links still expire after
1 day unless you choose another expiry.

#### Thumbnails, posters and storyboards

TGDrive v2.3 stores **Thumbnails**, **Posters**, and **Storyboards** as
encrypted Telegram documents (copied to the **Channel Replica** when enabled)
and serves them from one shared disk cache of 1% of the disk (512 MiB to 8 GiB),
with no live rendering in lists and grids.

- **No automatic backfill on upgrade:** to avoid surprise bandwidth spikes,
  existing v2.2 files keep showing their current disk cache, format icon, or
  timestamp until you choose to regenerate them.
- **Manual regeneration:** when ready, open **Settings → Cache → Thumbnails,
  posters, and storyboards**, choose **Regenerate Thumbnails, Posters, and
  Storyboards**, pick **Missing or failed only** *(default)* to fill gaps or
  **Everything (force)** to replace all assets, and click **Start
  Regeneration**. You can **Pause**, **Resume**, or **Cancel Rebuild** at any
  time.
- **Replaced documents stay:** bots cannot delete replaced Telegram documents, so
  forced regeneration only updates which document the catalog points to.
- **Encrypted uploads:** encrypted uploads no longer fall back to Telegram's
  built-in message thumbnail.

<a name="telegram-bot-in-v23"></a>

#### Telegram bot in v2.3

- **Saved settings replace the environment.** Manage the Main Bot in
  **Connections** and its allowed users in **Settings → Bot imports**.
  `MAIN_BOT_TOKEN` and `TELEGRAM_ADMIN_IDS` keep working until you first save
  that setting on the website. After that, later edits to the variable have no
  effect.
- **The Main Bot needs channel permissions.** Without **Post Messages** and
  **Delete Messages** in the storage channel it stays off, and **Connections**
  shows why. It starts by itself once you fix them.
- **The chat is quieter.** The bot shows one progress message for everything you
  are importing, then one summary, instead of replying to each file. Use
  **Cancel remaining** and **Retry failed** there, or reply to a file with
  **/cancel**.
- **Files sent while TGDrive was off are imported** once the bot is back. Files
  sent while you had turned the Main Bot off are not.
- **Fewer temporary copies.** Encrypted imports post one in the storage channel
  only for files of 20 MiB or more, and you can turn them off.
- **Restored drives start with the bot off.** Turn it on in **Connections** when
  that drive should receive files.
