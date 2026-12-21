# Store Thumbnails and Posters as encrypted Telegram documents

Every file is encrypted before upload, so Telegram's built-in message thumbnail can't be used, and covers kept only in the local cache were lost when the cache was wiped or full. TGDrive now generates a **Thumbnail** for each supported file, and a **Poster** for each video, from the local staged copy during upload. It stores each as its own encrypted Telegram document (copied to the Channel Replica too), so after it's saved, showing it costs a small read and never a re-render. The local disk keeps them only in a fixed-size cache.

## Considered Options

- Local disk cache only (the v2.2 behaviour): lost on cache wipes or eviction, and PDFs had no way to recover.
- Store small images in MongoDB: no extra Telegram messages, but they're missing after recovery and Posters are too large.
- Rebuild from the original when needed: wastes bandwidth and is slow, and a PDF needs the whole file.

## Consequences

- Each supported file sends one extra Telegram message, and videos two.
- Bots can't delete the replaced documents, so forced regeneration only changes which document the catalog points to.
