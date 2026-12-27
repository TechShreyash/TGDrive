# Use FIFO single-group scheduling and concurrency-1 ramp-up for device uploads

TGDrive previously started browser-to-server **Upload Receipts** with `INITIAL_DEVICE_UPLOAD_CONCURRENCY = 2` and round-robined slots across every queued batch. On slow or congested links, adding a second or third upload immediately split the user's uplink across unrelated batches, causing wild per-batch ETA swings, frequent **Running** ↔ **Queued** bouncing, and slow completion times for every batch. TGDrive now starts at concurrency `1` (ramping up adaptively to `4` only when throughput is stable and saturated) and uses FIFO single-group focus so one active upload selection or folder batch finishes its device payloads before the next group starts. Each upload action forms its own scheduling group, separate from UI batch identity; loose files remain individual UI rows.

## Considered Options

- Keep cross-batch round-robin starting at concurrency `2`: maximizes responsiveness for a newly dropped small file when the uplink has plenty of headroom, but starves and destabilizes all active batches on slow links and makes per-batch ETAs unreliable.
- Hard-code concurrency `1` with no adaptive ramp-up: avoids congestion completely, but wastes uplink capacity and adds per-request latency overhead on fast connections with hundreds of small files.
- Start at concurrency `1` with FIFO single-group focus and adaptive ramp-up within the active group: keeps slow links cleanly serialized on one predictable selection or folder while letting fast links scale up to `4` concurrent files inside the active upload selection or folder batch, including loose multi-file selections without collapsing them into folder rows.

## Consequences

- Active uploads finish predictably in FIFO group order with stable **Running** / **Queued** grouping and more accurate ETAs on slow connections.
- A newly added selection or folder waits behind the current group's remaining device payloads instead of immediately preempting it.
- Multi-file folders and loose multi-file selections on fast connections still probe up to `4` concurrent uploads inside the active group once the link proves it has headroom, while loose files keep individual UI rows.

## Update: files below one chunk, and waiting for replies

The adaptive ramp-up judged a link by how long bytes were moving. A file below 8 MiB spends most of its time waiting for the server's replies, so uploads of many small files stayed at concurrency `1` on any fast link. Two rules changed:

- Files below 8 MiB start **three** at a time while no larger file is being sent. After a network or overload error they use the measured limit for 30 seconds. Their speed depends on file size, so it is never used to raise the limit for larger files.
- Waiting for the reply to a chunk now counts as busy time when deciding whether to try another file. A probe is still kept only when it raises total throughput by 10%, so slow links stay at `1` for files of 8 MiB and more.

FIFO single-group focus, the maximum of `4`, and the start at `1` for larger files are unchanged.
