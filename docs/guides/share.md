# Share a file or folder

[← Docs home](../README.md) · [Find and open files](files.md)

## Share and revoke

1. In **My Files**, open the item's **⋯** menu and choose **Share Link**.
2. Choose when the link should expire. Add a password if you want recipients to enter one.
3. Choose **Create Share Link**, then **Copy Link**. Open the link in a private window to see what a recipient can access.

![The Share link dialog showing password and expiry options before creating a link](../assets/guides/share-link.jpg)

- **Manage access.** Open **Shared Links** to copy, edit, or revoke a link. **Share Links** and **Download Links** have separate tabs.
- **Share a folder.** The link covers files you add later. Moving a file out of the folder removes access through the folder link. A link to the file itself keeps working until you revoke it, it expires, or the file goes to Trash.
- **Find something in a shared folder.** Visitors can search the whole shared folder, including its subfolders. They can't search the rest of your drive. Embeds have no search.

## Copy a Download Link

A Download Link downloads one file straight away, without opening a viewer. Use it for download managers and scripts. A manager that keeps received bytes can resume an interrupted download.

1. Open the file's **⋯** menu and choose **Copy Download Link**.
2. Choose when the link should expire. **1 day** is selected.
3. Choose **Create and Copy Link**.

If the file already has an active Download Link, TGDrive shows how long it has left. **Copy Link** copies it again and **Extend** moves its expiry later without changing the address. **New Link** creates another one, and the current link keeps working.

> [!IMPORTANT]
> A Download Link never asks for a password, even when the file's Share Link does. Anyone with the link can download the file until it expires or you revoke it.

[Link permissions and expiry](../api.md#shares-downloads-and-ranges)

## Embed a file or folder in a website

For a file, copy its **Share Link**. For a folder, choose **Copy Embed Link**. Use the URL in your iframe. Anyone who can see the page can get the link, and its password and expiry still apply.

<details>
<summary>Example iframe</summary>

~~~html
<iframe
  src="https://drive.example.com/embed?path=%2Fshare_FOLDER_ID&amp;auth=TOKEN"
  title="Shared project files"
  width="100%"
  height="600"
  allow="fullscreen; picture-in-picture"
  allowfullscreen
  loading="lazy"
  referrerpolicy="no-referrer"
></iframe>
~~~

</details>

If the password prompt won't unlock inside the embed, choose **Open in a new tab**. [Browser and proxy settings](../reference.md#security-and-privacy)

## Use several devices

Open your TGDrive address and sign in. Each browser has its own session. Give others share links for specific files or folders. The owner password gives access to the whole drive and its settings.

[Keep TGDrive accessible while your computer is off](../hosting.md#local-computer-or-server)
