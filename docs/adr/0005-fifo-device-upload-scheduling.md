# Use FIFO single-batch scheduling and concurrency-1 ramp-up for device uploads

TGDrive previously started browser-to-server **Upload Receipts** with `INITIAL_DEVICE_UPLOAD_CONCURRENCY = 2` and round-robined slots across every queued batch. On slow or congested links, adding a second or third upload immediately split the user's uplink across unrelated batches, causing wild per-batch ETA swings, frequent **Running** ↔ **Queued** bouncing, and slow completion times for every batch. TGDrive now starts at concurrency `1` (ramping up adaptively to `4` only when throughput is stable and saturated) and uses FIFO single-batch focus so one batch's **Upload Receipts** finish before the next batch starts.

## Considered Options

- Keep cross-batch round-robin starting at concurrency `2`: maximizes responsiveness for a newly dropped small file when the uplink has plenty of headroom, but starves and destabilizes all active batches on slow links and makes per-batch ETAs unreliable.
- Hard-code concurrency `1` with no adaptive ramp-up: avoids congestion completely, but wastes uplink capacity and adds per-request latency overhead on fast connections with hundreds of small files.
- Start at concurrency `1` with FIFO single-batch focus and adaptive ramp-up within the active batch: keeps slow links cleanly serialized on one predictable batch while letting fast links scale up to `4` concurrent files inside the active folder.

## Consequences

- Active uploads finish predictably in FIFO order with stable **Running** / **Queued** grouping and more accurate ETAs on slow connections.
- A newly added small file waits behind the current batch's remaining **Upload Receipts** instead of immediately preempting it.
- Multi-file folders on fast connections still probe up to `4` concurrent uploads inside the active batch once the link proves it has headroom.
