# Use TGDrive from a computer

[← Docs home](../README.md) · [Upload in the browser](upload.md) · [Files and folders](files.md)

WebDAV lets programs open, copy and sync your files without a browser: rclone,
Windows Explorer, macOS Finder and Linux file managers. It is **off** until you turn
it on.

**On this page:** [Turn it on](#turn-it-on) · [rclone](#rclone) ·
[Mount the drive](#mount-the-drive) · [Windows Explorer](#windows-explorer) ·
[macOS Finder](#macos-finder) · [Linux file managers](#linux-file-managers) ·
[What happens to your files](#what-happens-to-your-files) · [Limits](#limits) ·
[Problems](#problems)

| I want to… | Command or section |
| --- | --- |
| Connect rclone | `rclone config create …` in [rclone](#rclone) |
| Copy, sync, move or delete with rclone | The [commands](#rclone) |
| Use the drive like a local folder | `rclone mount …` in [Mount the drive](#mount-the-drive) |
| Connect without extra software | [Windows](#windows-explorer) · [macOS](#macos-finder) · [Linux](#linux-file-managers) |
| End the access of one computer | **Revoke** in **Settings → WebDAV** |
| Understand an error, such as `401` or `413` | [Problems](#problems) |

## Turn it on

1. Open **Settings → WebDAV** and turn on **Allow WebDAV connections**.
2. Under **App passwords**, enter a name such as `Laptop`. Turn on **Read-only** if
   the computer should not change anything. Choose **Create app password**.
3. Copy the password now. TGDrive shows it only once.
4. Connect with these details:

| Field | Value |
| --- | --- |
| Address | `https://drive.example.com/dav/` with your own name |
| User name | `tgdrive` (any name works) |
| Password | The app password. Your website password does not work here |

Create one password for each computer. **Revoke** one to end its access at once.
Anyone with an app password can read the whole drive, so keep it private.

> [!NOTE]
> WebDAV needs HTTPS, like the website sign-in. Plain HTTP works only when
> `COOKIE_SECURE=false`, and then others on the network can read the password.

## rclone

[rclone](https://rclone.org/) is the best choice for large copies, for syncing and
for a drive that many programs use. Set it up once, with your own address and password:

~~~bash
rclone config create tgdrive webdav \
  url=https://drive.example.com/dav/ vendor=owncloud user=tgdrive \
  encoding=Slash,BackSlash,Del,Ctl,LeftSpace,RightSpace,InvalidUtf8,Dot \
  pass=APP_PASSWORD --obscure
~~~

`vendor=owncloud` makes rclone send and compare file dates and checksums. If you set
rclone up with `vendor=other` before, run
`rclone config update tgdrive vendor=owncloud`.

| Task | Command |
| --- | --- |
| List files | `rclone ls tgdrive:Photos` |
| Upload a folder | `rclone copy ./Photos tgdrive:Photos --progress` |
| Download a folder | `rclone copy tgdrive:Photos ./Photos --progress` |
| See what a sync would do | `rclone sync ./Photos tgdrive:Photos --dry-run` |
| Make TGDrive equal to a folder | `rclone sync ./Photos tgdrive:Photos --progress` |
| Keep both sides equal | `rclone bisync ./Photos tgdrive:Photos --resync`, later without `--resync` |
| Compare by checksum | `rclone check ./Photos tgdrive:Photos` |
| Move or rename | `rclone moveto tgdrive:old.txt tgdrive:Docs/new.txt` |
| Copy inside the drive | `rclone copy tgdrive:Photos tgdrive:Archive/Photos` |
| Save the output of a program | `pg_dump mydb \| rclone rcat tgdrive:Backups/mydb.sql` |
| Delete a folder | `rclone purge tgdrive:Old` |

### What surprises people when they sync

**`sync` deletes.** Say you clean up `Photos` on your laptop and sync. The same photos
now disappear from TGDrive. Run it with `--dry-run` first. If it went wrong, the
photos are in Trash. Use `copy` if nothing should ever be deleted.

**Only real changes are sent.** rclone compares size and date. If only the date
differs, it compares checksums and corrects the date without sending the file.

**Files from before version 2.3, and files from a link, a bot, a torrent or an archive,
have no checksum.** Your first sync would send them again. If you know that they are the
same, add `--refresh-times` once: it only corrects their dates.

**A finished upload can still be on its way to Telegram.** Programs already see and
open the file. The website shows it when Telegram has it, so keep your original until
**Transfers** says **Completed**.

**Free space is always 1 PiB.** Telegram has no limit, but Windows and rclone want a
number. The number for used space is real.

### Mount the drive

~~~bash
mkdir -p ~/tgdrive
rclone mount tgdrive: ~/tgdrive --vfs-cache-mode full --dir-cache-time 1m
~~~

- `--vfs-cache-mode full` is needed for writing. rclone saves a file on your computer
  first and uploads it a few seconds after a program closes it. Keep rclone running
  until then.
- Add `--read-only` if you only read.
- On Windows, install [WinFsp](https://winfsp.dev/) and use a letter:
  `rclone mount tgdrive: T: --vfs-cache-mode full`.

## Windows Explorer

1. Open **This PC → Map network drive**. Enter `https://drive.example.com/dav/`,
   select **Connect using different credentials** and choose **Finish**.
2. Enter `tgdrive` and the app password.

Or run `net use T: https://drive.example.com/dav/ /user:tgdrive *` in a terminal.

Windows copies files up to **50 MB** only. To raise this to its maximum of 4 GB, set
`FileSizeLimitInBytes` under
`HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Services\WebClient\Parameters` to
`4294967295`, then restart the **WebClient** service. Use rclone for larger files.

## macOS Finder

Choose **Go → Connect to Server**, enter `https://drive.example.com/dav/`, then
`tgdrive` and the app password.

Finder adds small hidden files such as `.DS_Store` and `._photo.jpg`. They appear in
My Files. Use rclone if you do not want them.

## Linux file managers

- **GNOME Files:** open **Network** or **Other Locations** and connect to
  `davs://drive.example.com/dav/`.
- **KDE Dolphin:** enter `webdavs://drive.example.com/dav/` in the address bar.

## What happens to your files

- **Nothing is deleted permanently.** Files that a program deletes or overwrites move
  to Trash, and their share links end. Trash uses space until you empty it on the
  website, and a program that saves often leaves many old versions there.
- **Copying inside the drive** needs no download and no upload. If a very large folder
  takes longer than 50 seconds, **Transfers** shows the rest of the way.
- **A failed upload** shows **Failed** in **Transfers**, and the earlier file stays.
  Choose **Retry** there, or copy the file again.
- **An interrupted upload** starts again from the first byte. For very large files on
  a bad connection, the browser is better: it continues where it stopped.

## Limits

| Limit | Detail |
| --- | --- |
| Names | A name cannot start or end with a space, contain `\` or be longer than 255 characters. The `encoding` line above lets rclone keep such names, except long ones |
| Capital letters | `Report.txt` and `report.txt` cannot be in one folder. The second gets an error and never replaces the first |
| Repeated names | Very old drives can have two items with one name. Programs see one of them: a folder first, else the one with the smaller ID. Rename the other on the website |
| Empty files | Telegram cannot store them. TGDrive remembers up to 10,000 for programs. They do not appear on the website and are not in backups |
| Locks | TGDrive accepts them, because Windows and macOS need that, but does not enforce them |
| Dates | Files keep the date from your computer, in whole seconds. Folders show when they were created. My Files sorts by upload time |
| File size | The same [limit as in the browser](../reference.md#file-capacity-staging-and-work-limits). The server needs free space for the whole file |
| Public demo | Only for the demo administrator. Visitors cannot connect |

**Behind a proxy.** WebDAV sends a file in one request, not in pieces of 8 MiB like
the browser. Your proxy must allow large and long requests:

- nginx: `client_max_body_size 0` and `proxy_request_buffering off`.
- Traefik, also in Coolify, ends a request after 60 seconds.
  [Change one line](../setup.md#large-webdav-copies-on-coolify).
- Cloudflare: the free plan refuses requests above 100 MB. Use an address without the
  Cloudflare proxy for larger files.

**App passwords and backups.** Backups do not contain app passwords. After a recovery
on a new server, turn WebDAV on and create new ones.

## Problems

| Message | What to do |
| --- | --- |
| `404` for the address | Turn on WebDAV in Settings. Check that the address ends with `/dav/` |
| `401` | Use an app password, not the website password. Create a new one if it was revoked |
| `403` with “https” | Use the `https://` address. If you do, your proxy must send `X-Forwarded-Proto`, and TGDrive must [trust it](../setup.md#https-in-front-of-tgdrive) |
| `403` with “read-only” | Create a password without **Read-only** |
| `400` with “damaged” | The file changed on its way. Copy it again |
| `413` | The file is larger than your limit, or the proxy refused it |
| `429` | Too many wrong passwords. Wait five minutes. Programs that already work keep working |
| `503` | TGDrive starts, recovers or is busy with earlier uploads. Try again |
| `507` | The server has no free space for the file |

[API details](../api.md#webdav)
