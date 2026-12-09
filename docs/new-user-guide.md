# TGDrive basics

[Docs home](README.md) · [Set up TGDrive](setup.md) · [User guide](README.md#use-tgdrive)

When you upload a folder, TGDrive puts the files in Telegram and remembers how
they fit together. You can then open the folder in your browser, find a file by
name, or share a link to it.

## What TGDrive needs

| Part | Its job |
| --- | --- |
| Private Telegram channel | Stores your files, sometimes split across several messages. |
| MongoDB database | Keeps the **catalog** of files, folders, share links, settings, and the Telegram location of each file part. |
| Your computer or server | Runs the website and transfers; holds unfinished uploads and temporary cached copies. |

Keep the host running when you want to access the drive or serve share links.
Your completed files stay in Telegram when the host stops. To recover the drive,
keep a backup of the catalog so TGDrive knows which Telegram messages belong to it.

[Choose local or server hosting](hosting.md#local-computer-or-server) ·
[Where data is saved](operations.md#what-is-saved-where)

## Before your first important upload

[Verify an upload and original download](setup.md#5-open-your-drive), then
[save the off-host recovery material](backup-recovery.md#save-off-host-recovery-material).

To test sharing, open a share link in a signed-out browser and revoke it when
you finish. [Share and revoke](guides/share.md#share-and-revoke)

## Keep these essentials in mind

- **Wait for the upload status.** Keep the tab open until **You can close this
  tab**, and your originals until **Completed**.
  [What upload statuses mean](guides/upload.md#can-i-close-the-tab).
- **Let TGDrive manage its channel.** Use a dedicated private broadcast channel
  with auto-delete **Off**. Upload through TGDrive or its configured bot; do not
  edit storage messages, clear channel history, alter recovery pins or add
  cleanup bots. [Telegram setup](setup.md#2-prepare-telegram).
- **Keep another copy of valuable files.** TGDrive has no total storage cap,
  and runs within your host, database, and provider capacity.
  [Storage and upload limits](reference.md#file-capacity-staging-and-work-limits).
- **Keep recovery material usable.** Retain the original `ENCRYPTION_KEY` and an
  up-to-date backup outside the server. [Recovery checklist](backup-recovery.md#save-off-host-recovery-material).
- **Protect access.** The owner password grants full shared access. A share link
  grants read access to selected content while it is valid and the recipient
  meets its access requirements, including a password if configured.
  Use a unique owner password and HTTPS for remote access. Keep credentials
  and keys private. [Share and revoke](guides/share.md#share-and-revoke).
- **Preserve existing state when fixing problems.** Run one active installation
  per drive. Do not replace its database with an empty one, prune its volumes
  or delete unfinished uploads to clear an error. Use the action shown in
  Transfers for the [type of interruption](operations.md#after-a-shutdown-crash-or-network-loss). [Recovery and troubleshooting](operations.md).

## Common questions

[Read the FAQ](faq.md) for answers about storage, file sizes, privacy, and recovery.
