# Run TGDrive on your computer or a server

[Docs home](README.md) · [Install TGDrive](setup.md)

## Local computer or server

| If you want to… | Choose |
| --- | --- |
| Try TGDrive on the computer you use now | [Local setup](setup.md#before-you-start). The default address is `http://127.0.0.1:8000`. |
| Reach your drive while your computer is off, or share files with other people | [Server setup](setup.md#hosting-beyond-your-machine) with a reachable HTTPS address. |

TGDrive needs to stay running with access to Telegram and MongoDB for transfers
and share links to work.

## What you prepare

The [setup guide](setup.md) walks through Docker Compose, a MongoDB database,
and a Telegram bot and private channel.

## Capacity and practical limits

Size the server for the work it does. Uploads and imports need temporary disk
space, and streaming and downloads use the server's network connection.
[Choose capacity and diagnose slow transfers](performance-tuning.md) ·
[Check storage and upload limits](reference.md#file-capacity-staging-and-work-limits)

## Keep control of your drive

Keep the deployment configuration, your original encryption key, and a
confirmed backup somewhere you can reach if the server is lost. Run TGDrive on
a host you trust with access to your files.
[Save the recovery material](backup-recovery.md#save-off-host-recovery-material) ·
[Move to another host](operations.md#move-to-another-host)

## Help improve TGDrive

[Ask a question or share feedback](https://t.me/TechZBots_Support) ·
[Contribute to TGDrive](../CONTRIBUTING.md)
