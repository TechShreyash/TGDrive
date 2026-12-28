# Upload files or folders

[← Docs home](../README.md) · [Import from Telegram, a URL, or a torrent](import.md)

1. Open the destination folder in **My Files**.
2. Choose **New → Upload Files** or **New → Upload Folder**. You can also drag files, or one folder, into the file area.
3. For a folder, review the upload summary and confirm.
4. In **Transfers**, wait for **Completed**. Your files appear in **My Files**.

![The New menu with Upload Files and Upload Folder at the top](../assets/guides/upload-menu.jpg)

> [!TIP]
> Keep your originals until **Completed**. If a folder says **Finished**, expand it to check for failed or cancelled files.

## Can I close the tab?

Keep it open until **Transfers** says **You can close this tab**. TGDrive needs to stay running to finish the upload. If the server already has some of your files but others are still sending, **Transfers** keeps showing **Keep this tab open** until it has them all. When a search hides the files still sending, the message reads **Keep this tab open for other uploads**.

![A running upload in Transfers with You can close this tab above it](../assets/guides/upload-progress.jpg)

## Recover an interrupted upload

- **Connection dropped.** Keep the tab open. TGDrive pauses every upload, says so in **Transfers**, and continues by itself when the connection is back.
- **Session ended.** Sign in again in the same tab. Uploads continue without choosing the files again.
- **File changed.** If a file was edited or moved while it was uploading, choose it again, or cancel and upload the new version.
- **Browser closed.** Open the existing upload in **Transfers**. Choose **Retry** if offered, or use **Choose Files**, **Choose Folder**, or **Choose File** to select the same originals. TGDrive checks which bytes it already has.
- **TGDrive restarted.** Files that TGDrive had received completely continue by themselves. Files that this tab is still sending wait for TGDrive and then continue where they stopped. If TGDrive lost the bytes it had, this tab sends the file again from the beginning, up to three times; after that, choose **Retry**. If a closed tab's file shows **Failed**, check **My Files**, then upload it again if it is missing.

## Upload a large file

TGDrive can upload files larger than Telegram's limit for one message. If you have [more than one bot](../setup.md#additional-bots-and-premium-accounts), a file of 256 MiB or more goes through up to four of them at once. Your upload needs available staging space and must fit your installation's file-size limit. [File-size limits](../reference.md#file-capacity-staging-and-work-limits) · [Check staging space](../performance-tuning.md#diagnose-an-upload-space-wait)

<details>
<summary>Folder uploads and retries</summary>

- TGDrive copies the folder and its subfolders and keeps conflicting names alongside each other. Browser pickers omit empty folders.
- If preparing the folder fails, choose **Retry** in the confirmation dialog to reuse the same folder structure.
- When you reselect a folder, review the matches. TGDrive skips files it already received and lists the ones it couldn't match.
- Uploads need HTTPS or localhost. Use the original tab if the browser couldn't save recovery information.

</details>

[Read transfer statuses and history](transfers.md)
