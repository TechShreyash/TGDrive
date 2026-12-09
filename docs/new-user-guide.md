# TGDrive basics

[Docs home](README.md) · [Set up TGDrive](setup.md) · [User guide](usage.md)

TGDrive is a free, open-source web drive for files stored in your own Telegram
channel. Upload files and folders, preview them in your browser and share links.
It is an independent project, not an official Telegram service.

## What TGDrive needs

| Part | Its job |
| --- | --- |
| Private Telegram channel | Stores your files, sometimes split across several messages. |
| MongoDB database | Keeps the **catalog**: names, folders, settings, shares and the locations of every file part. |
| Your computer or server | Runs the website and transfers; holds unfinished uploads and temporary cached copies. |

The host must stay on with access to Telegram and MongoDB for the website and
share links to work. Stopping it does not delete completed files. Telegram
messages alone cannot rebuild your folders or the mappings for split files;
keep the database or a usable backup too.

[Choose local or server hosting](hosting.md#local-computer-or-server) ·
[Where data is saved](operations.md#what-is-saved-where)

## Before your first important upload

[Verify an upload and original download](setup.md#5-open-your-drive), then
[save the off-host recovery material](backup-recovery.md#save-off-host-recovery-material).

To test sharing, open a share link in a signed-out browser and revoke it when
you finish. [Share and revoke](usage.md#share-and-revoke)

## Keep these essentials in mind

- **Wait for the upload status.** Keep the tab open until **You can close this
  tab**, and your originals until **Completed**.
  [What upload statuses mean](usage.md#can-i-close-the-tab).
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
  and keys private. [Share and revoke](usage.md#share-and-revoke).
- **Preserve existing state when fixing problems.** Run one active installation
  per drive. Do not replace its database with an empty one, prune its volumes
  or delete unfinished uploads to clear an error. Use the action shown in
  Transfers for the [type of interruption](operations.md#after-a-shutdown-crash-or-network-loss). [Recovery and troubleshooting](operations.md).

## Common questions

**Are my files private and encrypted?**  
New uploads use your deployment's `ENCRYPTION_KEY`. Files from 2.2 and bot copies
made with encryption off can remain plaintext. The host is trusted: it holds the
key and can read files and temporary uploads. Losing the key blocks opening the
drive, encrypted files and current backups. Keep it off-host too. TGDrive does
not scan for malware. [Encryption coverage and limits](reference.md#stored-file-encryption).

**Is TGDrive free?**  
Yes. All app features are free. Run it on your computer or your own server;
server and database providers may charge for their resources.
Premium is optional; [large files split automatically](usage.md#files-above-2-gb).
[Upload limits](usage.md#files-above-2-gb) ·
[Self-hosting choices](hosting.md).

**Does uploading a folder keep it synchronized?**  
No. It copies the selected files once. Later local edits do not sync; selecting
that folder again can create another copy. Follow the
[interrupted upload guide](usage.md#recover-an-interrupted-upload) to recover.

**Will previews or downloads change the original?**  
Web uploads preserve the original bytes. The download action retrieves the
original. Send photos to the upload bot **as files** to preserve quality.
[Preview and download options](usage.md#open-preview-and-download).

**Where do I go next?**  
[Install TGDrive](setup.md), [learn everyday tasks](usage.md), or
[fix a problem](operations.md#troubleshooting). When asking for help, remove
credentials, private filenames and share/source URLs from screenshots and logs.
