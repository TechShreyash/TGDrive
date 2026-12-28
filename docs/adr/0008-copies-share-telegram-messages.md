# Let a copy list the same Telegram messages as its original

A copied file is a new item in the catalog with its own ID, name, folder and date. It lists the same Telegram messages as its original: parts, checksums, encryption nonces, thumbnail, poster and storyboard. Nothing is downloaded, uploaded or sent to Telegram. A copy is ready in moments, also for a large folder.

This is safe for one reason: TGDrive never deletes the messages of a file that is in the catalog ([ADR 0007](0007-permanent-delete-does-not-wait-for-a-backup.md)). So a copy keeps working when its original is deleted, also permanently, and the other way round. No released version has ever deleted such messages.

## Considered Options

- Send every stored document again, so that each copy owns its messages. Telegram lets each bot send only a few messages per minute to one channel, so a folder with thousands of files would take hours and delay uploads. It would also need a journal for messages that were sent but not yet saved.
- Share the messages (chosen).

## Consequences

- Code that deletes the messages of a catalogued file must first make sure that no other item lists them. `tests/transfers/test_copies.py` lists every place that can delete a message, and fails when one is added.
- Cancelling an upload still deletes its messages. That is safe, because only items in the catalog can be copied, and an upload that may have reached the catalog keeps its messages.
- If a message is lost in Telegram, the original and all its copies lose that part. A copy inside the drive is not a backup. The Channel Replica is.
- The Channel Replica copies a shared message once. A restore points the original and its copies to the same new message.
- Cached bytes and pictures are found by message, so an original and its copies share them. Links, stars and saved positions belong to one item and are not copied.
- Up to 1,000 items are added in one transaction. More become a job that adds 500 items per transaction. The new IDs follow from the job, so after a restart it skips what is there. The new folder fills visibly, or under a free name while it is going to replace another item.
- The size of the drive counts every copy, although Telegram stores the bytes once.
