# Track transfers and prepare downloads

[← Docs home](../README.md) · [Upload files](upload.md) · [Import files](import.md)

## What upload progress means

Open **Transfers** to see where each upload is. On desktop, you can expand the floating panel. On a phone, tap the progress indicator.

1. **Device.** TGDrive receives the file from your device.
2. **Telegram.** The server uploads the file to Telegram and confirms it in your drive. A bar at 100% can still be waiting for confirmation.
3. **Completed.** The file is ready in **My Files**.

Files and folders look the same: the name, the progress and the buttons are on the first line, and the second line says what happens now.

- **Retry (3)** beside a folder sends its three failed files again. Open the folder to read why each one failed.
- An extraction shows how many items it skipped. If it stops early, it shows how many files it saved, such as "12 of 40 files saved", and **Show in folder** opens them.
- A button that is still waiting for the server turns off until the answer arrives.

## Transfer history

- **Find a file.** Search by filename or filter by **Successful**, **Failed**, or **Cancelled**. Use the numbered page controls to browse older tasks. Leaving and returning to **Transfers** preserves your current page and status filter during normal browsing, while leaving clears the shared search box. Choose **Show in folder** to find a saved file.
- **Fix a failed transfer.** Read the message and choose **Retry** if offered. Some files sent to your bot must be [sent again](import.md#upload-through-your-telegram-bot) instead. [Resume a browser upload](upload.md#recover-an-interrupted-upload)
- **Clear finished entries.** **Clear history** applies to all pages and filters. It leaves active work, tasks that need recovery or cleanup, and your saved files in place.

## Preload a file for smoother playback and downloads

1. From a file's **⋯** menu, choose **Preload file**.
2. In **Preloads**, look for **Fully cached** on the file's row. **Poster cached** refers to the preview image.
3. Open, download, or share the file as usual.

Preloading uses disk and bandwidth on the server. Cache entries can be evicted. [Cache and performance settings](../configuration.md#cache-settings)

## Read logs

1. Open **Logs** and search or filter for the operation that failed.
2. Choose **Copy Support Details** to include the time, outcome, and next action in a report. The copied text omits filenames, paths, URLs, and credentials.

[Read container logs](../operations.md#read-useful-logs)
