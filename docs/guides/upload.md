# Upload files or folders

[← Docs home](../README.md) · [Import from Telegram, a URL, or a torrent](import.md) · [Transfers](transfers.md) · [Good to know](../good-to-know.md#uploads)

1. Open a folder in **My Files**.
2. Choose **New** (on a phone, the **+** button), then **Upload Files** or **Upload Folder**, or drag files or one folder into
   the list.
3. For a folder, check the summary and confirm.
4. In **Transfers**, wait for **Completed**. If a folder says **Finished**, open it to see if
   files failed.

![The New menu with Upload Files and Upload Folder at the top](../assets/guides/upload-menu.jpg)

## Can I close the tab?

Yes, when **Transfers** says **You can close this tab**. Your server then has the whole file and
sends it to Telegram without you. Before that, the file comes from your browser, and closing the
tab stops it. Go by this message, not by a bar at 100 %.

![A running upload in Transfers with You can close this tab above it](../assets/guides/upload-progress.jpg)

The server must keep running until **Completed**. Keep your originals until then.

## Recover an interrupted upload

| What happened | What to do |
| --- | --- |
| The connection dropped | Keep the tab open. The upload goes on by itself |
| You were signed out | Sign in again in the same tab. The upload goes on |
| You closed the tab or the browser | Open **Transfers** within 24 hours and choose **Retry**, or **Choose File** and the same original. TGDrive sends only the missing part |
| The server restarted | Files that it had completely go on by themselves. For the others, keep the tab open or choose the file again |
| The file changed during the upload | Choose it again, or cancel and upload the new version |
| It says **Failed** | Look in **My Files**. If the file is not there, choose **Retry** or upload it again |

<a name="files-above-2-gb"></a>

## Upload a large file

TGDrive splits a file that is too large for Telegram and shows it as one. Two things decide how
large it can be:

- **Space on the server.** The whole file waits there until Telegram has it.
  [Check and change the limit](../configuration.md#transfer-limits)
- **Time.** With [more than one bot](../setup.md#additional-bots-and-premium-accounts), up to four
  of them share a file of 256 MiB or more.

<details>
<summary>Folder uploads and retries</summary>

- Subfolders stay as they are. Empty files and empty folders are left out. If a name exists
  already, both items stay and nothing is replaced.
- To continue an interrupted folder, choose **Choose Folder** at its entry in **Transfers** and pick the same
  folder. TGDrive sends only what is missing, and lists files that it could not find.
- Uploads need HTTPS, or `http://127.0.0.1:8000` on the same computer.

</details>
