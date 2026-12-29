# Status and roadmap

[Docs home](README.md) · [What's new in v2.3](whats-new.md) · [Architecture](architecture.md)

TGDrive is a drive for one owner on one server. Here is what was tested, what is still open, and
what it can't do. What it can do is in the [gallery](showcase.md) and the [guides](README.md#use-your-drive).

**On this page:** [Before public release](#before-public-release) ·
[Known correctness and recovery gaps](#known-correctness-and-recovery-gaps) ·
[Next improvements](#next-improvements)

<a name="what-works-now"></a>

## Before public release

v2.3 is not published yet. [How a release is made](release.md)

Checked in December 2026 with builds of v2.3, on a rented server with real Telegram accounts:

| Checked | Result |
| --- | --- |
| Update from v2.0.0, v2.1.0 and v2.2.0, with three forced stops each | All 310 items of the test drive kept |
| Update between v2.3 builds with six forced stops, and going back | All 1,050 items kept |
| **Restore drive** into an empty MongoDB | All 1,043 items restored |
| Start with a wrong `ENCRYPTION_KEY` | TGDrive names the key as the reason and changes nothing. With the original key, it finds the backup |
| Restart while 100 accepted files wait for Telegram | [Each file stored once](benchmarks/README.md#restart-during-uploads) |
| Upload and download of an encrypted 1 GiB file, and jumps inside it | [Checksums equal](benchmarks/README.md#large-download), [no errors](benchmarks/README.md#seeking-first-byte) |
| WebDAV with rclone, copying, syncing and mounting | 16 of 16 checks passed |
| Hosting and updates with Coolify, and HTTPS through a proxy on the same server | Work; the data was kept |

Still to check with real accounts and devices:

- [ ] Fresh installs from the release commit on Windows, macOS and Linux, and on a server.
- [ ] Restore a v2.2 backup file into this version, also on a server with 512 MB.
- [ ] Recovery on real Telegram: a replacement main channel, revoked bot access, and a stop
  during the activation of a restore.
- [ ] Denied pin permission on real Telegram, then its repair and a restart. The intended
  restore point must be found with MongoDB gone.
- [ ] Encrypted Bot Imports of real chats, the encryption switch, and the
  [speed with and without temporary copies](benchmarks/README.md#comparisons-by-hand).
- [ ] An outage of several Telegram accounts for at least 30 minutes.
- [ ] WebDAV from real Windows and macOS computers.
- [ ] [Physical phones and Safari](release.md#owner-run-device-checklist), and
  [playback on real devices](release.md#playback-preview-and-archive-checks).
- [ ] The app port of a hosted drive can't be reached from outside.
- [ ] Speed with a Premium account, ARM servers and other hosting platforms. The images for
  ARM64 are built and started in CI, but not tested on an ARM server with a real drive.
- [ ] Published image: architectures, source revision and access without an account.

## Known correctness and recovery gaps

| Area | Current limit |
| --- | --- |
| Sign-in | One password. No second factor, no sign-out after idle time, and no new password prompt before you change settings or download a backup. A restart resets the count of wrong passwords |
| Accounts | You can't remove, turn off or switch an account while transfers are pending or failed. Finish or cancel them first. Adding an account, or a new token for the same one, always works |
| Bot imports without encryption | If the database does not confirm a saved file, TGDrive can't tell what happened. Look into the drive before you send the file again. Encrypted imports settle this by themselves |
| Very large folders and searches | The first look into a very large folder takes longer, because TGDrive counts its items. A search ranks at most 1,000 matches |
| Recovery of a very large drive | Tested only up to about 1,000 items with real Telegram. Disk space, record sizes and the database set [limits](backup-recovery.md#how-backups-work) |
| Encryption | Files from v2.2 stay readable without a key in Telegram. A changed byte in a partial read is not detected. The server's own disk and memory are not protected. [Details](reference.md#stored-file-encryption) |
| Your own programs | Some answers and repeat protections last only until a restart, and errors have several formats. [What you can rely on](api.md) |
| Another storage channel | A new channel ID does not move files. It needs a [recovery](backup-recovery.md) |
| Emptying a drive | There is no button. [Start a new drive](backup-recovery.md#start-a-new-drive) instead |

Something does not work now? [Troubleshooting](operations.md#troubleshooting)

## Next improvements

- More devices, video formats and readers, checked on real hardware.
- Empty folders in browser uploads, and clearer help for an emergency restore.
- Several devices of one owner that change things at the same time.
- An export of all files, and real modification dates, if somebody needs them.

<a name="outside-the-current-scope"></a>

**Not planned:** several users, teams, separate drives in one installation, and several workers.
