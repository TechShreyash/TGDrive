# Share a file or folder

[← Docs home](../README.md) · [Find and open files](files.md) · [Good to know](../good-to-know.md#privacy-and-sharing)

A link lets other people read one file or folder. They need no account and see nothing else.

**On this page:** [Share and revoke](#share-and-revoke) ·
[Copy a Download Link](#copy-a-download-link) ·
[Embed a file or folder in a website](#embed-a-file-or-folder-in-a-website) ·
[Use several devices](#use-several-devices)

## Share and revoke

1. In **My Files**, open **⋯** next to the item and choose **Share Link**.
2. Choose when the link ends. Add a password if you want.
3. Choose **Create Share Link**, then **Copy Link**. Open it in a private window to see what
   others see.

![The Share link dialog showing password and expiry options before creating a link](../assets/guides/share-link.jpg)

- **End a link:** open **Shared Links** and revoke it. There you can also copy or change it. What
  somebody has downloaded stays with them.
- **A folder link covers files that you add later.** Example: you share `Holiday` and later
  upload `passport.pdf` there. Everyone with the link can open it. TGDrive asks before you *move*
  a file into a shared folder, but not before you upload one.
- **Moving a file out** of the folder ends its access through the folder link. A link to the file
  itself keeps working.
- **Trash** ends all links to an item. Restoring it does not bring them back.
- **Visitors can search** the shared folder, but nothing else in your drive.

## Copy a Download Link

A Download Link starts the download at once, without a page. Use it for download managers and
other programs.

> [!IMPORTANT]
> A Download Link never asks for a password, even when the file's Share Link does. Everyone who
> has it can download the file until it ends or you revoke it.

1. Open **⋯** next to the file and choose **Copy Download Link**.
2. Choose when the link ends. **1 day** is selected.
3. Choose **Create and Copy Link**.

If the file has an active Download Link, **Copy Link** copies it again, **Extend** gives it more
time, and **New Link** makes another one. The old one keeps working.

## Embed a file or folder in a website

For a file, copy its **Share Link**. For a folder, choose **Copy Embed Link**. Put the address
into an iframe, the HTML element that shows one page inside another. Everyone who can see your page can also get the link.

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

If the password does not work inside the page, choose **Open in a new tab**.
[Rules for browsers and proxies](../reference.md#security-and-privacy)

## Use several devices

Sign in with your password on each device. Do not give this password to others: it opens the whole
drive and its settings. For programs on a computer, use [WebDAV](webdav.md).
