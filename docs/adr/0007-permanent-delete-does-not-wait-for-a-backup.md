# Let permanent delete finish without waiting for a backup

Permanent delete removes items from the catalog. It never deletes their messages in Telegram. With a backup channel turned on, every delete still waited for a complete backup cycle first: copy new files, write an encrypted snapshot of the whole database, upload it and verify it. Deleting one small file took between one and two minutes, longer as the drive and its history grew, and a paused or unavailable backup channel blocked every delete.

That wait protected nothing. The messages stay in the storage channel and in the backup channel, and the newest restore point still lists the item until the next cycle replaces it. Permanent delete now removes the catalog rows at once. The next backup cycle records the deletion like any other change.

## Considered Options

- Wait for a backup cycle before every delete (the earlier behaviour): slow, and a backup problem became a delete problem.
- Wait only when the item is newer than the newest restore point: the owner has just asked to remove that item for good, so a copy of its catalog entry has no use.
- Do not wait (chosen).

## Consequences

- Deletes finish in seconds and work while the backup channel is paused or unavailable.
- An accepted delete is still saved before anything is removed, and it still continues after a restart.
- An item that was added and permanently deleted between two backup cycles appears in no restore point. Its Telegram messages remain in the storage channel.
- Restoring a backup made before a permanent delete brings the item back as it was in that backup: in its folder, or in Trash if it had been moved there. The file opens, because its messages are still in the storage channel. To remove it again, delete it again. If the backup was made in the seconds while the delete was running, the delete finishes after the restore.
- Code that removes messages from the storage channel must still confirm a restore point first, because no restore point can bring a message back. `TransferManager.delete_telegram_messages` does this. Permanent delete does not call it. The one automatic removal, cleaning up a cancelled upload, covers only messages of files that never reached the catalog, so no restore point can list them. If TGDrive cannot tell, it keeps the messages.
