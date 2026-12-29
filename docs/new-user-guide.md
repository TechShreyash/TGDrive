# How TGDrive works

[Docs home](README.md) · [Install TGDrive](setup.md) · [Use your drive](README.md#use-your-drive)

TGDrive shows your files like a normal drive, but stores them as messages in your private
Telegram channel. When you open a file, your server gets it from Telegram and sends it to you.

![You use a browser, a phone or rclone. Your TGDrive server encrypts every file before it leaves, and decrypts it when you open it. Telegram keeps the encrypted files, and MongoDB keeps names, folders and settings.](assets/readme/flow.webp)

**On this page:** [What TGDrive needs](#what-tgdrive-needs) ·
[Before your first important upload](#before-your-first-important-upload)

## What TGDrive needs

- **A private Telegram channel** holds your files. A large file is split into several messages. If you
  lose the channel, the files are gone, unless you have a
  [backup channel](backup-recovery.md#add-a-backup-channel).
- **MongoDB, a database,** knows the names, folders and share links, and which message belongs to which
  file. If you lose it, you [restore it from a backup](backup-recovery.md#restore-after-losing-mongodb).
- **Your computer or server** runs the website and passes the files through. If you lose it, you start
  TGDrive [on another one](operations.md#move-to-another-host).
- **The `ENCRYPTION_KEY`,** a long secret line, locks the files and the backups. If you lose it,
  nothing can help.

The drive and your share links work only while TGDrive runs.
[Computer or server?](hosting.md#local-computer-or-server)

<a name="keep-these-essentials-in-mind"></a>

## Before your first important upload

1. Read [things that surprise people](good-to-know.md). It takes four minutes.
2. [Make a backup](backup-recovery.md#make-a-backup-now) and
   [save it with your key](backup-recovery.md#what-to-save-outside-your-server) outside the
   server.
3. Keep your originals until **Transfers** says **Completed**. Keep a copy somewhere else of
   files that you can't replace.
4. Give nobody your password. For other people, [create a share link](guides/share.md): they
   see only that file or folder.

<a name="common-questions"></a>

More answers are in the [FAQ](faq.md).
