# Release TGDrive

[Docs home](README.md) · [Development](development.md) · [Upgrade notes](#upgrade-notes)

For maintainers: how a version goes from `dev` to users, and what a person has to check by hand.
Users find [what changes in v2.3](#upgrading-to-v23) at the end.

**On this page**

- [Rules that never bend](#rules-that-never-bend)
- [Choose the version](#choose-the-version)
- [Release steps](#release-steps)
- [Switch the guides on release day](#switch-the-guides-on-release-day)
- [Verify a downloaded source archive](#verify-a-downloaded-source-archive)
- [Fresh-install smoke checks](#fresh-install-smoke-checks)
- [Owner-run device checklist](#owner-run-device-checklist)
- [Playback, preview and archive checks](#playback-preview-and-archive-checks)
- [Owner-run sharing checklist](#owner-run-sharing-checklist)
- [Owner-run transfers and staging checklist](#owner-run-transfers-and-staging-checklist)
- [Owner-run bot import checklist](#owner-run-bot-import-checklist)
- [Upgrade notes](#upgrade-notes)
  - [Upgrading from an earlier 2.3 build](#upgrading-from-an-earlier-23-build)
  - [Upgrading to v2.3](#upgrading-to-v23)

## Rules that never bend

- **The owner approves each public step:** every push to `main`, every tag, and the publication of
  the GitHub release. Name the exact branch or tag and wait for the answer. Verified commits on `dev`
  need no approval. [Owner approval rules](../AGENTS.md#owner-approval-rules)
- **A published tag never moves.** Fix a bad release with a new version.
- **Tag only the merged commit on `main`,** never one on `dev`.
- **Every update on `main` gets a version,** an annotated tag and a GitHub release.
- **An update must not lose user data** and must not need a manual step that the notes don't name.
- **Report only what you really checked,** on that commit. A passing test suite says nothing about
  real Telegram, Safari, phones, DNS or Coolify.

<a name="version-every-published-update"></a>

## Choose the version

| Change | After `2.0.0` comes |
| --- | --- |
| Fixes, documentation, maintenance | `2.0.1` |
| New features, also a breaking change with upgrade steps | `2.1.0` |
| Only when the owner decides | `3.0.0` |

The last version is `git describe --tags --abbrev=0 --match 'v[0-9]*.[0-9]*.[0-9]*'`. Tags that start
with `viewer-` belong to the [patched video and PDF packages](../website/vendor/README.md).

`pyproject.toml` holds the version. Change the copies with it: `tgdrive/__init__.py`,
`website/package.json`, both root entries in `website/package-lock.json`, the `tgdrive` entry in
`uv.lock`, and the version label in `Dockerfile`. This finds a forgotten one:

```bash
python3 scripts/check_release_version.py
```

<a name="prepare-the-source-release"></a>

## Release steps

1. **Viewer packages first.** If `website/package.json` needs a new `viewer-…` release, publish that one
   before. Otherwise `npm ci` fails for everybody.
2. **Registry.** Before the first release, set the package `ghcr.io/techshreyash/tgdrive` to
   **Public**. Without it, `docker compose up -d` fails for everybody who does not build the image.
3. **Version and guides.** Set the version, compare the guides with the real settings and defaults, and
   [switch the guides](#switch-the-guides-on-release-day).
4. **Open the pull request from `dev` to `main`.** Name the version, the changes, what users must do, and
   the checks that ran.
5. **Run all automatic checks on that commit:** **Actions → CI → Run workflow**, suite **`all`**.
6. **Do the checks by hand:** [fresh install](#fresh-install-smoke-checks) and the lists below it. Write
   the commit, the environment and the results into the pull request.
7. **Merge, then tag.** After the approval for the merge, and with your version in place of `2.3.0`:

   ~~~bash
   git switch main
   git pull --ff-only origin main
   python3 scripts/check_release_version.py --tag v2.3.0
   git tag -a v2.3.0 -m "Release TGDrive 2.3.0"
   ~~~

8. **Push the tag,** after the approval for this tag. CI then builds and tests GitHub's source archive and
   runs the full Chromium tests. If they pass, **Publish image** builds AMD64 and ARM64, starts both once,
   publishes `ghcr.io/techshreyash/tgdrive:X.Y.Z`, and then moves `:latest` and the minor tag. You can
   run it again: it reuses the same image.
9. **Look at the image without signing in:** both architectures must be there.
10. **Publish the GitHub release,** after the approval. Link the pull request, the commit and the
    comparison with the last tag, and name what users must do and the known limits. Start from
    [What's new](whats-new.md), without its note and its list of sections. Make its links absolute:
    relative ones do not work there. TGDrive has no `CHANGELOG.md`.

Links in the app and in the guides point to `main`; downloads name the tag. To test `dev` on a server, use
[Build deployment image](development.md#build-your-own-image-with-github-actions).

## Switch the guides on release day

Until v2.3 is published, a few lines name the branch `dev` or say that v2.3 is not
published. Change them in the pull request to `main`:

| File and section | Now | On release day |
| --- | --- | --- |
| [What's new](whats-new.md), top | The note **v2.3 is not published yet** | Remove the note |
| [Project README](../README.md#get-started) | "This page and the guides are for v2.3", and the v2.2.0 setup guide | Remove the paragraph |
| [Roadmap](roadmap.md#before-public-release) | "v2.3 is not published yet." | Remove the sentence, and tick or move the checks that are done |
| [Setup](setup.md), before step 1 | "This guide installs v2.3, which is not released yet" | Remove both sentences |
| [Setup → step 1](setup.md#1-install-docker-and-get-tgdrive) and [Apply updates](setup.md#apply-updates-to-an-existing-drive), [Server → step 2](setup-server.md#2-prepare-the-server) | The download address ends in `heads/dev.tar.gz`, and the folder is `TGDrive-dev` | `heads/main.tar.gz` and `TGDrive-main`, also in all sentences that name the folder |
| [Setup → step 3](setup.md#3-fill-in-your-settings) | `COMPOSE_FILE` contains `compose.source.yaml`, and step 4 builds the image | Remove it there and `--build` everywhere, so that Compose pulls the release |
| [Server → step 4](setup-server.md#4-fill-in-the-settings), [Coolify → steps 5 and 6](setup-coolify.md#5-add-tgdrive-to-coolify), [Operations → Upgrade from 2.2](operations.md#upgrade-from-22-or-earlier) | The line `TGDRIVE_IMAGE=…tgdrive-deployment:dev`; the branch **dev** in Coolify | Remove the line, and use **main** |
| [`.env.example`](../.env.example), first part | "has no v2.3 yet", `compose.source.yaml` for the computer, and `TGDRIVE_IMAGE` for the server | Remove all three |
| [Server → Use a ready-made image](setup-server.md#use-a-ready-made-image) | "which is not v2.3 yet" | Say that Compose pulls the release without `TGDRIVE_IMAGE` |
| [Operations → Move to another host](operations.md#move-to-another-host) | "Do not forget the line `TGDRIVE_IMAGE`" | Remove the sentence |
| [Operations → Upgrade and rollback](operations.md#upgrade-and-rollback) | Going back replaces `dev` in `TGDRIVE_IMAGE`, and `git switch dev` | Name the version tag of the image, and `main` |

## Verify a downloaded source archive

Download **Source code** of the tag from [GitHub Releases](https://github.com/TechShreyash/TGDrive/releases)
into a clean folder. With the [Python and Node versions](development.md#version-baseline-and-dependency-policy)
of the project:

~~~bash
python3 scripts/check_release_version.py --tag v2.3.0
uv sync --frozen
npm ci --prefix website
npm run build --prefix website
~~~

## Fresh-install smoke checks

Use a clean clone or the source archive of the candidate, and a test database, channel and files. Keep
passwords and traces out of the report.

- [ ] **Local Docker,** on Windows, macOS and Linux, each on its own: the first start sets up the drive.
  Sign in on localhost, upload and download a small file, stop, start, and open it again.
- [ ] **On a server:** sign in over HTTPS, get refused without a session, share a folder, revoke it. The
  app's own port can't be reached from outside.
- [ ] **Transfers:** compare the checksum of a file in several parts. Interrupt an upload, choose the file
  again, and close the tab after **You can close this tab**.
- [ ] **Channel:** a missing bot right, a public channel and auto-delete each give an error that says what
  to do.
- [ ] **Recovery:** keep a confirmed backup and its `ENCRYPTION_KEY` elsewhere, and restore it on a new
  server with an empty database. Try a wrong key first: it must change nothing. Take the right to pin
  away, give it back, restart, and check that TGDrive finds the intended restore point. Test the backup
  channel separately.
- [ ] **Update and going back:** make a backup and its key with v2.2, update that drive, and check files and
  links. Then restore the v2.2 backup into another database. Keep both until a new backup is confirmed.
- [ ] **Security reports:** the button that [SECURITY.md](../SECURITY.md) names accepts a private report.
  The file alone does not turn it on.

[What was already checked](roadmap.md#before-public-release)

## Owner-run device checklist

On real devices, before the merge to `main`:

- [ ] **Phone:** tap, scroll, swipe and long-press in List and Grid, with **Move**, selection and the
  menus. No tap may scroll or open something by accident.
- [ ] **Safari on iPhone:** List and Grid, a video with a **Poster** and **Storyboard**, a PDF, dialogs, the
  navigation drawer, and the edges of the screen.
- [ ] **On-screen keyboard:** in search, **Rename**, **New Folder** inside **Move** and **Bot imports**, and
  passwords. It must not cover the field or its button.
- [ ] **Screen reader** (VoiceOver or TalkBack): file rows, selection, **Move**, **New Folder**, viewer
  buttons and the progress of a regeneration.

## Playback, preview and archive checks

Use a hosted drive and your own files. The [codec table](formats.md#video-and-audio-codecs) must match
what you find.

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

Over real HTTPS with test files, in Safari on iPhone and Mac, Chrome, Firefox and Edge:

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

On a test installation with real Telegram:

- [ ] **Files in parts:** upload a file above 2000 MiB, or with a lower **File split size**, download it, and
  compare the SHA-256 checksum.
- [ ] **Speed limits:** change **Upload from server** and **Download to server** during a transfer. They work
  at once.
- [ ] **Interrupted uploads:** break off a file and a folder, choose the originals again in **Transfers**, and
  check that TGDrive does not send the bytes again that it had.
- [ ] **Restart in the middle:** restart the server during a browser upload that is still arriving, a URL or
  torrent import, and an archive or PDF job. Uploads go on and store each file once. The rest shows
  **Failed**, gives its disk space back, and works after a new start. Saved files stay.
- [ ] **What you see:** the panel on the desktop, the status row on the phone, and the pages, filters and
  **Clear history** in **Transfers**.

## Owner-run bot import checklist

With a test bot, private channel and drive:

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

For drives that already ran a 2.3 test build from `dev`. You do not need to change anything: TGDrive now
chooses its sizes from the CPU cores and memory of your server.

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

Links that you already sent keep working. **Shared Links** now has a tab for **Share Links** and one for
**Download Links**. A new Download Link still ends after 1 day unless you choose another time.

#### Public demos

With `DEMO_MODE=true`, visitors now enter without a password. To keep asking them for
`ADMIN_PASSWORD`, set `DEMO_OPEN=false` before you update. Drives without demo mode do
not change. [Public demo mode](configuration.md#public-demo-mode)

#### Thumbnails, posters and storyboards

**Files from v2.2 get no new pictures by themselves,** because making them loads the files from Telegram
again. Until then they show an old cached picture or an icon. Start it when it suits you:
[Regenerate](thumbnails.md#rebuild-existing-thumbnails). The pictures are now stored encrypted in your
channel. Replaced ones stay there as unused messages.

<a name="telegram-bot-in-v23"></a>

#### Telegram bot in v2.3

- **The Main Bot needs rights in the storage channel.** Without **Post Messages** and **Delete Messages**
  it stays off, and **Connections** shows why. It starts by itself once you fix them.
- **A value saved on the website wins.** `MAIN_BOT_TOKEN` and `TELEGRAM_ADMIN_IDS` count only until you
  first save the bot in **Connections** or the users in **Settings → Bot imports**.
- **A restored drive starts with the bot off.** Turn it on in **Connections** when that drive should
  receive files.
- **Files sent while TGDrive was off are imported** once the bot is back. Files sent while you had turned
  the bot off are not.
- **One progress message and one summary** replace the answer to each file. Use **Cancel remaining** and
  **Retry failed** there, or reply to a file with **/cancel**.
- **Fewer temporary copies.** Encrypted imports put one into the channel only for files of 20 MiB or more,
  and you can turn them off.
