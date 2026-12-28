# Use TGDrive from a computer

[← Docs home](../README.md) · [Upload in the browser](upload.md) · [Files and folders](files.md)

WebDAV lets programs open, copy and sync your files without a browser: rclone,
Windows Explorer, macOS Finder and Linux file managers. It is **off** until you turn
it on.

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
for a drive that many programs use.

Create the connection once. Replace the address and the password:

~~~bash
rclone config create tgdrive webdav \
  url=https://drive.example.com/dav/ vendor=other user=tgdrive \
  encoding=Slash,BackSlash,Del,Ctl,LeftSpace,RightSpace,InvalidUtf8,Dot \
  pass=APP_PASSWORD --obscure
~~~

`encoding` keeps names that TGDrive cannot store, such as a name that ends with a
space. rclone changes those characters on the way in and back on the way out.

| Task | Command |
| --- | --- |
| List files | `rclone ls tgdrive:Photos` |
| Upload a folder | `rclone copy ./Photos tgdrive:Photos --progress` |
| Download a folder | `rclone copy tgdrive:Photos ./Photos --progress` |
| Compare every byte | `rclone check ./Photos tgdrive:Photos --download` |
| Make TGDrive equal to a folder | `rclone sync ./Photos tgdrive:Photos --update --dry-run` |
| Move or rename | `rclone moveto tgdrive:old.txt tgdrive:Docs/new.txt` |
| Delete a folder | `rclone purge tgdrive:Old` |

`sync` also removes files that the source does not have. Check the list from
`--dry-run`, then run it without that option.

TGDrive shows the upload time of a file, not the time from your computer. Without
`--update`, rclone compares only sizes and misses a change that keeps the size. With
it, rclone sends a file again when your copy is newer.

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

If a program gets error `411`, it does not tell the size of a file before it sends
it. TGDrive needs the size. Use rclone.

## What happens to your files

- **Uploads.** An upload is done for your program when TGDrive has received and saved
  the whole file. TGDrive then sends it to Telegram. **Transfers** shows the progress.
  Until it ends, WebDAV already lists and opens the file, and My Files shows it when
  Telegram has it. Keep your original until **Transfers** says **Completed**.
- **A failed upload** shows **Failed** in **Transfers** and disappears from the WebDAV
  list. Choose **Retry** there, or copy the file again.
- **An interrupted upload** leaves nothing behind. The program must send the file
  again from the start. For very large files on a bad connection, the browser is
  better: it continues where it stopped.
- **Overwriting** keeps the old file until the new one is stored. Then the old one
  moves to Trash.
- **Deleting** moves to Trash. Nothing is deleted permanently through WebDAV. Moving
  a file to Trash ends its share links, also when a program overwrites it.
- **Trash uses space** until you empty it on the website. A program that saves often
  leaves many old versions there.

## Limits

| Limit | Detail |
| --- | --- |
| Names | A name cannot start or end with a space, contain `\` or be longer than 255 characters |
| Capital letters | `Report.txt` and `report.txt` cannot be in one folder. The second gets an error and never replaces the first |
| Repeated names | Very old drives can have two items with one name. Programs see one of them: a folder first, else the one with the smaller ID. Rename the other on the website |
| Empty files | Telegram cannot store them. TGDrive remembers up to 10,000 for programs. They do not appear on the website and are not in backups |
| Copying on the server | Not available. A program downloads and uploads the file instead. Add `--disable copy` to rclone when both sides are TGDrive |
| Locks | TGDrive accepts them, because Windows and macOS need that, but does not enforce them |
| File times | The upload time. Times from your computer are not kept |
| File size | The same [limit as in the browser](../reference.md#file-capacity-staging-and-work-limits). The server needs free space for the whole file |
| Public demo | WebDAV is not available |

**Behind a proxy.** WebDAV sends a file in one request, not in pieces of 8 MiB like
the browser. Your proxy must allow large and long requests:

- nginx: `client_max_body_size 0` and `proxy_request_buffering off`.
- Traefik, also in Coolify: version 3 ends a request after 60 seconds by default. Set
  `--entrypoints.https.transport.respondingTimeouts.readTimeout=0` for the entry point
  that you use.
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
| `411` | The program does not send the file size. Use rclone |
| `413` | The file is larger than your limit, or the proxy refused it |
| `429` | Too many wrong passwords. Wait five minutes. Programs that already work keep working |
| `503` | TGDrive starts, recovers or is busy with uploads in this folder. Try again |

[API details](../api.md#webdav)
