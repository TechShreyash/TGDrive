# Import files from Telegram, URLs, or torrents

[← Docs home](../README.md) · [Upload from your device](upload.md) · [Transfers](transfers.md)

[💬 Telegram bot](#upload-through-your-telegram-bot) · [🔗 Direct download link](#import-from-a-url) · [🧲 Torrent or magnet link](#import-a-torrent-or-magnet-link)

## Upload through your Telegram bot

1. Send or forward a file in a private chat with your bot. Send photos **as files** to keep the original quality.
2. Follow the progress message. It covers everything you are importing, stays at the bottom of the chat, and adjusts when you send more files. Use **Open Transfers** for details of each file.
3. Wait for the summary. It shows what was saved, the folder, and why any file failed. Use **Open in TGDrive** to open the folder.

**Open Transfers** and **Open in TGDrive** appear when TGDrive knows your website address.

The default destination is **My Files / TGDriveBotModeFiles**. To change it, go to **Settings → Bot imports → Change folder**. [Choose who can send files to your bot](../configuration.md#telegram-bot-access)

- **Cancel everything left.** Choose **Cancel remaining** on the progress message, or reply to it with **/cancel**. TGDrive asks you to confirm when more than one import is left. Files already saved stay in your drive.
- **Cancel one file.** Reply to that file with **/cancel**, or choose **Cancel** in **Transfers**.
- **Try again.** Choose **Retry failed** on the summary, or **Retry** in **Transfers**. TGDrive offers a retry only when it can work. Otherwise it tells you to send the file again, for example when the original message was deleted.
- **After a restart.** Imports that were running have stopped. The summary lists the files to send again. Check **My Files** first if it asks you to.
- **Files sent while TGDrive was off or reconnecting.** They are imported once the bot is back. Telegram keeps waiting messages for a limited time, so after a long break check **My Files** and send missing files again.
- **Files sent while the Main Bot was turned off.** They are not imported. Send them again after the owner turns the bot on.
- **Links.** The bot does not save links. Use [New → Upload from URL](#import-from-a-url).

<a name="pooled-bot-imports-and-temporary-copies"></a>

<details>
<summary>Pooled bot imports and temporary copies</summary>

With encryption on and two or more accounts connected, TGDrive can post a temporary copy of a file of 20 MiB or more in the storage channel, so those accounts can download it together. The copy is not encrypted, and TGDrive deletes it after the import. To avoid it, turn on **Settings → Bot imports → Keep unencrypted copies out of the storage channel**. Only the Main Bot then downloads each file, which can be slower for large files.

Limit channel membership to people you trust. If **Transfers** shows **Review temporary copy**, identify the tagged message before removing it. Check **My Files** before resending a file whose upload could not be confirmed.

[Bot import encryption](../reference.md#stored-file-encryption)

</details>

## Import from a URL

Use an HTTP or HTTPS link that returns the **file itself** and works from **your TGDrive server's IP**. A link tied to your browser's sign-in may fail. If it expires, it needs to stay valid until the download finishes.

1. Open the destination folder and choose **New → Upload from URL**.
2. Paste the direct download link and choose **Start Import**.
3. Check **Transfers**. The row shows the file's real name as soon as the source answers. The file appears in **My Files** when the job completes.

![The Upload from URL dialog with fields for the links and an optional file name, and the Compatibility Mode switch](../assets/guides/url-import.jpg)

To save the file under another name, fill in **File name**. The name needs its extension, such as `.zip`.

You can close the tab once the job starts. Keep TGDrive running.

### Import several links at once

Both **Upload from URL** and **Import torrent** accept up to 100 links.

1. Paste one link per line, or choose **Add another link**. Press **Enter** to start a single link. In a list, **Enter** adds a line and **Ctrl+Enter** starts the imports.
2. Choose **Start N Imports**. All links go to the same folder and use the same **Compatibility Mode** setting.

Every link becomes its own import in **Transfers**, so you can cancel or retry them one by one. Empty lines are ignored and repeated links are imported once.

A link that cannot start stays in the field with the reason, for example a magnet link in **Upload from URL**. The other links start normally. If the connection drops, your links stay in the field. Start them again: a link that already arrived is not imported twice.

### If the URL import fails

| What happened? | Try this |
| --- | --- |
| A web page opens, access is denied, or the link expired | Get a fresh direct link that works from the server. If the source requires signing in, save the file to your device and [upload it from there](upload.md). |
| The source rejects parallel downloads | TGDrive uses fewer connections, down to one. If the import still fails, start it again with **Compatibility Mode** on. |
| The connection dropped or TGDrive restarted | Let any countdown finish. Use **Retry** for a failed job if the link still works. After a restart, check **My Files** before importing again. |
| The job is waiting for temporary storage | [Check staging space](../performance-tuning.md#diagnose-an-upload-space-wait) on the server. |

<details>
<summary>What the source needs for multiple connections</summary>

A source can advertise byte ranges with `Accept-Ranges: bytes`. TGDrive also needs a known file size, a strong `ETag` or an older `Last-Modified` date, and valid partial responses. The same information lets an interrupted import continue instead of starting again. **Compatibility Mode** uses one connection from the start.

Up to 8 extra waiting URL imports open immediately as warm connections paced at 64 KiB/s (with 32 MiB staging windows), even when background admission is at 1 or a preview is active. Only full-speed promotion waits for a background slot.

[URL import limits](../performance.md#url-import-intake)

</details>

## Import a torrent or magnet link

Use a `magnet:?` link or a public HTTP(S) download link to a `.torrent` file. Local `.torrent` file uploads, bare infohashes, BitTorrent v2-only torrents, and IPv6 are unsupported; get a magnet link or download URL from the publisher. [Supported torrents](../formats.md#torrents-and-magnet-links)

1. Open the destination folder and choose **New → Import torrent**.
2. Paste the link and choose **Start Import**.
3. Follow the job in **Transfers**. What happens next depends on the torrent.

| Torrent | What happens |
| --- | --- |
| **Single file** | The download starts automatically and saves the file in your chosen folder. |
| **Multiple files or folders** | Choose **Choose files** in **Transfers**. All selectable files start selected (padding and 0-byte files are omitted, and empty subfolders for omitted entries are not created). Untick anything you want to skip, then choose **Import N files**. TGDrive makes a folder for the torrent and keeps the subfolders of the files you selected. |

![The torrent file picker with two files selected and a third file unchecked](../assets/guides/torrent-files.jpg)

For several links, paste [one per line](#import-several-links-at-once). Torrents with several files wait until you choose their files, one after another.

You can close the tab after the download starts. Keep TGDrive running. If no peer sends data, TGDrive waits and tries again for up to 24 hours without new data. After that, try again when peers are online or use another source. Use **Retry** if offered. After a server restart, check **My Files**, then reimport anything missing.

Peers may see your server's IP and receive pieces during the transfer. Import content you have the right to use. [Torrent limits](../api.md#torrent-imports)
