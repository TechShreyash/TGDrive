# Import files from Telegram, URLs, or torrents

[← Docs home](../README.md) · [Upload from your device](upload.md) · [Transfers](transfers.md) · [Good to know](../good-to-know.md#uploads)

Forward a file from Telegram, paste a link, or load a torrent: your server then fetches the file by itself.
You can close the tab as soon as an import has started,
but TGDrive must keep running.

**On this page:** [Upload through your Telegram bot](#upload-through-your-telegram-bot) ·
[Import from a URL](#import-from-a-url) ·
[Import a torrent or magnet link](#import-a-torrent-or-magnet-link)

## Upload through your Telegram bot

First time? The owner must [add your Telegram ID](../configuration.md#telegram-bot-access).

1. Send or forward a file to your bot in a private chat. **Attach photos as a File**, or Telegram
   makes them smaller.
2. Wait for the summary. It names the folder and the files that failed. **Open in TGDrive** opens
   the folder.

Files go to **My Files / TGDriveBotModeFiles**. Change this in **Settings → Bot imports → Change
folder**.

- **Cancel one file:** reply to it with **/cancel**.
- **Cancel all that are left:** choose **Cancel remaining** on the progress message.
- **Try failed files again:** choose **Retry failed** on the summary. If there is no such button, send the
  file again.
- **Save a link:** the bot can't do this. Use [**New → Upload from URL**](#import-from-a-url).
- **TGDrive restarted.** Running imports stop, and the summary lists what to send again. Check
  **My Files** first if it asks you to.
- **You sent files while TGDrive was off.** They are imported when it is back. Telegram keeps
  them only for a limited time, so check after a long break.
- **You sent files while the bot was turned off in Connections.** They are not imported. Send
  them again.

<a name="pooled-bot-imports-and-temporary-copies"></a>

<details>
<summary>Unencrypted temporary copies in your channel</summary>

With encryption on and two or more bots, TGDrive can put a copy of a file of 20 MiB or more into
your channel, so that the bots load it together. This copy is not encrypted, and TGDrive deletes
it after the import. To avoid it, turn on **Settings → Bot imports → Keep unencrypted copies out
of the storage channel**. Large files can then take longer.

If **Transfers** shows **Review temporary copy**, TGDrive could not delete one. Find the message
that it names and delete it yourself.

</details>

## Import from a URL

You need a link to the **file itself**, not to a page with a download button. It must work from
your server, without your browser's sign-in.

1. Open the folder and choose **New → Upload from URL**.
2. Paste the link and choose **Start Import**. To save it under another name, fill in **File
   name**, with the ending such as `.zip`.
3. The file appears in **My Files** when **Transfers** shows it as completed.

![The Upload from URL dialog with fields for the links and an optional file name, and the Compatibility Mode switch](../assets/guides/url-import.jpg)

### Import several links at once

Paste up to 100 links, one per line, and choose **Start N Imports**. This works for torrents too.
Each link becomes its own import, and all go to the same folder. A link that can't start stays in
the field with the reason. If the connection drops, start them again: no link is imported twice.

### If the URL import fails

- **A web page opens, access is denied, or the link expired.** Get a new direct link. If the site needs a
  sign-in, download the file and [upload it](upload.md).
- **The site refuses several connections.** Start the import again with **Compatibility Mode** on. It uses
  one connection.
- **The connection dropped.** Wait for the countdown, or choose **Retry**.
- **TGDrive restarted.** Check **My Files**, then import again what is missing.
- **It waits for temporary storage.** [Make room on the
  server](../performance-tuning.md#diagnose-an-upload-space-wait).

[How URL imports work inside](../performance.md#url-import-intake)

## Import a torrent or magnet link

With a torrent, many computers send you parts of a file. Use a `magnet:?` link, or a public link to a `.torrent` file. You can't upload a `.torrent` file
from your device. [Supported torrents](../formats.md#torrents-and-magnet-links)

1. Open the folder, choose **New → Import torrent**, paste the link and choose **Start Import**.
2. One file starts by itself. With several files, choose **Choose files** in **Transfers**, untick
   what you don't want, and choose **Import N files**. TGDrive makes a folder for them.

![The torrent file picker with two files selected and a third file unchecked](../assets/guides/torrent-files.jpg)

- **Nothing arrives.** Nobody may be sharing the torrent now. TGDrive tries for 24 hours.
- **The server restarted.** Check **My Files**, then import again what is missing.
- **Privacy.** Others in the torrent see your server's IP address and can receive parts from it
  during the download. Import only what you may use.

[Torrent limits](../api.md#torrent-imports)
