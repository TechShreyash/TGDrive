# Use TGDrive as a drive on your computer or phone

[← Docs home](../README.md) · [Upload in the browser](upload.md) · [Files and folders](files.md)

With WebDAV, a common way for programs to reach files on a server, TGDrive appears like a normal
disk on your device. You can also copy and sync whole folders with it. To show it like this is called to **mount** it.

**First [turn it on](#turn-it-on), then choose your device:**

| Your device | The recommended way | Without extra software |
| --- | --- | --- |
| **[Windows](#windows)** | [A drive letter with rclone](#a-drive-letter-with-rclone-recommended) | [File Explorer](#file-explorer) |
| **[macOS](#macos)** | [A folder in Finder with rclone](#a-folder-in-finder-with-rclone-recommended) | [Finder](#finder) |
| **[Linux](#linux)** | [A folder with rclone](#a-folder-with-rclone-recommended) | [GNOME Files, Dolphin, davfs2](#file-managers-and-davfs2) |
| **[Android](#android)** | [Copy photos with rclone](#copy-photos-with-rclone-recommended) | [An app to browse your files](#browse-your-files-in-an-app) |
| **[iPhone and iPad](#iphone-and-ipad)** | The TGDrive website | |

**On this page:** [Turn it on](#turn-it-on) · [Windows](#windows) · [macOS](#macos) ·
[Linux](#linux) · [Android](#android) · [iPhone and iPad](#iphone-and-ipad) ·
[Copy and sync with rclone](#copy-and-sync-with-rclone) ·
[What happens to your files](#what-happens-to-your-files) · [Problems](#problems) ·
[Limits](#limits)

**What was tested with TGDrive so far:** on Linux, rclone 1.76 (copying and both ways to mount), davfs2 1.7.3,
and the tools of GNOME (gio 1.57), KDE (kioclient 6.13) and cadaver. On Windows 11, rclone 1.76 showed the drive
as T: in File Explorer. For File Explorer and Finder **without rclone**, a test sent the same requests that they
send, but nobody has tried them on a real computer yet. Android was not tested at
all. [Tell us how it went](https://t.me/TechZBots_Support).

## Turn it on

Does somebody else run the drive? Ask them for an app password and its address. If you run it yourself:

1. In TGDrive, open **Settings → WebDAV** (on a phone, tap **More** first) and turn on **Allow WebDAV connections**.
2. Under **App passwords**, enter a name such as `Laptop`. Turn on **Read-only** if the device
   should not change anything. Optionally choose a **Folder** to limit this app password to one
   folder and its subfolders (mounted as `/dav/`). Choose **Create app password**.
3. Copy the password now. TGDrive shows it only once.

You now have the three things that every program asks for:

- **Address:** the page shows it, such as `https://drive.example.com/dav/`. If TGDrive runs on the
  same computer, it is `http://127.0.0.1:8000/dav/`. **In all commands below, put your own address
  in place of `https://drive.example.com/dav/`.**
- **User name:** `tgdrive`
- **Password:** the app password. In the commands, put it in place of `APP_PASSWORD`. Your website
  password does not work here.

An app password opens the whole drive unless you scope it to one folder. If you scope it to a
folder, that folder appears as `/dav/`, renames and moves keep working, and access is blocked if
the folder is moved to Trash or deleted. Keep each app password private and create one for each
device. If you lose the device, choose **Revoke** there, and its access ends at once.

WebDAV uploads and large WebDAV folder copies appear on the **Transfers** page and in **Transfer
history** labeled `WebDAV · <App password name>`, and you can search history by `webdav` or the
app password name.

> [!NOTE]
> `http://127.0.0.1:8000/dav/` works only on the computer that runs TGDrive. From any other device, the
> address must begin with `https://`, like the website. Otherwise others on the network can read the password.

<a id="rclone"></a>
<a id="mount-the-drive"></a>

## Windows

### A drive letter with rclone (recommended)

[rclone](https://rclone.org/) is a free program for files on servers. With it, TGDrive becomes the
drive **T:** in File Explorer, also for large files.

1. **Install it.** Open **PowerShell** from the Start menu, not as administrator, and type:

   ~~~powershell
   winget install Rclone.Rclone
   winget install WinFsp.WinFsp
   ~~~

   Type **Y** if it asks you to accept terms, and choose **Yes** if Windows asks for permission.
   [WinFsp](https://winfsp.dev/) lets rclone show a drive letter. Then close PowerShell and open it
   again, so that it finds the new programs.
2. **Connect it to TGDrive.** Copy this long line into Notepad. Change two things: your address and
   `APP_PASSWORD`. Then copy it into PowerShell and press **Enter**. Did you make a mistake? Correct the line and
   use it again. If it works, rclone shows the settings that it saved. Close Notepad without saving.

   ~~~powershell
   rclone config create tgdrive webdav url=https://drive.example.com/dav/ vendor=owncloud user=tgdrive encoding=Slash,BackSlash,Del,Ctl,LeftSpace,RightSpace,InvalidUtf8,Dot pass=APP_PASSWORD --obscure
   ~~~

3. **Test it.** This shows your files and folders. If your drive is still empty, it shows nothing, but no
   error either:

   ~~~powershell
   rclone lsf tgdrive:
   ~~~

4. **Show it as drive T:**

   ~~~powershell
   rclone mount tgdrive: T: --vfs-cache-mode full --dir-cache-time 1m
   ~~~

   PowerShell says that the service has started, and then nothing more. A line about `symlinks not supported`
   does no harm. Open **This PC** in File Explorer: T: is
   there. Keep the PowerShell window open, because the drive goes away with it. **Ctrl+C** ends it. Do you use T:
   already? Take another letter, here and below. [What the options mean](#what-the-options-mean)
5. **Does TGDrive run on this same computer?** Then make [TGDrive start by
   itself](../setup.md#start-tgdrive-by-itself) first. Otherwise T: stays empty after a restart.
6. **Start it from the Start menu, without a window.** Press **Ctrl+C** first, then paste these lines. They
   add **TGDrive** and **TGDrive stop** to your Start menu:

   ~~~powershell
   $shell = New-Object -ComObject WScript.Shell
   $programs = [Environment]::GetFolderPath('Programs')
   $link = $shell.CreateShortcut("$programs\TGDrive.lnk")
   $link.TargetPath = "$env:SystemRoot\System32\conhost.exe"
   $link.Arguments = "`"$((Get-Command rclone).Source)`" mount tgdrive: T: --vfs-cache-mode full --dir-cache-time 1m --no-console"
   $link.Save()
   $link = $shell.CreateShortcut("$programs\TGDrive stop.lnk")
   $link.TargetPath = "$env:SystemRoot\System32\conhost.exe"
   $link.Arguments = '--headless powershell.exe -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq ''rclone.exe'' -and $_.CommandLine -like ''*mount tgdrive:*'' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"'
   $link.Save()
   ~~~

   Press the **Windows** key, type `TGDrive` and press **Enter**. T: appears after a few seconds. **TGDrive
   stop** removes it. Let uploads finish first: rclone sends the rest only when you start TGDrive again.
7. **Do you want T: each time you sign in?** This line puts a copy of the shortcut into your Startup folder:

   ~~~powershell
   Copy-Item "$([Environment]::GetFolderPath('Programs'))\TGDrive.lnk" ([Environment]::GetFolderPath('Startup'))
   ~~~

   To undo this, press **Windows+R**, type `shell:startup` and delete **TGDrive** there.

**Does a window stay open with your older shortcut?** Do steps 6 and 7 again. They replace it.

**T: does not come back after a restart?** Wait a minute or two. The shortcut hides all messages. Open PowerShell and type the command from step 4: now
you see what is wrong.

> [!IMPORTANT]
> A file that you save on T: first waits on your computer, and rclone uploads it a few seconds later. **Copy
> important files to T:, don't move them,** and keep the original until [**Transfers**](transfers.md) on the
> website says **Completed** for this file.

**Copy a folder without a drive letter.** This is the fastest way for many files. `copy` deletes nothing, but
it replaces a file of the same name if the content differs:

~~~powershell
rclone copy "$HOME\Pictures" tgdrive:Pictures --progress
rclone copy tgdrive:Pictures "$HOME\Pictures" --progress
~~~

The first line uploads, the second one downloads. In TGDrive, the replaced file goes to Trash. On your
computer, it is gone. [More commands](#copy-and-sync-with-rclone)

<a id="windows-explorer"></a>

### File Explorer

This needs no extra program, but it needs an `https://` address, and copies files **up to 50 MB**
only.

1. Open **This PC → Map network drive**. Enter `https://drive.example.com/dav/`, select **Connect
   using different credentials** and choose **Finish**.
2. Enter `tgdrive` and the app password.

Or type `net use T: https://drive.example.com/dav/ /user:tgdrive *` in PowerShell.

<details>
<summary>Raise the limit of 50 MB to 4 GB</summary>

4 GB is the most that Windows can do here. For larger files, use rclone.

1. Open the **Registry Editor** and go to
   `HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Services\WebClient\Parameters`.
2. Set `FileSizeLimitInBytes` to the decimal value `4294967295`.
3. Restart the service **WebClient**, or the computer.

</details>

## macOS

### A folder in Finder with rclone (recommended)

[rclone](https://rclone.org/) is a free program for files on servers. With it, TGDrive becomes a
folder on your Mac, also for large files.

1. **Install it.** Open **Terminal** and type the line below. It asks for the password of your Mac.
   Do not use Homebrew here: according to rclone, its version can't mount.

   ~~~bash
   sudo -v ; curl https://rclone.org/install.sh | sudo bash
   ~~~

2. **Connect it to TGDrive.** Put your address and your app password into this command first:

   ~~~bash
   rclone config create tgdrive webdav \
     url=https://drive.example.com/dav/ vendor=owncloud user=tgdrive \
     encoding=Slash,BackSlash,Del,Ctl,LeftSpace,RightSpace,InvalidUtf8,Dot \
     pass=APP_PASSWORD --obscure
   ~~~

3. **Test it.** This shows your files and folders. If your drive is still empty, it shows nothing, but no
   error either:

   ~~~bash
   rclone lsf tgdrive:
   ~~~

4. **Show it as a folder:**

   ~~~bash
   mkdir -p ~/tgdrive
   rclone nfsmount tgdrive: ~/tgdrive --vfs-cache-mode full --dir-cache-time 1m
   ~~~

   In Finder, open your home folder (**Go → Home**): `tgdrive` is there. Keep Terminal open, because
   the drive goes away with it. **Ctrl+C** ends it. `nfsmount` uses a part of macOS and needs no
   other software. [What the options mean](#what-the-options-mean)
5. **Start it by itself when you sign in.** Press **Ctrl+C** first, then paste all of this at once:

   ~~~bash
   mkdir -p ~/Library/LaunchAgents
   cat > ~/Library/LaunchAgents/tgdrive.plist <<END
   <?xml version="1.0" encoding="UTF-8"?>
   <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
   <plist version="1.0">
   <dict>
     <key>Label</key><string>tgdrive</string>
     <key>ProgramArguments</key>
     <array>
       <string>$(command -v rclone)</string>
       <string>nfsmount</string>
       <string>tgdrive:</string>
       <string>$HOME/tgdrive</string>
       <string>--vfs-cache-mode</string><string>full</string>
       <string>--dir-cache-time</string><string>1m</string>
     </array>
     <key>RunAtLoad</key><true/>
     <key>KeepAlive</key><true/>
   </dict>
   </plist>
   END
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/tgdrive.plist
   ~~~

   To undo this, type `launchctl bootout gui/$(id -u)/tgdrive` and
   `rm ~/Library/LaunchAgents/tgdrive.plist`.

   **Does TGDrive run on this same Mac?** Then it must start by itself too: [Start TGDrive by
   itself](../setup.md#start-tgdrive-by-itself).

> [!IMPORTANT]
> A file that you save there first waits on your Mac, and rclone uploads it a few seconds later. **Copy
> important files, don't move them,** and keep the original until [**Transfers**](transfers.md) on the website
> says **Completed** for this file.

**Copy a folder without mounting.** This is the fastest way for many files. `copy` deletes nothing, but
it replaces a file of the same name if the content differs:

~~~bash
rclone copy ~/Pictures tgdrive:Pictures --progress
rclone copy tgdrive:Pictures ~/Pictures --progress
~~~

The first line uploads, the second one downloads. In TGDrive, the replaced file goes to Trash. On your
computer, it is gone. [More commands](#copy-and-sync-with-rclone)

<a id="macos-finder"></a>

### Finder

This needs no extra program. In Finder, choose **Go → Connect to Server**, enter
`https://drive.example.com/dav/`, then `tgdrive` and the app password.

Finder adds small hidden files such as `.DS_Store` and `._photo.jpg`. They appear in **My Files**.

## Linux

### A folder with rclone (recommended)

[rclone](https://rclone.org/) is a free program for files on servers. With it, TGDrive becomes a
folder on your computer, also for large files.

1. **Install it,** and FUSE, the part of Linux that shows it as a folder. On Debian and Ubuntu:

   ~~~bash
   sudo apt install fuse3 curl unzip
   curl https://rclone.org/install.sh | sudo bash
   ~~~

   On another Linux, install the package `fuse3` with its own package manager.
2. **Connect it to TGDrive.** Put your address and your app password into this command first:

   ~~~bash
   rclone config create tgdrive webdav \
     url=https://drive.example.com/dav/ vendor=owncloud user=tgdrive \
     encoding=Slash,BackSlash,Del,Ctl,LeftSpace,RightSpace,InvalidUtf8,Dot \
     pass=APP_PASSWORD --obscure
   ~~~

3. **Test it.** This shows your files and folders. If your drive is still empty, it shows nothing, but no
   error either:

   ~~~bash
   rclone lsf tgdrive:
   ~~~

4. **Show it as a folder:**

   ~~~bash
   mkdir -p ~/tgdrive
   rclone mount tgdrive: ~/tgdrive --vfs-cache-mode full --dir-cache-time 1m
   ~~~

   Open `tgdrive` in your home folder. Keep the terminal open, because the drive goes away with it.
   **Ctrl+C** ends it. [What the options mean](#what-the-options-mean)
5. **Start it by itself when you sign in.** Press **Ctrl+C** first, then paste all of this at once:

   ~~~bash
   mkdir -p ~/.config/systemd/user
   cat > ~/.config/systemd/user/tgdrive.service <<END
   [Unit]
   Description=TGDrive as a folder

   [Service]
   Type=notify
   ExecStart=$(command -v rclone) mount tgdrive: %h/tgdrive --vfs-cache-mode full --dir-cache-time 1m
   Restart=on-failure
   RestartSec=10

   [Install]
   WantedBy=default.target
   END
   systemctl --user daemon-reload
   systemctl --user enable --now tgdrive
   ~~~

   To undo this, type `systemctl --user disable --now tgdrive`.

   **Does TGDrive run on this same computer?** Then it must start by itself too: [Start TGDrive by
   itself](../setup.md#start-tgdrive-by-itself).

> [!IMPORTANT]
> A file that you save there first waits on your computer, and rclone uploads it a few seconds later. **Copy
> important files, don't move them,** and keep the original until [**Transfers**](transfers.md) on the website
> says **Completed** for this file.

**Copy a folder without mounting.** This is the fastest way for many files. `copy` deletes nothing, but
it replaces a file of the same name if the content differs:

~~~bash
rclone copy ~/Pictures tgdrive:Pictures --progress
rclone copy tgdrive:Pictures ~/Pictures --progress
~~~

The first line uploads, the second one downloads. In TGDrive, the replaced file goes to Trash. On your
computer, it is gone. [More commands](#copy-and-sync-with-rclone)

<a id="linux-file-managers"></a>

### File managers and davfs2

These need an `https://` address. The user name is `tgdrive`, and the password is the app password. They do not
keep [the date of a file](#limits).

**GNOME Files:** open **Network** or **Other Locations** and connect to `davs://tgdrive@drive.example.com/dav/`.
In a terminal:

~~~bash
gio mount davs://tgdrive@drive.example.com/dav/
gio copy photo.jpg davs://tgdrive@drive.example.com/dav/
gio mount -u davs://tgdrive@drive.example.com/dav/
~~~

The last line disconnects it.

**KDE Dolphin:** enter `webdavs://tgdrive@drive.example.com/dav/` in the address bar. In a terminal:

~~~bash
kioclient copy photo.jpg webdavs://tgdrive@drive.example.com/dav/
~~~

**davfs2,** for a folder without rclone. On Debian and Ubuntu:

~~~bash
sudo apt install davfs2
sudo mkdir -p /mnt/tgdrive
sudo mount -t davfs https://drive.example.com/dav/ /mnt/tgdrive
~~~

It asks for the user name and the password. Only `root` can write there. To write as yourself, add
`-o uid=$(id -u)` after `davfs`. This disconnects it, and waits until all files are sent:

~~~bash
sudo umount /mnt/tgdrive
~~~

- **Without questions:** add the line `https://drive.example.com/dav/ tgdrive APP_PASSWORD` to
  `/etc/davfs2/secrets`. Only `root` may read this file: `sudo chmod 600 /etc/davfs2/secrets`.
- **The folder can't be listed?** Version 1.7.1, which Debian 13 has, can't do it on the newest Linux kernels,
  such as 7.3. Version 1.7.3 can. `mount.davfs -V` shows yours.
- **Very long names** fail. 244 characters worked, about 250 did not.

## Android

**You only want to look at your files, or upload some?** Open the TGDrive website in the browser of your phone. You
need nothing else. What follows is for copying many photos again and again, or for using another app.

### Copy photos with rclone (recommended)

One command copies all new photos of your camera to TGDrive. You type it again whenever you want. It takes some
patience to set up, because it runs in a **terminal**, an app where you type commands. Android does not allow rclone
to show TGDrive as a folder.

1. **Install the terminal app Termux.** Open [its page on F-Droid](https://f-droid.org/packages/com.termux/), a shop
   for free apps, and tap **Download APK**. Open the file. Android asks if your browser may install apps: allow it.
2. **Install rclone.** Open Termux, type the first line and press **Enter**. If it asks something, type `y` and press
   **Enter**. When it is finished, type the second line, and allow Termux to read your files:

   ~~~bash
   pkg install rclone
   ~~~

   ~~~bash
   termux-setup-storage
   ~~~

3. **Connect it to TGDrive.** Copy this into a notes app first. There, change your address and `APP_PASSWORD`: then
   copy the whole text into Termux (hold your finger on the screen, **Paste**) and press **Enter**.

   ~~~bash
   rclone config create tgdrive webdav \
     url=https://drive.example.com/dav/ vendor=owncloud user=tgdrive \
     encoding=Slash,BackSlash,Del,Ctl,LeftSpace,RightSpace,InvalidUtf8,Dot \
     pass=APP_PASSWORD --obscure
   ~~~

   Did you make a mistake? Correct the text and paste it again. Then delete it from the notes app.
4. **Test it.** This shows your files and folders, or nothing if your drive is still empty. An error means that the address or
   the password is wrong:

   ~~~bash
   rclone lsf tgdrive:
   ~~~

5. **Copy your photos,** best over Wi-Fi. `dcim` is the folder of the camera. Give each phone its own folder, here
   `Phone-Anna`: two phones in one folder can replace each other's photos.

   ~~~bash
   termux-wake-lock
   rclone copy ~/storage/dcim tgdrive:Phone-Anna --progress
   termux-wake-unlock
   ~~~

   The lines with `wake-lock` let it go on while the screen is off. It is finished when the sign `$` appears again. If it
   was interrupted, type it again: photos that are already there are not sent twice.

**Next time,** open Termux and type only the last block. The key **↑** above the keyboard brings back earlier commands.

- **Keep the photos on your phone** until [**Transfers**](transfers.md) on the website says **Completed** for them.
- **Other pictures,** such as those of a messenger, are not in `dcim`. Look in `~/storage/pictures` and
  `~/storage/downloads`, and copy them with the same command.
- `copy` deletes nothing in TGDrive when you delete a photo on the phone.

### Browse your files in an app

**[Material Files](https://github.com/zhanghai/MaterialFiles)** is a free file manager, in Google Play and on F-Droid.
In its menu, add a storage of the type **WebDAV**. If it asks for the parts of the address one by one, they are:
protocol `https`, host `drive.example.com`, no special port, and path `/dav/`. The user name is `tgdrive`, and the
password is an app password. Create a new one for this app.

[Round Sync](https://github.com/newhinton/Round-Sync) is rclone with buttons instead of commands. Its newest version
came to F-Droid in January 2025.

## iPhone and iPad

Use the TGDrive website in Safari. Apple's **Files** app can't open WebDAV addresses. If you want an
app, [Owlfiles](https://apps.apple.com/app/id510282524) says that it can open them: it needs your
address, `tgdrive` and the app password.

## Copy and sync with rclone

These commands are the same on every system. On Windows, write folders like `"$HOME\Pictures"`.

| Task | Command |
| --- | --- |
| Upload a folder | `rclone copy ./Photos tgdrive:Photos --progress` |
| Download a folder | `rclone copy tgdrive:Photos ./Photos --progress` |
| See what a sync would do | `rclone sync ./Photos tgdrive:Photos --dry-run` |
| Make TGDrive equal to a folder | `rclone sync ./Photos tgdrive:Photos --progress` |
| Keep both sides equal | `rclone bisync ./Photos tgdrive:Photos --resync`, later without `--resync` |
| List files | `rclone ls tgdrive:Photos` |
| Compare by checksum | `rclone check ./Photos tgdrive:Photos` |
| Move or rename | `rclone moveto tgdrive:old.txt tgdrive:Docs/new.txt` |
| Copy inside the drive | `rclone copy tgdrive:Photos tgdrive:Archive/Photos` |
| Save the output of a program | `pg_dump mydb \| rclone rcat tgdrive:Backups/mydb.sql` |
| Delete a folder | `rclone purge tgdrive:Old` |

### What surprises people when they sync

**`sync` deletes.** Say you clean up `Photos` on your laptop and sync. The same photos
now disappear from TGDrive. Run it with `--dry-run` first. If it went wrong, the
photos are in Trash. Use `copy` if nothing should ever be deleted.

**Only real changes are sent.** rclone compares size and date. If only the date differs, it compares
checksums, a kind of fingerprint of the content, and corrects the date without sending the file.

**Files from before version 2.3, and files from a link, a bot, a torrent or an archive,
have no checksum.** Your first sync would send them again. If you know that they are the
same, add `--refresh-times` once: it only corrects their dates.

### What the options mean

- `vendor=owncloud` makes rclone send and compare file dates and checksums. If you set rclone up with
  `vendor=other` before, type `rclone config update tgdrive vendor=owncloud`.
- `encoding=…` lets rclone keep names that TGDrive does not allow, such as one that ends with a space.
- `--obscure` stores the password so that nobody reads it by chance. It is not real protection, so
  keep rclone's settings file private.
- `--vfs-cache-mode full` is needed for writing. rclone saves a file on your computer first and
  uploads it a few seconds after a program closes it. Keep rclone running until then.
- `--dir-cache-time 1m` shows files that you add on the website or on another device after a minute at
  most.
- `--read-only` is for you if you only want to read. Add it to the mount command.
- `--progress` shows how far a copy is.

## What happens to your files

- **You can edit files as usual.** Open a text file or a document from the mounted folder, change it and save.
  Telegram cannot change a part of a stored file, so the whole file goes up again and takes the place of the
  old one. That is quick for a text file. For a file of 5 GB, a small change means 5 GB of upload. With rclone,
  the upload begins a few seconds after your program closes the file. The TGDrive website shows text, but cannot
  edit it.
- **Nothing is deleted permanently.** Files that a program deletes or overwrites move
  to Trash, and their share links end. Trash uses space until you empty it on the
  website, and a program that saves often leaves many old versions there.
- **A finished upload can still be on its way to Telegram.** Programs already see and
  open the file. The website shows it when Telegram has it, so keep your original until
  **Transfers** says **Completed**.
- **A failed upload** shows **Failed** in **Transfers**, and the earlier file stays.
  Choose **Retry** there, or copy the file again.
- **An interrupted upload** starts again from the first byte. For very large files on
  a bad connection, the browser is better: it continues where it stopped.
- **Copying inside the drive** needs no download and no upload with `rclone copy`, GNOME and KDE. If a very
  large folder takes longer than 50 seconds, **Transfers** shows the rest of the way. In a folder that rclone
  or davfs2 shows, `cp` downloads every file and uploads it again.
- **Two programs, one file.** A program can lock a file while you edit it, as Windows, macOS and davfs2 do. Others can
  still read it, but not save over it. rclone does not lock, but it can't replace a locked file either. The
  website and the API do not know these locks and can always change the file.
- **Free space is always 1 PiB.** Telegram has no limit, but Windows and rclone want a number. The
  number for used space is real.
- **Backups do not contain app passwords.** After a recovery on a new server, turn WebDAV on and
  create new ones.

## Problems

| Message | What to do |
| --- | --- |
| The drive or folder is missing after a restart | TGDrive must run first. Then type the mount command by hand: it shows what is wrong |
| `401` | Use an app password, not the website password. Create a new one if it was revoked |
| `404` for the address | Turn on WebDAV in **Settings**. Check that the address ends with `/dav/` |
| `403` with “https” | Use the `https://` address. If you do, your proxy must send `X-Forwarded-Proto`, and TGDrive must [trust it](../setup-server.md#6-give-your-drive-an-https-address) |
| `403` with “read-only” | Create a password without **Read-only** |
| `413` | The file is larger than your limit, or [the proxy](#behind-a-proxy) refused it |
| A large upload stops after about 60 seconds | [The proxy](#behind-a-proxy) ended it |
| `503` | TGDrive starts, recovers or is busy with earlier uploads. Try again |
| `423` | Another program has the file open. Close it there. If that program crashed, wait ten minutes |
| `412` | Somebody changed the file while your computer slept, or TGDrive restarted while you had it open. Save yours under another name |
| `507` | The server has no free space for the file |
| `429` | Five wrong passwords came from your address. Wait five minutes. Programs that already work keep working |
| `400` with “damaged” | The file changed on its way. Copy it again |

### Behind a proxy

A proxy is the program on your server that provides the `https://` address. WebDAV sends a file in one
request, not in pieces of 8 MiB like the browser, so the proxy must allow large and long requests:

- **nginx:** use [these lines](../setup-server.md#6-give-your-drive-an-https-address).
- **Traefik,** also in Coolify, ends a request after 60 seconds.
  [Change one line](../setup-coolify.md#large-webdav-copies).
- **Cloudflare:** the free plan refuses requests above 100 MB. Use an address without the
  Cloudflare proxy for larger files.

## Limits

- **File size.** The same [limit as in the
  browser](../reference.md#file-capacity-staging-and-work-limits). The server needs free space for the
  whole file.
- **Names.** A name cannot start or end with a space, contain `\` or be longer than 255 characters. The
  `encoding` option above lets rclone keep such names, except long ones.
- **Capital letters.** `Report.txt` and `report.txt` cannot be in one folder. The second gets an error
  and never replaces the first.
- **Empty files.** Telegram cannot store them. TGDrive remembers up to 10,000 for programs. They do not
  appear on the website and are not in backups.
- **Dates.** With rclone, files keep the date from your computer, in whole seconds. File Explorer sends it too.
  Finder, GNOME, KDE and davfs2 do not: there, a file gets the time of its upload. Folders show when they were
  created. **My Files** sorts by upload time.
- **Repeated names.** Very old drives can have two items with one name. Programs see one of them: a
  folder first, else the one with the smaller ID. Rename the other on the website.
- **Locks** end after ten minutes unless the program renews them, and when TGDrive restarts. Did your computer sleep
  with a file open? You can still save it within 24 hours if nobody else has changed or opened it for editing
  meanwhile. One app password can have 10,000 locks at a time.
- **Public demo.** Only the demo administrator can connect, not visitors.

[API details](../api.md#webdav)
