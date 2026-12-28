# TGDrive basics

[Docs home](README.md) · [Set up TGDrive](setup.md) · [Use TGDrive](README.md#use-tgdrive)

TGDrive shows your files like a normal drive, but stores them as messages in your private
Telegram channel. When you open a file, your server gets it from Telegram and sends it to you.

**On this page:** [What TGDrive needs](#what-tgdrive-needs) ·
[Before your first important upload](#before-your-first-important-upload)

## What TGDrive needs

| Part | Its job | If you lose it |
| --- | --- | --- |
| Private Telegram channel | Holds your files. A large file is split into several messages | The files are gone, unless you have a [backup channel](backup-recovery.md#add-a-backup-channel) |
| MongoDB database | Knows the names, folders, share links and which message belongs to which file | You [restore it from a backup](backup-recovery.md#restore-after-losing-mongodb) |
| Your computer or server | Runs the website and passes the files through | Start TGDrive [on another one](operations.md#move-to-another-host) |
| `ENCRYPTION_KEY` | Locks the files and the backups | Nothing can help |

The drive and your share links work only while TGDrive runs.
[Computer or server?](hosting.md#local-computer-or-server)

<a name="keep-these-essentials-in-mind"></a>

## Before your first important upload

1. Read [things that surprise people](good-to-know.md). It takes four minutes.
2. [Make a backup](backup-recovery.md#how-backups-work) and
   [save it with your key](backup-recovery.md#what-to-save-outside-your-server) outside the
   server.
3. Keep your originals until **Transfers** says **Completed**. Keep a copy somewhere else of
   files that you can't replace.
4. Give nobody your password. For other people, [create a share link](guides/share.md): they
   see only that file or folder.

<a name="common-questions"></a>

More answers are in the [FAQ](faq.md).
