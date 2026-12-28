# Track transfers and prepare downloads

[← Docs home](../README.md) · [Upload files](upload.md) · [Import files](import.md)

## What upload progress means

Open **Transfers** to see where each upload is. On desktop, you can expand the floating panel. On a phone, tap the progress indicator.

1. **Device.** TGDrive receives the file from your device.
2. **Telegram.** The server uploads the file to Telegram and confirms it in your drive. A bar at 100% can still be waiting for confirmation.
3. **Completed.** The file is ready in **My Files**.

Files and folders look the same: the name, the progress and the buttons are on the first line, and the second line says what happens now.

- **Retry (3)** beside a folder sends its three failed files again. Open the folder to read why each one failed.
- An extraction shows how many items it skipped. If it stops early, it shows how many files it saved, such as "12 of 40 files saved", and **Show in Folder** opens them.
- A button that is still waiting for the server turns off until the answer arrives.

## Transfer history

- **Find a file.** Search by filename or filter by **Successful**, **Failed**, or **Cancelled**. Use the numbered page controls to browse older tasks. Leaving and returning to **Transfers** preserves your current page and status filter during normal browsing, while leaving clears the shared search box. Choose **Show in Folder** to find a saved file.
- **Fix a failed transfer.** Read the message and choose **Retry** if offered. Some files sent to your bot must be [sent again](import.md#upload-through-your-telegram-bot) instead. [Resume a browser upload](upload.md#recover-an-interrupted-upload)
- **Clear finished entries.** **Clear history** applies to all pages and filters. It leaves active work, tasks that need recovery or cleanup, and your saved files in place.
- **Old entries.** TGDrive removes finished entries after 90 days. With more than 20,000 entries, the oldest ones go after 7 days. Your files stay, and so does everything you can still retry.

## Preload a file for smoother playback and downloads

1. From a file's **⋯** menu, choose **Preload file**.
2. In **Preloads**, look for **Fully cached** on the file's row. **Poster cached** refers to the preview image.
3. Open, download, or share the file as usual.

Preloading uses disk and bandwidth on the server. Cache entries can be evicted. [Cache and performance settings](../configuration.md#cache-settings)

## Read logs

1. Open **Logs**. Search, choose an area or a date, or select **Problems only**.
2. Read what happened, why it failed, and what to do next in the row.
3. Choose **Details** for technical data, such as the error code, the account, and the job ID. The job ID also appears in the container log.
4. Choose **Copy Support Details** there for a public report. The copied text omits names, paths, links, accounts, the job ID, and credentials.

Logs also show starts and stops, database outages, Telegram account problems, backups, and refused sign-ins. The files of one folder upload share one row. TGDrive keeps events for up to 30 days, or less when the 256 KiB log file is full.

[Read container logs](../operations.md#read-useful-logs)
