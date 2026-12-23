# Use FIFO single-group scheduling and concurrency-1 ramp-up for device uploads

TGDrive previously started browser-to-server **Upload Receipts** with `INITIAL_DEVICE_UPLOAD_CONCURRENCY = 2` and round-robined slots across every queued batch. On slow or congested links, adding a second or third upload immediately split the user's uplink across unrelated batches, causing wild per-batch ETA swings, frequent **Running** ↔ **Queued** bouncing, and slow completion times for every batch. TGDrive now starts at concurrency `1` (ramping up adaptively to `4` only when throughput is stable and saturated) and uses FIFO single-group focus so one active upload selection or folder batch finishes its **Upload Receipts** before the next group starts. Each upload action forms its own scheduling group, separate from UI batch identity; loose files remain individual UI rows.

## Considered Options

- Keep cross-batch round-robin starting at concurrency `2`: maximizes responsiveness for a newly dropped small file when the uplink has plenty of headroom, but starves and destabilizes all active batches on slow links and makes per-batch ETAs unreliable.
- Hard-code concurrency `1` with no adaptive ramp-up: avoids congestion completely, but wastes uplink capacity and adds per-request latency overhead on fast connections with hundreds of small files.
- Start at concurrency `1` with FIFO single-group focus and adaptive ramp-up within the active group: keeps slow links cleanly serialized on one predictable selection or folder while letting fast links scale up to `4` concurrent files inside the active upload selection or folder batch, including loose multi-file selections without collapsing them into folder rows.

## Consequences

- Active uploads finish predictably in FIFO group order with stable **Running** / **Queued** grouping and more accurate ETAs on slow connections.
- A newly added selection or folder waits behind the current group's remaining **Upload Receipts** instead of immediately preempting it.
- Multi-file folders and loose multi-file selections on fast connections still probe up to `4` concurrent uploads inside the active group once the link proves it has headroom, while loose files keep individual UI rows.
