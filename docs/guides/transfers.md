# Track transfers and prepare downloads

[← Docs home](../README.md) · [Upload files](upload.md) · [Import files](import.md)

**Transfers** shows what each upload and import does now, and why one failed. Choose **Retry**
there to try it again.

**On this page:** [What upload progress means](#what-upload-progress-means) ·
[Transfer history](#transfer-history) ·
[Preload a file for smoother playback and downloads](#preload-a-file-for-smoother-playback-and-downloads) ·
[Read logs](#read-logs)

![Transfers with two running, two queued and several finished items](../assets/transfers.jpg)

## What upload progress means

1. **Device.** Your browser sends the file to your server. Keep the tab open.
2. **Telegram.** The server sends it to Telegram. You can close the tab when no other file is still
   at step 1.
3. **Completed.** The file is in **My Files**. Now you can delete your original.

Each step counts to 100 % on its own, so 100 % alone does not mean that the file is safe.

**Retry (3)** next to a folder sends its three failed files again. Open the folder to see why they
failed. After an archive job that stopped early, **Show in Folder** opens the files that were
saved.

## Transfer history

- **Find a file.** Search by name, or filter by **Successful**, **Failed** or **Cancelled**. **Show
  in Folder** opens its place.
- **No Retry button?** Send [bot files](import.md#upload-through-your-telegram-bot) to the bot
  again. For uploads, see [how to recover them](upload.md#recover-an-interrupted-upload).
- **Clear history** removes finished entries on all pages. Your files, running work and unsolved
  problems stay.
- **Old entries go by themselves** after 90 days, or after 7 days if there are more than 20,000.

## Preload a file for smoother playback and downloads

Preloading gets a file from Telegram before people open it.

1. Open **⋯** next to the file and choose **Preload file**.
2. In **Preloads**, wait for **Fully cached**. **Poster cached** is only the preview picture.
3. Open or share the file as usual.

The file stays on the server for a day after its last use, or less if
[the cache is full](../configuration.md#cache-settings).

## Read logs

1. Open **Logs** and choose **Problems**.
2. The second line of a problem says why it failed and what to do next. Choose the row for the
   error code and the job ID, which you can also find in the
   [container log](../operations.md#read-useful-logs).
3. To ask for help, choose **Copy Support Details** there. The text contains no names, links or
   accounts.

**×3** on a row means that the same thing happened three times. Choose it to see each time. The
files of one folder upload also share a row.

Logs also show starts and stops, backups, account problems and refused sign-ins. They go back up
to 30 days, or less on a busy drive.
