# TGDrive

TGDrive stores files in Telegram and helps drive owners manage their files and transfers.

## Language

**Free-space reserve**
The minimum free space TGDrive aims to preserve for a storage workload on its drive.

**Headroom after reserve**
Measured free space above the workload's **free-space reserve**, before accounting
for outstanding upload reservations.

**Original playback**
Playback of the uploaded video at its stored resolution using the uploaded bytes.

**Transcoding**
Creating a playback rendition by encoding the video or audio in a different
format. Tracked for a future release in [issue #98](https://github.com/TechShreyash/TGDrive/issues/98).
_Avoid_: Compatible playback, compatible version

**Thumbnail**:
The small preview image TGDrive generates for a file and stores in Telegram, shown in Grid, List and search.
_Avoid_: Cover, preview image

**Poster**:
The large frame TGDrive generates for a video and stores in Telegram, shown in the player before playback starts. A video has a **Thumbnail**, a **Poster**, and a **Storyboard**.
_Avoid_: Cover, video thumbnail

**Storyboard**:
The single JPEG sprite sheet of up to 100 frames TGDrive generates for a video and stores in Telegram, used for timeline hover previews and chapter cards.
_Avoid_: Timeline preview, scrub preview, sprite sheet

## Recovery and admission

**Primary Backup**:
An encrypted drive snapshot pinned in the primary storage channel to recover the catalog when database state is lost.
_Avoid_: Main backup, database copy

**Channel Replica**:
An optional copy of drive files and recovery checkpoints maintained in a separate Telegram backup channel.
_Avoid_: Secondary backup, mirror channel, replica service

**Recovery Activation**:
The owner-initiated replacement of an empty or existing drive catalog with a verified **Primary Backup** or **Channel Replica** snapshot.
_Avoid_: Restore flow, recovery migration

**Drive Mode**:
The drive's write-admission state (`ready`, `recovery_required`, `channel_recovery_paused`, or `restart_required`), orthogonal to public-demo read-only restrictions.
_Avoid_: Admission flag, recovery mode

## Transfers

**Upload Receipt**:
A persisted server record of verified bytes received from a browser before handing off to a **Durable Job**.
_Avoid_: Chunk session, browser upload job

**Durable Job**:
A persisted background transfer or deletion unit whose identity, state, and retry ownership survive process restarts.
_Avoid_: Task, background worker, transfer item

**Workspace Job**:
A **Durable Job** (such as archive extraction, torrent download, or PDF password update) that owns a staged local working directory and zero or more child upload jobs.
_Avoid_: Parent task, staging job

## Sharing

**Share Link**:
A secret link that gives anyone who has it read-only access to one file or folder until it expires or is revoked.
_Avoid_: Public link, share URL, auth token

**Download Link**:
A secret link, separate from any **Share Link**, that downloads one file directly without a viewer or password.
_Avoid_: Direct link, attachment link

**Embed Link**:
The address of a **Share Link** used to show its file or folder inside another website. It has the same access, password and expiry as the **Share Link**.
_Avoid_: Iframe link, widget link

**Unlock**:
One browser's temporary access to a password-protected **Share Link** after its password is entered.
_Avoid_: Guest login, share session

**Link Open**:
One displayed visit to the item behind a **Share Link**. Downloads are not Link Opens.
_Avoid_: View, hit, click

## Telegram bots

**Main Bot**:
The Telegram bot that **Allowed Users** chat with and send files to. The same Telegram bot can also be a **Storage Bot**.
_Avoid_: Bot mode, chat bot, intake bot

**Allowed User**:
A Telegram user the owner permits to send files to the **Main Bot**.
_Avoid_: Telegram admin, bot admin, admin ID

**Storage Bot**:
A Telegram bot that reads and writes file bytes in the storage channel.
_Avoid_: Pool bot, worker bot, helper bot

**Bot Import**:
A **Durable Job** that saves one file sent to the **Main Bot** into the drive.
_Avoid_: Bot upload, bot intake, bot-mode upload

**Temporary Copy**:
A short-lived unencrypted copy of a **Bot Import**'s source file, posted in the storage channel so several Telegram accounts can read it.
_Avoid_: Intake copy, relay copy, staged copy

## WebDAV

**App Password**:
A revocable credential for WebDAV access with a name, a read-only setting, and an optional single-folder scope mounted as `/dav/`.
_Avoid_: WebDAV user, WebDAV token
