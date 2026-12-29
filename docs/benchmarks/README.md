# TGDrive benchmarks

[Docs home](../README.md) · [Find out why your TGDrive is slow](../performance-tuning.md#run-a-speed-check) · [How it works inside](../performance.md)

**Do you only want to know how fast TGDrive is, and what makes it faster?** Read
[How fast is TGDrive](../speed.md). This page holds every raw number behind it, and shows how to
repeat each measurement. To find the slowest part of **your own** server, run the
[speed check](../performance-tuning.md#run-a-speed-check): it takes two minutes and is safe on a
drive that you use. This suite is not.

**On this page:** [Results](#results) · [How to read the results](#how-to-read-the-results) ·
[What is measured](#what-is-measured) · [How the published runs were made](#how-the-published-runs-were-made) ·
[Repeat the measurement](#repeat-the-measurement) · [Very large drives](#very-large-drives) ·
[Comparisons by hand](#comparisons-by-hand)

## Results

`python -m scripts.benchmark report` writes this part from the files in [`results/`](results/).
Do not edit it by hand.

<!-- results:start -->

| Run | Repeated | Date | Revision | Hardware | Cores | Memory MiB | Used at the start MiB | Accounts | Uploads at once | Files in the drive | Load from |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 139 | 1 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, 2 bots | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 138 | 2 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, 4 bots | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 139 | 4 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, 8 bots | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 139 | 8 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, MongoDB on the same server | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 154 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, MongoDB 10 ms away | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, simulated distance to MongoDB | 4 | 8192 | 155 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, MongoDB 100 ms away | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, simulated distance to MongoDB | 4 | 8192 | 158 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, MongoDB 40 ms away | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, simulated distance to MongoDB | 4 | 8192 | 157 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, 1,000 items | 3 | 2026-12-29 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 115 | 0 | 4 | 960 | the same server, other cores |
| 4 CPU, 8 GB, 100,000 items | 3 | 2026-12-29 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 156 | 0 | 4 | 96000 | the same server, other cores |
| 4 CPU, 8 GB, 1,000,000 items | 3 | 2026-12-29 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 429 | 0 | 4 | 960000 | the same server, other cores |
| 4 CPU, 8 GB, line of 100 Mbps | 1 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server, line limited | 4 | 8192 | 144 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 1 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server, line limited | 4 | 8192 | 710 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, line of 500 Mbps | 1 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server, line limited | 4 | 8192 | 145 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 1 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server, line limited | 4 | 8192 | 694 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, long load | 1 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 121 | 11 | 4 | 24 | the same server, other cores |
| 1 CPU, 512 MB | 3 | 2026-12-28 | 7e88039b | App limited to 1 CPU, 512 MB, MongoDB on the same server | 1 | 512 | 139 | 11 | 2 | 24 | the same server, other cores |
| 1 CPU, 512 MB, restart | 1 | 2026-12-28 | 7e88039b | App limited to 1 CPU, 512 MB, MongoDB on the same server | 1 | 512 | 383 | 11 | 2 | 24 | the same server, other cores |
| 1 CPU, 1 GB | 3 | 2026-12-28 | 7e88039b | App limited to 1 CPU, 1 GB, MongoDB on the same server | 1 | 1024 | 140 | 11 | 2 | 24 | the same server, other cores |
| 2 CPU, 4 GB | 3 | 2026-12-28 | 7e88039b | App limited to 2 CPU, 4 GB, MongoDB on the same server | 2 | 4096 | 139 | 11 | 2 | 24 | the same server, other cores |
| 4 CPU, 8 GB | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 140 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, restart | 1 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 2696 | 11 | 4 | 24 | the same server, other cores |
| 8 CPU, 12 GB | 3 | 2026-12-28 | 7e88039b | App limited to 8 CPU, 12 GB, MongoDB on the same server | 8 | 12288 | 139 | 11 | 8 | 24 | the same server, other cores |
| 12 CPU, 16 GB | 3 | 2026-12-28 | 7e88039b | App limited to 12 CPU, 16 GB, MongoDB on the same server | 12 | 16384 | 141 | 11 | 12 | 24 | the same server, other cores |
| 4 CPU, 8 GB, Concurrent transfers 16 | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 143 | 11 | 16 | 24 | the same server, other cores |
| 4 CPU, 8 GB, Concurrent transfers 8 | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 143 | 11 | 8 | 24 | the same server, other cores |

### People browsing

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Requests/s | Downloads Mbps | Errors | CPU % | Memory MiB | Ping p95 ms | Load CPU % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, MongoDB on the same server | 100 people | 3 | 2441 | 3.2 | 26.3 | 46.1 | 153.6 | - | 0 | 12.1 | 157 | 17.3 | 7 |
| 4 CPU, 8 GB, MongoDB 10 ms away | 100 people | 3 | 2432 | 3.1 | 33.7 | 55.7 | 152.1 | - | 0 | 12.4 | 158 | 18 | 7 |
| 4 CPU, 8 GB, MongoDB 100 ms away | 100 people | 3 | 2345 | 3.6 | 124.7 | 158.7 | 148.7 | - | 0 | 13 | 160 | 23.8 | 7 |
| 4 CPU, 8 GB, MongoDB 40 ms away | 100 people | 3 | 2406 | 3.1 | 53.6 | 74.4 | 151 | - | 0 | 12.1 | 161 | 16.4 | 7 |
| 4 CPU, 8 GB, 1,000 items | 100 people | 3 | 2441 | 3.6 | 10.2 | 15.8 | 153.7 | - | 0 | 14.4 | 115 | 3.8 | 10 |
| 4 CPU, 8 GB, 100,000 items | 100 people | 3 | 2144 | 53.9 | 336.5 | 467.2 | 135.2 | - | 0 | 23.8 | 163 | 147.3 | 9 |
| 4 CPU, 8 GB, 1,000,000 items | 100 people | 3 | 1532 | 57.1 | 1105.8 | 10996.1 | 67.8 | - | 0 | 27.1 | 485 | 179.6 | 5 |
| 4 CPU, 8 GB, line of 100 Mbps | 25 people | 1 | 601 | 3.1 | 69.2 | 83.5 | 38.2 | - | 0 | 4.4 | 149 | 36.4 | 3 |
| 4 CPU, 8 GB, line of 100 Mbps | 25 people during 4 downloads | 1 | 510 | 44.6 | 905.8 | 2638.6 | 29 | 86.5 | 0 | 5 | 716 | 66.8 | 9 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 25 people during 4 downloads | 1 | 604 | 6.8 | 74.7 | 118.7 | 38.8 | 68.1 | 0 | 5.4 | 746 | 79.3 | 5 |
| 4 CPU, 8 GB, line of 500 Mbps | 25 people | 1 | 597 | 3 | 31.3 | 42.2 | 37.6 | - | 0 | 4.8 | 148 | 7 | 3 |
| 4 CPU, 8 GB, line of 500 Mbps | 25 people during 4 downloads | 1 | 567 | 20.3 | 42.6 | 984.5 | 35.5 | 468.9 | 0 | 7.2 | 702 | 21.1 | 14 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 25 people during 4 downloads | 1 | 614 | 3.6 | 30.2 | 44.7 | 38.5 | 311.8 | 0 | 12.7 | 791 | 15.2 | 14 |
| 1 CPU, 512 MB | 100 people | 3 | 2425 | 2.7 | 31.3 | 53.1 | 152.4 | - | 0 | 43.5 | 144 | 16.6 | 7 |
| 1 CPU, 512 MB | 300 people | 3 | 6522 | 60.4 | 255.2 | 348.4 | 411.1 | - | 0 | 92.6 | 150 | 87.1 | 13 |
| 1 CPU, 512 MB | 600 people | 3 | 7632 | 281.8 | 753 | 14182.8 | 469.5 | - | 0 | 100 | 157 | 218.5 | 16 |
| 1 CPU, 512 MB | 1000 people | 3 | 8291 | 295.1 | 14669.8 | 15001.5 | 486.6 | - | 0 | 100 | 157 | 183.3 | 17 |
| 1 CPU, 1 GB | 100 people | 3 | 2442 | 2.6 | 26 | 69.5 | 153.4 | - | 0 | 45.4 | 143 | 10.5 | 6 |
| 1 CPU, 1 GB | 300 people | 3 | 7030 | 24.5 | 127.7 | 175.6 | 442.1 | - | 0 | 91.3 | 151 | 50.6 | 13 |
| 1 CPU, 1 GB | 600 people | 3 | 7654 | 339.4 | 847.3 | 14391.5 | 461.3 | - | 0 | 100 | 162 | 194.3 | 16 |
| 1 CPU, 1 GB | 1000 people | 3 | 8285 | 336.2 | 14833.8 | 15168.4 | 480.2 | - | 0 | 100 | 161 | 181 | 17 |
| 2 CPU, 4 GB | 100 people | 3 | 2440 | 3.1 | 31.3 | 57 | 153.1 | - | 0 | 27.4 | 142 | 16.6 | 6 |
| 2 CPU, 4 GB | 300 people | 3 | 5951 | 95.4 | 494.5 | 859.9 | 370.9 | - | 0 | 49.5 | 153 | 148.1 | 12 |
| 2 CPU, 4 GB | 600 people | 3 | 6126 | 472.1 | 1712.2 | 14424.5 | 370.7 | - | 0 | 51.9 | 162 | 240.5 | 15 |
| 2 CPU, 4 GB | 1000 people | 3 | 7004 | 367 | 15085.2 | 15396.3 | 401.9 | - | 0 | 52 | 162 | 216.2 | 16 |
| 4 CPU, 8 GB | 100 people | 3 | 2442 | 2.8 | 24 | 43.6 | 153.6 | - | 0 | 11.3 | 143 | 13.2 | 7 |
| 4 CPU, 8 GB | 300 people | 3 | 6293 | 79.6 | 311.8 | 514.5 | 392.8 | - | 0 | 25.3 | 150 | 114.4 | 14 |
| 4 CPU, 8 GB | 600 people | 3 | 6866 | 346.6 | 996.2 | 14413.1 | 419 | - | 0 | 25.9 | 157 | 207 | 15 |
| 4 CPU, 8 GB | 1000 people | 3 | 7337 | 296.8 | 15166.1 | 15386.4 | 416.2 | - | 0 | 25.9 | 159 | 192.8 | 16 |
| 8 CPU, 12 GB | 100 people | 3 | 2435 | 2.9 | 17.6 | 26.6 | 152.8 | - | 0 | 5.9 | 143 | 7.5 | 7 |
| 8 CPU, 12 GB | 300 people | 3 | 6782 | 29.3 | 189 | 273.5 | 423.7 | - | 0 | 12.2 | 148 | 67.9 | 14 |
| 8 CPU, 12 GB | 600 people | 3 | 7132 | 275 | 933.9 | 14483.3 | 432.2 | - | 0 | 13 | 158 | 205.6 | 15 |
| 8 CPU, 12 GB | 1000 people | 3 | 7928 | 351.1 | 14829.9 | 15197.6 | 461.2 | - | 0 | 13.1 | 158 | 172.3 | 16 |
| 12 CPU, 16 GB | 100 people | 3 | 2442 | 3.3 | 19.8 | 40 | 153.5 | - | 0 | 4.3 | 144 | 6.8 | 8 |
| 12 CPU, 16 GB | 300 people | 3 | 6626 | 54 | 216.8 | 326.7 | 414.5 | - | 0 | 8.3 | 149 | 81.4 | 14 |
| 12 CPU, 16 GB | 600 people | 3 | 7211 | 270 | 864.2 | 14401.9 | 440 | - | 0 | 8.7 | 156 | 183.4 | 15 |
| 12 CPU, 16 GB | 1000 people | 3 | 7924 | 324.3 | 14866.7 | 15138.3 | 462.2 | - | 0 | 8.7 | 157 | 188.1 | 16 |

### Drive pages

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, MongoDB on the same server | a folder with 100 items, first time | 3 | 20 | 7.9 | 9.6 | 10 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | a folder with 100 items, by size | 3 | 20 | 9.4 | 10.4 | 11.5 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | a folder with 100 items, opened before | 3 | 20 | 1.6 | 1.9 | 1.9 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | search for a common word | 3 | 20 | 5.1 | 5.5 | 5.7 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | search for a rare word | 3 | 20 | 2.3 | 2.8 | 3.1 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | recent files | 3 | 20 | 3.1 | 3.6 | 4.4 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | status | 3 | 20 | 1.5 | 1.9 | 1.9 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | a folder with 100 items, first time | 3 | 20 | 34.8 | 37.3 | 38 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | a folder with 100 items, by size | 3 | 20 | 34.9 | 36.8 | 37.2 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | a folder with 100 items, opened before | 3 | 20 | 2 | 2.3 | 2.8 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | search for a common word | 3 | 20 | 19.8 | 21.1 | 21.5 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | search for a rare word | 3 | 20 | 14.4 | 15.6 | 15.8 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | recent files | 3 | 20 | 15.3 | 16.3 | 16.7 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | status | 3 | 20 | 1.4 | 1.7 | 2.1 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | a folder with 100 items, first time | 3 | 20 | 255.9 | 258.2 | 259 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | a folder with 100 items, by size | 3 | 20 | 256.3 | 257.6 | 287.3 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | a folder with 100 items, opened before | 3 | 20 | 1.7 | 2.5 | 2.9 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | search for a common word | 3 | 20 | 143.3 | 144.2 | 144.9 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | search for a rare word | 3 | 20 | 104.8 | 105.4 | 106.2 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | recent files | 3 | 20 | 116 | 116.8 | 116.8 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | status | 3 | 20 | 1.4 | 1.6 | 2 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | a folder with 100 items, first time | 3 | 20 | 108.7 | 110.4 | 112.6 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | a folder with 100 items, by size | 3 | 20 | 109.5 | 110.1 | 110.3 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | a folder with 100 items, opened before | 3 | 20 | 1.5 | 2 | 2.5 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | search for a common word | 3 | 20 | 61.5 | 62.1 | 62.5 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | search for a rare word | 3 | 20 | 44.4 | 44.8 | 44.9 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | recent files | 3 | 20 | 49.1 | 49.6 | 49.8 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | status | 3 | 20 | 1.2 | 1.5 | 2.3 | 0 |
| 4 CPU, 8 GB, 1,000 items | a folder with 271 items, first time | 3 | 20 | 11.9 | 15.4 | 15.6 | 0 |
| 4 CPU, 8 GB, 1,000 items | a folder with 271 items, by size | 3 | 20 | 11.3 | 13.6 | 15.3 | 0 |
| 4 CPU, 8 GB, 1,000 items | a folder with 271 items, opened before | 3 | 20 | 1.9 | 2.5 | 3.5 | 0 |
| 4 CPU, 8 GB, 1,000 items | search for a common word | 3 | 20 | 10 | 10.9 | 11.1 | 0 |
| 4 CPU, 8 GB, 1,000 items | search for a rare word | 3 | 20 | 2.7 | 3.8 | 4.4 | 0 |
| 4 CPU, 8 GB, 1,000 items | recent files | 3 | 20 | 2.6 | 3.5 | 4.1 | 0 |
| 4 CPU, 8 GB, 1,000 items | status | 3 | 20 | 1 | 1.3 | 1.8 | 0 |
| 4 CPU, 8 GB, 100,000 items | a folder with 20153 items, first time | 3 | 20 | 28.4 | 35 | 36.7 | 0 |
| 4 CPU, 8 GB, 100,000 items | a folder with 20153 items, by size | 3 | 20 | 27.9 | 33.4 | 35.3 | 0 |
| 4 CPU, 8 GB, 100,000 items | a folder with 20153 items, opened before | 3 | 20 | 2.2 | 2.9 | 3.4 | 0 |
| 4 CPU, 8 GB, 100,000 items | search for a common word | 3 | 20 | 82.8 | 103.1 | 106.6 | 0 |
| 4 CPU, 8 GB, 100,000 items | search for a rare word | 3 | 20 | 3.6 | 4.6 | 5.2 | 0 |
| 4 CPU, 8 GB, 100,000 items | recent files | 3 | 20 | 2.6 | 3.9 | 4.5 | 0 |
| 4 CPU, 8 GB, 100,000 items | status | 3 | 20 | 1.1 | 1.4 | 1.5 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | a folder with 200200 items, first time | 3 | 20 | 132.1 | 160.2 | 173.1 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | a folder with 200200 items, by size | 3 | 20 | 128.4 | 159.2 | 180.7 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | a folder with 200200 items, opened before | 3 | 20 | 1.9 | 2.5 | 2.9 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | search for a common word | 3 | 20 | 121 | 165 | 185.7 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | search for a rare word | 3 | 20 | 2.8 | 4.2 | 4.3 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | recent files | 3 | 20 | 2.4 | 2.9 | 3.5 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | status | 3 | 20 | 1.1 | 1.6 | 1.7 | 0 |
| 1 CPU, 512 MB | a folder with 100 items, first time | 3 | 20 | 8.2 | 10.6 | 11 | 0 |
| 1 CPU, 512 MB | a folder with 100 items, by size | 3 | 20 | 7.5 | 8.5 | 11.4 | 0 |
| 1 CPU, 512 MB | a folder with 100 items, opened before | 3 | 20 | 1.4 | 1.7 | 1.8 | 0 |
| 1 CPU, 512 MB | search for a common word | 3 | 20 | 3.8 | 4.8 | 5.5 | 0 |
| 1 CPU, 512 MB | search for a rare word | 3 | 20 | 1.8 | 2 | 2.1 | 0 |
| 1 CPU, 512 MB | recent files | 3 | 20 | 2.3 | 2.6 | 3.7 | 0 |
| 1 CPU, 512 MB | status | 3 | 20 | 1.2 | 1.3 | 1.5 | 0 |
| 1 CPU, 1 GB | a folder with 100 items, first time | 3 | 20 | 7.8 | 9.7 | 11.5 | 0 |
| 1 CPU, 1 GB | a folder with 100 items, by size | 3 | 20 | 8.3 | 10.2 | 10.6 | 0 |
| 1 CPU, 1 GB | a folder with 100 items, opened before | 3 | 20 | 1.4 | 1.8 | 2.2 | 0 |
| 1 CPU, 1 GB | search for a common word | 3 | 20 | 3.4 | 5 | 5.5 | 0 |
| 1 CPU, 1 GB | search for a rare word | 3 | 20 | 1.9 | 2.1 | 2.3 | 0 |
| 1 CPU, 1 GB | recent files | 3 | 20 | 2.2 | 2.7 | 2.8 | 0 |
| 1 CPU, 1 GB | status | 3 | 20 | 1.1 | 1.2 | 1.3 | 0 |
| 2 CPU, 4 GB | a folder with 100 items, first time | 3 | 20 | 9.1 | 10.6 | 11.5 | 0 |
| 2 CPU, 4 GB | a folder with 100 items, by size | 3 | 20 | 8.7 | 10.8 | 11.1 | 0 |
| 2 CPU, 4 GB | a folder with 100 items, opened before | 3 | 20 | 2.1 | 2.6 | 2.7 | 0 |
| 2 CPU, 4 GB | search for a common word | 3 | 20 | 4.1 | 6 | 7 | 0 |
| 2 CPU, 4 GB | search for a rare word | 3 | 20 | 2.1 | 2.6 | 3.2 | 0 |
| 2 CPU, 4 GB | recent files | 3 | 20 | 3.1 | 3.6 | 3.6 | 0 |
| 2 CPU, 4 GB | status | 3 | 20 | 1.3 | 1.6 | 1.7 | 0 |
| 4 CPU, 8 GB | a folder with 100 items, first time | 3 | 20 | 9.1 | 11.7 | 12.6 | 0 |
| 4 CPU, 8 GB | a folder with 100 items, by size | 3 | 20 | 9.2 | 12.2 | 14 | 0 |
| 4 CPU, 8 GB | a folder with 100 items, opened before | 3 | 20 | 1.8 | 2.5 | 2.5 | 0 |
| 4 CPU, 8 GB | search for a common word | 3 | 20 | 4.9 | 6 | 6.2 | 0 |
| 4 CPU, 8 GB | search for a rare word | 3 | 20 | 2.1 | 2.6 | 2.9 | 0 |
| 4 CPU, 8 GB | recent files | 3 | 20 | 2.6 | 3 | 3.1 | 0 |
| 4 CPU, 8 GB | status | 3 | 20 | 1.3 | 1.6 | 1.6 | 0 |
| 8 CPU, 12 GB | a folder with 100 items, first time | 3 | 20 | 9.2 | 12.2 | 12.7 | 0 |
| 8 CPU, 12 GB | a folder with 100 items, by size | 3 | 20 | 8.5 | 9.8 | 11.3 | 0 |
| 8 CPU, 12 GB | a folder with 100 items, opened before | 3 | 20 | 1.8 | 2.4 | 2.6 | 0 |
| 8 CPU, 12 GB | search for a common word | 3 | 20 | 5 | 6.8 | 6.9 | 0 |
| 8 CPU, 12 GB | search for a rare word | 3 | 20 | 2.1 | 2.9 | 3.1 | 0 |
| 8 CPU, 12 GB | recent files | 3 | 20 | 2.8 | 3.7 | 4 | 0 |
| 8 CPU, 12 GB | status | 3 | 20 | 1.3 | 1.6 | 1.6 | 0 |
| 12 CPU, 16 GB | a folder with 100 items, first time | 3 | 20 | 9.5 | 11.8 | 12.6 | 0 |
| 12 CPU, 16 GB | a folder with 100 items, by size | 3 | 20 | 9.4 | 11.3 | 11.4 | 0 |
| 12 CPU, 16 GB | a folder with 100 items, opened before | 3 | 20 | 1.8 | 2.4 | 2.7 | 0 |
| 12 CPU, 16 GB | search for a common word | 3 | 20 | 5.4 | 6.7 | 7.3 | 0 |
| 12 CPU, 16 GB | search for a rare word | 3 | 20 | 2.1 | 2.8 | 3.1 | 0 |
| 12 CPU, 16 GB | recent files | 3 | 20 | 2.8 | 4.2 | 4.9 | 0 |
| 12 CPU, 16 GB | status | 3 | 20 | 1.4 | 1.6 | 2.2 | 0 |

### Changes

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, MongoDB on the same server | create a folder | 3 | 20 | 8.3 | 10.8 | 10.9 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | rename a folder | 3 | 20 | 8.9 | 11.1 | 11.4 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | trash a folder | 3 | 20 | 10.4 | 12.9 | 13.9 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | restore a folder | 3 | 20 | 12.1 | 13.7 | 14.3 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | create a folder | 3 | 20 | 52.6 | 55 | 55.4 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | rename a folder | 3 | 20 | 63.8 | 66.9 | 71.3 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | trash a folder | 3 | 20 | 75.9 | 78.3 | 79.5 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | restore a folder | 3 | 20 | 98.7 | 101.9 | 104 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | create a folder | 3 | 20 | 414.2 | 415.8 | 418.1 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | rename a folder | 3 | 20 | 516.2 | 517.7 | 521.1 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | trash a folder | 3 | 20 | 618.3 | 620.1 | 621.2 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | restore a folder | 3 | 20 | 823 | 825 | 828.3 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | create a folder | 3 | 20 | 174.1 | 175.9 | 176.5 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | rename a folder | 3 | 20 | 215.8 | 217.9 | 218.4 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | trash a folder | 3 | 20 | 258.2 | 260.3 | 261.1 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | restore a folder | 3 | 20 | 342.7 | 344.8 | 345 | 0 |
| 4 CPU, 8 GB, 1,000 items | create a folder | 3 | 20 | 10.9 | 12.9 | 13.2 | 0 |
| 4 CPU, 8 GB, 1,000 items | rename a folder | 3 | 20 | 11.8 | 15.6 | 16 | 0 |
| 4 CPU, 8 GB, 1,000 items | trash a folder | 3 | 20 | 12.7 | 16.3 | 16.9 | 0 |
| 4 CPU, 8 GB, 1,000 items | restore a folder | 3 | 20 | 14.5 | 19.9 | 20.3 | 0 |
| 4 CPU, 8 GB, 100,000 items | create a folder | 3 | 20 | 10.7 | 12.6 | 15.3 | 0 |
| 4 CPU, 8 GB, 100,000 items | rename a folder | 3 | 20 | 11.2 | 14 | 14.8 | 0 |
| 4 CPU, 8 GB, 100,000 items | trash a folder | 3 | 20 | 12.4 | 15.4 | 16.1 | 0 |
| 4 CPU, 8 GB, 100,000 items | restore a folder | 3 | 20 | 14.6 | 18.6 | 20.1 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | create a folder | 3 | 20 | 10.8 | 13.1 | 14.8 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | rename a folder | 3 | 20 | 11.8 | 15.4 | 17.1 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | trash a folder | 3 | 20 | 12.4 | 16.5 | 20 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | restore a folder | 3 | 20 | 14.8 | 20.6 | 23.3 | 0 |
| 1 CPU, 512 MB | create a folder | 3 | 20 | 7.6 | 10.1 | 11.6 | 0 |
| 1 CPU, 512 MB | rename a folder | 3 | 20 | 8.1 | 10.3 | 10.9 | 0 |
| 1 CPU, 512 MB | trash a folder | 3 | 20 | 8.9 | 10 | 10.8 | 0 |
| 1 CPU, 512 MB | restore a folder | 3 | 20 | 10.6 | 12 | 13.2 | 0 |
| 1 CPU, 1 GB | create a folder | 3 | 20 | 7.1 | 9.3 | 10 | 0 |
| 1 CPU, 1 GB | rename a folder | 3 | 20 | 7.9 | 9.4 | 10.5 | 0 |
| 1 CPU, 1 GB | trash a folder | 3 | 20 | 8.8 | 10.4 | 12.9 | 0 |
| 1 CPU, 1 GB | restore a folder | 3 | 20 | 10.1 | 13.9 | 14 | 0 |
| 2 CPU, 4 GB | create a folder | 3 | 20 | 8.5 | 11.2 | 11.5 | 0 |
| 2 CPU, 4 GB | rename a folder | 3 | 20 | 9.1 | 10.7 | 11.5 | 0 |
| 2 CPU, 4 GB | trash a folder | 3 | 20 | 9.3 | 13.2 | 13.4 | 0 |
| 2 CPU, 4 GB | restore a folder | 3 | 20 | 11.3 | 14.9 | 16.2 | 0 |
| 4 CPU, 8 GB | create a folder | 3 | 20 | 9.1 | 11.4 | 11.8 | 0 |
| 4 CPU, 8 GB | rename a folder | 3 | 20 | 10 | 13.1 | 14.9 | 0 |
| 4 CPU, 8 GB | trash a folder | 3 | 20 | 10.7 | 13.4 | 15.3 | 0 |
| 4 CPU, 8 GB | restore a folder | 3 | 20 | 12.5 | 16.5 | 16.7 | 0 |
| 8 CPU, 12 GB | create a folder | 3 | 20 | 7.8 | 10.6 | 11.2 | 0 |
| 8 CPU, 12 GB | rename a folder | 3 | 20 | 7.9 | 10.8 | 12 | 0 |
| 8 CPU, 12 GB | trash a folder | 3 | 20 | 9.2 | 12.9 | 14.8 | 0 |
| 8 CPU, 12 GB | restore a folder | 3 | 20 | 10.8 | 13 | 14.8 | 0 |
| 12 CPU, 16 GB | create a folder | 3 | 20 | 9.6 | 12.5 | 14 | 0 |
| 12 CPU, 16 GB | rename a folder | 3 | 20 | 10.3 | 13 | 14.2 | 0 |
| 12 CPU, 16 GB | trash a folder | 3 | 20 | 10.5 | 13.2 | 13.8 | 0 |
| 12 CPU, 16 GB | restore a folder | 3 | 20 | 12.9 | 15.6 | 16.9 | 0 |

### Small uploads

| Run | Load | Runs | Accepted s | Saved s | Files/min | Lost | Twice | Wrong checksums | Errors | CPU % | Memory MiB | Ping p95 ms | Load CPU % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 100 files of 100 KiB | 1 | 6.9 | 322.8 | 19 | 0 | 0 | 0 | 0 | 30.2 | 162 | 2.6 | 1 |
| 4 CPU, 8 GB, 2 bots | 100 files of 100 KiB | 1 | 6 | 161.1 | 37 | 0 | 0 | 0 | 0 | 30.4 | 154 | 2.5 | 1 |
| 4 CPU, 8 GB, 4 bots | 100 files of 100 KiB | 1 | 4.9 | 99.1 | 61 | 0 | 0 | 0 | 0 | 30.4 | 153 | 3.4 | 1 |
| 4 CPU, 8 GB, 8 bots | 100 files of 100 KiB | 1 | 4.9 | 47.9 | 125 | 0 | 0 | 0 | 0 | 29.7 | 154 | 9.6 | 1 |
| 4 CPU, 8 GB, MongoDB on the same server | 100 files of 100 KiB | 1 | 4.8 | 48.2 | 124 | 0 | 0 | 0 | 0 | 26.3 | 155 | 7.9 | 1 |
| 4 CPU, 8 GB, MongoDB 10 ms away | 100 files of 100 KiB | 1 | 5.1 | 48.1 | 125 | 0 | 0 | 0 | 0 | 30.5 | 156 | 8.7 | 1 |
| 4 CPU, 8 GB, MongoDB 100 ms away | 100 files of 100 KiB | 1 | 21.1 | 63.1 | 95 | 0 | 0 | 0 | 0 | 8 | 157 | 6.2 | 1 |
| 4 CPU, 8 GB, MongoDB 40 ms away | 100 files of 100 KiB | 1 | 9.3 | 48.5 | 124 | 0 | 0 | 0 | 0 | 15.9 | 161 | 3.6 | 1 |
| 1 CPU, 512 MB | 100 files of 100 KiB | 1 | 2.7 | 47.5 | 126 | 0 | 0 | 0 | 0 | 75.1 | 142 | 4.3 | 1 |
| 1 CPU, 1 GB | 100 files of 100 KiB | 1 | 3.6 | 47.6 | 126 | 0 | 0 | 0 | 0 | 92.8 | 146 | 5.8 | 1 |
| 2 CPU, 4 GB | 100 files of 100 KiB | 1 | 5.4 | 47.9 | 125 | 0 | 0 | 0 | 0 | 61.1 | 148 | 10 | 2 |
| 4 CPU, 8 GB | 100 files of 100 KiB | 3 | 3.9 | 48.4 | 124 | 0 | 0 | 0 | 0 | 24 | 154 | 5.9 | 1 |
| 8 CPU, 12 GB | 100 files of 100 KiB | 1 | 5.4 | 47.9 | 125 | 0 | 0 | 0 | 0 | 15.2 | 152 | 11.6 | 1 |
| 12 CPU, 16 GB | 100 files of 100 KiB | 1 | 5.8 | 48 | 125 | 0 | 0 | 0 | 0 | 10.2 | 155 | 12.6 | 1 |
| 4 CPU, 8 GB, Concurrent transfers 16 | 100 files of 100 KiB | 3 | 4.8 | 42.2 | 142 | 0 | 0 | 0 | 0 | 30.4 | 2162 | 10.1 | 1 |
| 4 CPU, 8 GB, Concurrent transfers 8 | 100 files of 100 KiB | 3 | 4.2 | 42.1 | 142 | 0 | 0 | 0 | 0 | 25.9 | 2130 | 8.3 | 1 |

### Large upload

| Run | Load | Runs | To the server Mbps | Then to Telegram s | Whole way Mbps | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 1024 MiB | 3 | 1034.3 | 64 | 115.8 | 23.1 | 1227 | 3.8 | 6 | 66 |
| 4 CPU, 8 GB, 2 bots | 1024 MiB | 3 | 1041.8 | 34.8 | 199.6 | 23.3 | 1229 | 4.3 | 9 | 85 |
| 4 CPU, 8 GB, 4 bots | 1024 MiB | 3 | 1002.8 | 20.1 | 299.8 | 23.9 | 1255 | 4.6 | 12 | 60 |
| 4 CPU, 8 GB, 8 bots | 1024 MiB | 3 | 1018.4 | 19.8 | 303.9 | 22.9 | 1248 | 4.7 | 12 | 58 |
| 4 CPU, 8 GB, line of 100 Mbps | 256 MiB | 1 | 834 | 25.3 | 77 | 17.2 | 443 | 7.9 | 5 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 256 MiB | 1 | 869.6 | 33.7 | 59.4 | 14.2 | 996 | 11.9 | 4 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps | 256 MiB | 1 | 860.2 | 10.7 | 162.8 | 17.4 | 441 | 6.7 | 9 | 6 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 256 MiB | 1 | 855.5 | 9.7 | 176.1 | 18.3 | 1021 | 8.7 | 8 | 0 |
| 1 CPU, 512 MB | 1024 MiB | 3 | 941.2 | 19.9 | 296.5 | 89 | 512 | 5.4 | 12 | 50 |
| 1 CPU, 1 GB | 1024 MiB | 3 | 870.5 | 20.1 | 288.7 | 91.1 | 1024 | 5.4 | 12 | 47 |
| 2 CPU, 4 GB | 1024 MiB | 3 | 930.5 | 19.8 | 302.1 | 49.3 | 1244 | 5.6 | 12 | 54 |
| 4 CPU, 8 GB | 1024 MiB | 3 | 952.5 | 18.3 | 316.8 | 23 | 1247 | 4.8 | 16 | 55 |
| 8 CPU, 12 GB | 1024 MiB | 3 | 927.3 | 20.1 | 299.7 | 11.7 | 1257 | 5 | 12 | 49 |
| 12 CPU, 16 GB | 1024 MiB | 3 | 934.6 | 19.8 | 296 | 7.7 | 1253 | 5.1 | 12 | 54 |

### Large download

| Run | Load | Runs | First byte ms | Mbps | Checksum | Broken | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 1024 MiB, cold | 3 | 543.4 | 143.6 | equal | 0 | 14.2 | 2295 | 3.5 | 3 | 35 |
| 4 CPU, 8 GB, 1 bot | 1024 MiB, warm | 3 | 9.1 | 5384.2 | equal | 0 | 13.7 | 2295 | 2.7 | 72 | 0 |
| 4 CPU, 8 GB, 2 bots | 1024 MiB, cold | 3 | 515.4 | 264.6 | equal | 0 | 24.3 | 2313 | 5.2 | 5 | 34 |
| 4 CPU, 8 GB, 2 bots | 1024 MiB, warm | 3 | 11.3 | 5318.3 | equal | 0 | 23.6 | 2313 | 2.8 | 71 | 0 |
| 4 CPU, 8 GB, 4 bots | 1024 MiB, cold | 3 | 491.2 | 494.4 | equal | 0 | 30.6 | 2392 | 18.6 | 9 | 0 |
| 4 CPU, 8 GB, 4 bots | 1024 MiB, warm | 3 | 10.5 | 5303.1 | equal | 0 | 30.3 | 2417 | 3.1 | 71 | 0 |
| 4 CPU, 8 GB, 8 bots | 1024 MiB, cold | 3 | 2806.9 | 502.8 | equal | 0 | 30.8 | 2387 | 30.1 | 7 | 0 |
| 4 CPU, 8 GB, 8 bots | 1024 MiB, warm | 3 | 10.4 | 4987.2 | equal | 0 | 29.2 | 2392 | 2.8 | 70 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps | 256 MiB, cold | 1 | 533.9 | 84.9 | equal | 0 | 8.1 | 746 | 26.3 | 5 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps | 256 MiB, warm | 1 | 11.7 | 95.4 | equal | 0 | 6.6 | 758 | 23.9 | 5 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 256 MiB, cold | 1 | 607.6 | 57.8 | equal | 0 | 7.3 | 745 | 6.5 | 4 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 256 MiB, warm | 1 | 18.8 | 69.6 | equal | 0 | 6 | 746 | 6 | 5 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps | 256 MiB, cold | 1 | 811.6 | 145.2 | equal | 0 | 17.6 | 802 | 32.1 | 5 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps | 256 MiB, warm | 1 | 11.5 | 477.4 | equal | 0 | 17.6 | 802 | 7.7 | 13 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 256 MiB, cold | 1 | 454.8 | 193.1 | equal | 0 | 18.6 | 790 | 9.5 | 9 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 256 MiB, warm | 1 | 40.1 | 340.9 | equal | 0 | 18.6 | 791 | 2 | 14 | 0 |
| 1 CPU, 512 MB | 1024 MiB, cold | 3 | 2754.5 | 352.5 | equal | 0 | 84.6 | 512 | 27.1 | 6 | 0 |
| 1 CPU, 512 MB | 1024 MiB, warm | 3 | 18.5 | 590.3 | equal | 0 | 83.9 | 512 | 19.3 | 10 | 0 |
| 1 CPU, 1 GB | 1024 MiB, cold | 3 | 2786.3 | 393.1 | equal | 0 | 96.6 | 1020 | 49.2 | 6 | 0 |
| 1 CPU, 1 GB | 1024 MiB, warm | 3 | 20.1 | 979.4 | equal | 0 | 98.6 | 1024 | 65.8 | 16 | 0 |
| 2 CPU, 4 GB | 1024 MiB, cold | 3 | 2843.8 | 358.9 | equal | 0 | 57.4 | 1847 | 31.6 | 6 | 0 |
| 2 CPU, 4 GB | 1024 MiB, warm | 3 | 20.5 | 1329.1 | equal | 0 | 63.3 | 2084 | 30.7 | 21 | 0 |
| 4 CPU, 8 GB | 1024 MiB, cold | 3 | 581.7 | 501.6 | equal | 0 | 30 | 2302 | 41.3 | 8 | 0 |
| 4 CPU, 8 GB | 1024 MiB, warm | 3 | 9.9 | 5243.4 | equal | 0 | 30.1 | 2317 | 2.9 | 71 | 0 |
| 8 CPU, 12 GB | 1024 MiB, cold | 3 | 2773.1 | 422.9 | equal | 0 | 15.1 | 2465 | 38.8 | 7 | 0 |
| 8 CPU, 12 GB | 1024 MiB, warm | 3 | 12.2 | 5202.7 | equal | 0 | 14.8 | 2525 | 3.2 | 70 | 0 |
| 12 CPU, 16 GB | 1024 MiB, cold | 3 | 631.9 | 489.6 | equal | 0 | 10 | 2415 | 44.6 | 7 | 0 |
| 12 CPU, 16 GB | 1024 MiB, warm | 3 | 12.8 | 5089.4 | equal | 0 | 10.4 | 2522 | 3.4 | 72 | 0 |

### Several files, upload

| Run | Load | Runs | On the server s | In Telegram s | Whole way Mbps | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 8 files of 128 MiB | 3 | 4.4 | 65.4 | 131.4 | 51.4 | 2219 | 5.1 | 7 | 49 |
| 4 CPU, 8 GB, 2 bots | 8 files of 128 MiB | 3 | 4.2 | 40.8 | 210.6 | 54.7 | 2452 | 5.7 | 10 | 53 |
| 4 CPU, 8 GB, 4 bots | 8 files of 128 MiB | 3 | 4.5 | 29.4 | 291.9 | 53.2 | 2742 | 27.5 | 13 | 86 |
| 4 CPU, 8 GB, 8 bots | 8 files of 128 MiB | 3 | 4.5 | 34.8 | 246.5 | 53 | 2727 | 13.8 | 11 | 60 |
| 4 CPU, 8 GB | 8 files of 128 MiB | 3 | 4.7 | 24.6 | 349.5 | 48.1 | 2880 | 23.7 | 16 | 0 |
| 4 CPU, 8 GB, Concurrent transfers 16 | 8 files of 128 MiB | 3 | 4.7 | 40 | 214.6 | 50.2 | 1258 | 7 | 10 | 67 |
| 4 CPU, 8 GB, Concurrent transfers 8 | 8 files of 128 MiB | 3 | 4.7 | 40.7 | 210.9 | 52.2 | 1284 | 5.6 | 10 | 69 |

### Several files, download

| Run | Load | Runs | Seconds | Total Mbps | Checksum | Broken | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 8 files of 128 MiB, cold | 3 | 61.9 | 138.8 | equal | 0 | 18.8 | 3000 | 6.5 | 3 | 45 |
| 4 CPU, 8 GB, 2 bots | 8 files of 128 MiB, cold | 3 | 30.7 | 279.9 | equal | 0 | 28.6 | 3335 | 18.4 | 6 | 0 |
| 4 CPU, 8 GB, 4 bots | 8 files of 128 MiB, cold | 3 | 23.4 | 366.4 | equal | 0 | 29.7 | 3245 | 32.1 | 7 | 0 |
| 4 CPU, 8 GB, 8 bots | 8 files of 128 MiB, cold | 3 | 26.1 | 329.3 | equal | 0 | 29.9 | 2865 | 52.3 | 6 | 0 |
| 4 CPU, 8 GB | 8 files of 128 MiB, cold | 3 | 25.3 | 339.8 | equal | 0 | 29 | 2860 | 60.2 | 7 | 0 |
| 4 CPU, 8 GB, Concurrent transfers 16 | 8 files of 128 MiB, cold | 3 | 28.1 | 305.8 | equal | 0 | 29.1 | 2149 | 49.2 | 6 | 0 |
| 4 CPU, 8 GB, Concurrent transfers 8 | 8 files of 128 MiB, cold | 3 | 26.5 | 324.4 | equal | 0 | 29.1 | 2117 | 49.7 | 6 | 0 |

### Long upload

| Run | Load | Runs | First 20 s Mbps | Last third Mbps | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, long load | for 240 s | 1 | 156.5 | 600.3 | 59.3 | 2404 | 46.8 | 29 | 26 |

### Long download

| Run | Load | Runs | First 20 s Mbps | Last third Mbps | Broken | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, long load | for 240 s | 1 | 485.8 | 404.1 | 0 | 30.5 | 2658 | 80.2 | 8 | 0 |

### Seeking, first byte

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | cold cache | 3 | 20 | 126.8 | 159.3 | 321.4 | 0 |
| 4 CPU, 8 GB, 1 bot | warm cache | 3 | 20 | 2.1 | 6.3 | 7.4 | 0 |
| 4 CPU, 8 GB, 2 bots | cold cache | 3 | 20 | 115 | 166.2 | 168.2 | 0 |
| 4 CPU, 8 GB, 2 bots | warm cache | 3 | 20 | 2.2 | 6.8 | 10.8 | 0 |
| 4 CPU, 8 GB, 4 bots | cold cache | 3 | 20 | 112 | 122.1 | 129.5 | 0 |
| 4 CPU, 8 GB, 4 bots | warm cache | 3 | 20 | 2.1 | 5.4 | 9.2 | 0 |
| 4 CPU, 8 GB, 8 bots | cold cache | 3 | 20 | 115.2 | 128.3 | 130.4 | 0 |
| 4 CPU, 8 GB, 8 bots | warm cache | 3 | 20 | 2.1 | 5.6 | 7.2 | 0 |
| 1 CPU, 512 MB | cold cache | 3 | 20 | 124.5 | 257.9 | 569.9 | 0 |
| 1 CPU, 512 MB | warm cache | 3 | 20 | 6.1 | 15 | 20.5 | 0 |
| 1 CPU, 1 GB | cold cache | 3 | 20 | 127.7 | 486.2 | 488.1 | 0 |
| 1 CPU, 1 GB | warm cache | 3 | 20 | 1.8 | 10.6 | 12.9 | 0 |
| 2 CPU, 4 GB | cold cache | 3 | 20 | 117.3 | 426.7 | 468.1 | 0 |
| 2 CPU, 4 GB | warm cache | 3 | 20 | 2.6 | 6.6 | 8 | 0 |
| 4 CPU, 8 GB | cold cache | 3 | 20 | 118.5 | 428.2 | 456.3 | 0 |
| 4 CPU, 8 GB | warm cache | 3 | 20 | 2.3 | 4.3 | 11.2 | 0 |
| 8 CPU, 12 GB | cold cache | 3 | 20 | 115.2 | 429.9 | 514.5 | 0 |
| 8 CPU, 12 GB | warm cache | 3 | 20 | 2.6 | 6.2 | 8.6 | 0 |
| 12 CPU, 16 GB | cold cache | 3 | 20 | 114.3 | 215.5 | 326.7 | 0 |
| 12 CPU, 16 GB | warm cache | 3 | 20 | 2.6 | 5.4 | 8.3 | 0 |

### Viewers

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Stalls | Stalled s | Total Mbps | Errors | CPU % | Memory MiB | Ping p95 ms | Load CPU % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 10 at 6 Mbps, not cached | 3 | 40 | 5.3 | 311.5 | 393 | 0 | 0 | 83.9 | 0 | 14.9 | 528 | 2.9 | 2 |
| 4 CPU, 8 GB, 1 bot | 20 at 6 Mbps, not cached | 3 | 68 | 5.8 | 704.5 | 853 | 18 | 32.5 | 143.9 | 0 | 14.8 | 751 | 3.7 | 4 |
| 4 CPU, 8 GB, 1 bot | 40 at 6 Mbps, not cached | 3 | 85 | 8.1 | 1638.5 | 1864 | 41 | 373.6 | 143 | 0 | 16.1 | 956 | 4.9 | 4 |
| 4 CPU, 8 GB, 1 bot | 80 at 6 Mbps, not cached | 3 | 106 | 1237.8 | 3099.5 | 3266.1 | 26 | 339.7 | 145.6 | 0 | 18 | 1100 | 4.8 | 4 |
| 4 CPU, 8 GB, 2 bots | 10 at 6 Mbps, not cached | 3 | 40 | 6.2 | 180.8 | 215.9 | 0 | 0 | 86 | 0 | 13.7 | 1347 | 3.6 | 3 |
| 4 CPU, 8 GB, 2 bots | 20 at 6 Mbps, not cached | 3 | 80 | 9.2 | 350.3 | 449.9 | 0 | 0 | 167 | 0 | 20.7 | 1350 | 5.2 | 4 |
| 4 CPU, 8 GB, 2 bots | 40 at 6 Mbps, not cached | 3 | 136 | 9.7 | 764.3 | 874.9 | 33 | 35.8 | 285.3 | 0 | 24.6 | 1159 | 7.3 | 5 |
| 4 CPU, 8 GB, 2 bots | 80 at 6 Mbps, not cached | 3 | 199 | 22.6 | 1594.6 | 1775.6 | 80 | 491.9 | 370.9 | 0 | 26.5 | 1403 | 9 | 8 |
| 4 CPU, 8 GB, 4 bots | 10 at 6 Mbps, not cached | 3 | 40 | 6.1 | 169.7 | 433.7 | 0 | 0 | 86.4 | 0 | 14.4 | 1334 | 5.7 | 2 |
| 4 CPU, 8 GB, 4 bots | 20 at 6 Mbps, not cached | 3 | 80 | 15.9 | 322.1 | 355.7 | 0 | 0 | 171.7 | 0 | 18.4 | 839 | 10.8 | 3 |
| 4 CPU, 8 GB, 4 bots | 40 at 6 Mbps, not cached | 3 | 160 | 52.5 | 556 | 756.3 | 0 | 0 | 331.6 | 0 | 28.1 | 1360 | 17.8 | 6 |
| 4 CPU, 8 GB, 4 bots | 80 at 6 Mbps, not cached | 3 | 262 | 62.8 | 1115.2 | 1264 | 64 | 135.6 | 541.8 | 0 | 28.5 | 1715 | 20.2 | 9 |
| 4 CPU, 8 GB, 8 bots | 10 at 6 Mbps, not cached | 3 | 40 | 5.9 | 180 | 212.3 | 0 | 0 | 86.9 | 0 | 16.1 | 1424 | 5.1 | 2 |
| 4 CPU, 8 GB, 8 bots | 20 at 6 Mbps, not cached | 3 | 80 | 24.7 | 436.4 | 566.1 | 0 | 0 | 170.6 | 0 | 17.6 | 1575 | 20.1 | 4 |
| 4 CPU, 8 GB, 8 bots | 40 at 6 Mbps, not cached | 3 | 160 | 75.9 | 707.3 | 801 | 0 | 0 | 336.3 | 0 | 26.5 | 1390 | 33.5 | 6 |
| 4 CPU, 8 GB, 8 bots | 80 at 6 Mbps, not cached | 3 | 266 | 128.6 | 1228.4 | 1321.7 | 72 | 111.6 | 544.6 | 0 | 28 | 1631 | 38.3 | 9 |
| 4 CPU, 8 GB, line of 100 Mbps | 5 at 6 Mbps, cached | 1 | 20 | 21 | 50.1 | 69.8 | 0 | 0 | 41.7 | 0 | 2.5 | 750 | 62.1 | 3 |
| 4 CPU, 8 GB, line of 100 Mbps | 10 at 6 Mbps, cached | 1 | 38 | 26.2 | 41.1 | 43.5 | 3 | 1.7 | 75.4 | 0 | 2.5 | 694 | 63.1 | 7 |
| 4 CPU, 8 GB, line of 100 Mbps | 15 at 6 Mbps, cached | 1 | 47 | 19.3 | 33 | 35.3 | 24 | 86.8 | 76.5 | 0 | 2.3 | 698 | 44.7 | 16 |
| 4 CPU, 8 GB, line of 100 Mbps | 20 at 6 Mbps, cached | 1 | 52 | 18.9 | 29.4 | 33 | 28 | 145.4 | 90.3 | 0 | 2.1 | 703 | 36.8 | 19 |
| 4 CPU, 8 GB, line of 100 Mbps | 40 at 6 Mbps, cached | 1 | 47 | 47 | 66.2 | 68.2 | 2 | 11.5 | 86.6 | 0 | 1.8 | 721 | 70.9 | 20 |
| 4 CPU, 8 GB, line of 500 Mbps | 40 at 6 Mbps, cached | 1 | 160 | 13.7 | 22.1 | 28.5 | 1 | 1.4 | 305.7 | 0 | 5.3 | 825 | 19.7 | 30 |
| 4 CPU, 8 GB, line of 500 Mbps | 60 at 6 Mbps, cached | 1 | 187 | 15.3 | 61.6 | 104.4 | 77 | 121.3 | 368.1 | 0 | 9.1 | 790 | 21.8 | 46 |
| 4 CPU, 8 GB, line of 500 Mbps | 80 at 6 Mbps, cached | 1 | 210 | 27.5 | 182.6 | 239.1 | 63 | 386.1 | 429.3 | 0 | 6 | 790 | 34 | 52 |
| 4 CPU, 8 GB, line of 500 Mbps | 100 at 6 Mbps, cached | 1 | 212 | 30.1 | 193.8 | 214.8 | 95 | 784.3 | 405.9 | 0 | 10.2 | 804 | 33.8 | 60 |
| 1 CPU, 512 MB | 40 at 6 Mbps, cached | 3 | 160 | 23.4 | 72.6 | 89 | 0 | 0 | 341.7 | 0 | 78.9 | 512 | 6 | 6 |
| 1 CPU, 512 MB | 80 at 6 Mbps, cached | 3 | 320 | 128 | 277.2 | 297.8 | 0 | 0 | 671.9 | 0 | 69.7 | 512 | 13.1 | 11 |
| 1 CPU, 512 MB | 120 at 6 Mbps, cached | 3 | 480 | 306 | 488 | 530.8 | 0 | 0 | 952.4 | 0 | 99.6 | 512 | 14.2 | 15 |
| 1 CPU, 512 MB | 160 at 6 Mbps, cached | 3 | 527 | 437.5 | 819.8 | 994.3 | 160 | 156.5 | 1117.6 | 0 | 99.6 | 512 | 18 | 16 |
| 1 CPU, 512 MB | 200 at 6 Mbps, cached | 3 | 601 | 805.3 | 1201.7 | 1312.9 | 200 | 694.7 | 1156.9 | 0 | 99.7 | 512 | 12.6 | 18 |
| 1 CPU, 1 GB | 40 at 6 Mbps, cached | 3 | 160 | 11.2 | 38.7 | 53.9 | 0 | 0 | 354.2 | 0 | 95.5 | 1023 | 4.8 | 6 |
| 1 CPU, 1 GB | 80 at 6 Mbps, cached | 3 | 320 | 103.3 | 282.2 | 310.7 | 0 | 0 | 690.6 | 0 | 64 | 1024 | 18.1 | 10 |
| 1 CPU, 1 GB | 120 at 6 Mbps, cached | 3 | 480 | 192.1 | 378.2 | 408.6 | 1 | 0.2 | 983.6 | 0 | 83 | 1024 | 16.1 | 13 |
| 1 CPU, 1 GB | 160 at 6 Mbps, cached | 3 | 640 | 471.9 | 730.5 | 791.5 | 103 | 8.8 | 1250.1 | 0 | 99.7 | 1024 | 16.9 | 17 |
| 1 CPU, 1 GB | 200 at 6 Mbps, cached | 3 | 657 | 560.7 | 991.9 | 1029.1 | 199 | 208.5 | 1375.3 | 0 | 99.7 | 1024 | 15 | 18 |
| 2 CPU, 4 GB | 80 at 6 Mbps, cached | 3 | 321 | 5.1 | 19.6 | 36.7 | 0 | 0 | 711.8 | 0 | 59.5 | 2084 | 3.8 | 11 |
| 2 CPU, 4 GB | 120 at 6 Mbps, cached | 3 | 480 | 10.3 | 115.7 | 169.3 | 0 | 0 | 1054.2 | 0 | 31.8 | 1988 | 6.4 | 15 |
| 2 CPU, 4 GB | 160 at 6 Mbps, cached | 3 | 640 | 23.7 | 231.5 | 285.9 | 0 | 0 | 1339.5 | 0 | 40.4 | 2008 | 5.4 | 18 |
| 2 CPU, 4 GB | 200 at 6 Mbps, cached | 3 | 800 | 53.4 | 481.4 | 568.2 | 0 | 0 | 1626 | 0 | 52.6 | 2015 | 7.7 | 21 |
| 2 CPU, 4 GB | 300 at 6 Mbps, cached | 3 | 940 | 485.2 | 1040.9 | 1217 | 299 | 417.5 | 1942.9 | 0 | 57.3 | 1939 | 11.3 | 27 |
| 4 CPU, 8 GB | 120 at 6 Mbps, cached | 3 | 480 | 7.2 | 27 | 41.2 | 0 | 0 | 1067.6 | 0 | 29.9 | 2318 | 4.3 | 16 |
| 4 CPU, 8 GB | 200 at 6 Mbps, cached | 3 | 800 | 112 | 233.8 | 260.8 | 0 | 0 | 1741.3 | 0 | 15 | 2320 | 30.6 | 23 |
| 4 CPU, 8 GB | 300 at 6 Mbps, cached | 3 | 1200 | 264.6 | 726 | 861.2 | 0 | 0 | 2460.5 | 0 | 23.1 | 2325 | 20.8 | 30 |
| 4 CPU, 8 GB | 400 at 6 Mbps, cached | 3 | 1600 | 673.8 | 1196.7 | 1419.7 | 87 | 2.7 | 2968.2 | 0 | 33.7 | 2223 | 20.1 | 33 |
| 4 CPU, 8 GB | 600 at 6 Mbps, cached | 3 | 1816 | 963.4 | 4364.6 | 4638.4 | 987 | 3599.8 | 2977.9 | 0 | 37.6 | 2328 | 20.6 | 38 |
| 4 CPU, 8 GB | 10 at 6 Mbps, not cached | 3 | 40 | 8 | 198.3 | 290.6 | 0 | 0 | 87.3 | 0 | 13.8 | 1506 | 4.5 | 2 |
| 4 CPU, 8 GB | 20 at 6 Mbps, not cached | 3 | 80 | 25.1 | 465.1 | 676.4 | 0 | 0 | 171.3 | 0 | 18.4 | 932 | 16.9 | 3 |
| 4 CPU, 8 GB | 40 at 6 Mbps, not cached | 3 | 160 | 105.6 | 893.5 | 1121.2 | 0 | 0 | 334.2 | 0 | 27.5 | 1386 | 42.4 | 5 |
| 4 CPU, 8 GB | 80 at 6 Mbps, not cached | 3 | 259 | 452.7 | 1510.2 | 1600.3 | 77 | 122 | 527.3 | 0 | 29.3 | 1787 | 37.5 | 8 |
| 8 CPU, 12 GB | 120 at 6 Mbps, cached | 3 | 480 | 8.5 | 26 | 34.1 | 0 | 0 | 1067.7 | 0 | 14.8 | 2526 | 5.2 | 15 |
| 8 CPU, 12 GB | 200 at 6 Mbps, cached | 3 | 800 | 74.6 | 230.7 | 293 | 0 | 0 | 1761.1 | 0 | 8 | 2317 | 27.7 | 22 |
| 8 CPU, 12 GB | 300 at 6 Mbps, cached | 3 | 1200 | 280.4 | 655.1 | 813.8 | 0 | 0 | 2454.4 | 0 | 10.8 | 2323 | 33.9 | 30 |
| 8 CPU, 12 GB | 400 at 6 Mbps, cached | 3 | 1602 | 605.9 | 1078.2 | 1310.6 | 31 | 0.5 | 3016.9 | 0 | 15.7 | 2396 | 37.6 | 35 |
| 8 CPU, 12 GB | 600 at 6 Mbps, cached | 3 | 1684 | 1003.1 | 4472.5 | 4758.8 | 1000 | 3234.8 | 2908.3 | 0 | 17.3 | 2467 | 16.7 | 35 |
| 12 CPU, 16 GB | 120 at 6 Mbps, cached | 3 | 480 | 6.4 | 19.1 | 26.5 | 0 | 0 | 1066.7 | 0 | 10.4 | 2523 | 3.7 | 15 |
| 12 CPU, 16 GB | 200 at 6 Mbps, cached | 3 | 800 | 99.5 | 242.4 | 272.8 | 0 | 0 | 1760.6 | 0 | 5.1 | 2274 | 30.5 | 24 |
| 12 CPU, 16 GB | 300 at 6 Mbps, cached | 3 | 1200 | 275.8 | 775.7 | 918.3 | 0 | 0 | 2473.4 | 0 | 7.1 | 2283 | 36.3 | 30 |
| 12 CPU, 16 GB | 400 at 6 Mbps, cached | 3 | 1601 | 644 | 1179 | 1415 | 1 | 0 | 3030.5 | 0 | 8.8 | 2343 | 48.5 | 35 |
| 12 CPU, 16 GB | 600 at 6 Mbps, cached | 3 | 1841 | 1060.1 | 4403.8 | 4618.8 | 1078 | 2796.4 | 3153.7 | 0 | 12.4 | 2451 | 17 | 36 |

### Restart during uploads

| Run | Load | Runs | Ready again s | Lost | Twice | Wrong checksums | Broken | Errors |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 CPU, 512 MB, restart | 100 accepted files, 5 saved before | 1 | 6.1 | 0 | 0 | 0 | 0 | 0 |
| 4 CPU, 8 GB, restart | 100 accepted files, 7 saved before | 1 | 6.5 | 0 | 0 | 0 | 0 | 0 |

<!-- results:end -->

## How to read the results

- **Runs:** how often it was measured. With more than one run, each number is the median, but errors,
  lost files and waits of all runs are added up.
- **Lost, twice, wrong checksums** must always be 0. **Broken** counts downloads that TGDrive ended too
  early. The suite then asks for the rest, like a download manager.
- **Telegram waits:** how often Telegram asked a bot to pause.
- **p50, p95, p99:** half, 95 % or 99 % of the requests were at least this fast. p95 is what a person
  notices.
- **Ping** is a tiny request during the load. If it is slow, the whole server was late.
- **CPU % and memory** are the highest readings. 100 % means all cores that TGDrive may use.
  **Load CPU %** is the suite itself: near 100, the suite was the limit and not TGDrive.
- **Stalls:** how often a video ran out of data, with three seconds kept ready.
- **Cold** and **not cached:** from Telegram. **Warm** and **cached:** from the server's cache. Some of
  the 20 cold jumps land in a part that is loaded already, so look at p95 for a jump that waits for
  Telegram.
- **First time, opened before:** TGDrive remembers the pages of folders until something in the drive
  changes. Before each “first time”, the suite changes something.
- **Cores** and **Memory MiB** are what TGDrive may use. MongoDB runs beside it, outside of these
  limits.
- **8 Mbps** are about 1 MB each second.

Compare two runs only with the same hardware, number of accounts, place of MongoDB and options.
Repeat a run three times before you trust a difference below 20 %.

## What is measured

| Scenario | What happens |
| --- | --- |
| `people` | Groups of people open folders, search and look at their transfers, with a pause of up to a second between clicks |
| `catalog` | One request after the other: the largest folder (at least 100 items), a common and a rare search word, recent files, status |
| `changes` | One change after the other: create, rename, trash and restore a folder |
| `small` | 100 files of 100 KiB, eight at once, until each one is saved in Telegram |
| `large` | One file of 1 GiB up, then down with an empty and with a filled cache. The checksum is compared |
| `viewers` | Groups of people watch the large file at 6 Mbps, each from another place, while the cache holds all of it |
| `cold_viewers` | The same with an empty cache for each group |
| `seeks` | 20 jumps to random places of the large file, cold and warm |
| `several` | 8 files of 128 MiB up at once, then down at once with an empty cache |
| `busy` | 25 people browse while four others download without a pause. Not part of a normal run |
| `sustained` | Files go up for four minutes without a pause, then come down for four minutes. Sustained is the speed of the last third. Not part of a normal run |
| `restart` | Files are sent, then the app restarts. Each accepted file must be there exactly once |

## How the published runs were made

On 28 and 29 December 2026, with revision `7e88039b` of the `dev` branch, before v2.3 was released.

- **Server:** a rented cloud server with 12 virtual cores (AMD EPYC, two threads for each core), 24 GB of
  memory and a virtual disk of 500 GB. Telegram's data center (DC 5) answered a ping in 55 ms.
- **TGDrive** ran in Docker, limited to the size in the name of the run and to its own cores.
  MongoDB 8 had two other cores and 2 GB. The suite had two more cores and used `127.0.0.1`, so there
  is no internet between the people and the server. Only the size with 12 CPU shared its cores with both.
- **The drive** was empty at the start, with encryption on. It used 11 bots that also belong to a public
  demo on the same server. Nobody uploaded there at that time, as far as we know. Backups and the Main
  Bot were off.
- **Order:** the groups (sizes, browsing, bots, Concurrent transfers) took turns, three times during
  four hours. The database runs and the large drives were each repeated three times in a row.
- **Measured once:** the slow lines, the restarts, the four minutes without a pause, and 100 small files
  for most sizes and numbers of bots. Look at the column **Runs**.
- **A distant database** and **a slow line** were made with Linux traffic control (`tc`) on the network of
  the containers.
- **The large drives** held only names and sizes, and ran without a connection to Telegram.
- **How far the runs differ:** uploads of one large file by up to 15 %, downloads by up to 27 %. With
  2 CPU, one download was half as fast as the other two. Eight files at once differ by up to 46 %, and
  their downloads with 8 concurrent transfers by 83 %. Groups of 300 people waited up to eight times
  longer in the first round than in the third. We do not know why. In the drive with 1,000,000 items, the
  slowest 5 % of 100 people waited 0.6 to 1.5 seconds.

## Repeat the measurement

> [!WARNING]
> Use a separate test drive with its own bots, channel and database. The suite makes heavy load and
> uploads several gigabytes to Telegram. Never run it on a server that belongs to somebody else.

1. Install a [test drive with MongoDB on the same server](../setup.md#mongodb-on-the-same-server)
   from the source code of the version that you measure.
2. Run the suite from the source directory, on the server or on a second machine near it. It needs
   Python 3.12 or newer and no other packages:

   ~~~bash
   export TGDRIVE_BENCHMARK_PASSWORD='the password of the test drive'
   python3 -m scripts.benchmark run --private-instance \
     --url http://127.0.0.1:8000 \
     --label "2 vCPU, 4 GB" --revision v2.3.0 \
     --hardware "2 vCPU, 4 GB, NVMe, MongoDB on the same server" \
     --output docs/benchmarks/results/2cpu-4gb.json
   ~~~

3. Measure a restart separately, because it stops the app:

   ~~~bash
   python3 -m scripts.benchmark run --private-instance --scenarios restart \
     --restart-command "docker compose restart app" \
     --label "2 vCPU, 4 GB, restart" --revision v2.3.0 \
     --hardware "2 vCPU, 4 GB, NVMe, MongoDB on the same server" \
     --output docs/benchmarks/results/2cpu-4gb-restart.json
   ~~~

4. Repeat steps 2 and 3 with the same `--label` and another file name. Runs with one label become one
   row with their median.
5. Write the tables of this page, and the charts and tables of [the speed page](../speed.md):

   ~~~bash
   python3 -m scripts.benchmark report
   python3 -m scripts.benchmark charts
   ~~~

   The second command needs every run that the page compares. It stops and names a missing one.

- **Clean up:** the suite removes its folder `benchmark-…` at the end. If it was killed, delete that
  folder yourself.
- **Before you publish a result file,** read what you typed as `--label` and `--hardware`. The file
  holds no addresses, account names, passwords or file names.
- **Smaller runs:** `--scenarios people,catalog`, `--people`, `--viewers`,
  `--cold-viewers`, `--small-files`, `--large-mib`, `--several-files`, `--several-mib`, `--seconds`.
- **A smaller server:** set `TGDRIVE_MEMORY_LIMIT=512m` in `.env`, and limit the CPU in a file
  `compose.benchmark.yaml`:

  ~~~yaml
  services:
      app:
          cpus: 1
  ~~~

## Very large drives

This measures listings and searches with 10,000, 100,000 or 1,000,000 items that have names and
sizes, but no bytes in Telegram. **Never restore a backup of such a drive into a real one.** The
command works only in a database whose name starts with `tgdrive_benchmark`, and refuses one with
real files or one that a running app uses.

1. Give the test drive such a database in `compose.benchmark.yaml`:

   ~~~yaml
   services:
       app:
           environment:
               MONGODB_DATABASE: tgdrive_benchmark
   ~~~

2. Tell Docker Compose about all files, and allow the app to use the new database:

   ~~~bash
   export COMPOSE_FILE=compose.yaml:compose.server.yaml:compose.mongodb.yaml:compose.benchmark.yaml
   docker compose exec mongodb sh -c 'mongosh --quiet -u root -p "$MONGO_INITDB_ROOT_PASSWORD" --eval "
     db.getSiblingDB(\"tgdrive\").grantRolesToUser(\"tgdrive\",
       [{ role: \"readWrite\", db: \"tgdrive_benchmark\" }])"'
   ~~~

3. Start the drive once with the empty database, then stop it and add the rows:

   ~~~bash
   docker compose up -d --wait app
   docker compose stop app
   docker compose run --rm -v "$PWD/scripts:/app/scripts:ro" app \
     python -m scripts.benchmark grow 100000
   docker compose up -d --wait app
   ~~~

4. Measure it:

   ~~~bash
   python3 -m scripts.benchmark run --private-instance \
     --scenarios catalog,changes,people \
     --label "2 vCPU, 4 GB, 100,000 items" --revision v2.3.0 \
     --hardware "2 vCPU, 4 GB, NVMe, MongoDB on the same server" \
     --output docs/benchmarks/results/2cpu-4gb-100k.json
   ~~~

Stop the app before the next `grow`, which replaces the earlier rows. `shrink` in place of
`grow 100000` removes them.

## Comparisons by hand

**Import through the bot, with and without temporary copies.** Not measured yet. If the copies do not
make the whole import at least 25 % faster, the setting that keeps them out becomes the default.

1. With encryption on and two or more healthy storage accounts, send a file of 1 GiB or more to the
   Main Bot. Take the times from [Transfers](../guides/transfers.md) and note every Telegram wait.
2. Turn on **Keep unencrypted copies out of the storage channel** and send it again.
3. Alternate until each setting has three runs, and use the median.

| Setting | Runs | Whole import s | Receiving s | Uploading s | Telegram waits |
| --- | --- | --- | --- | --- | --- |
| Temporary copies allowed | not measured | not measured | not measured | not measured | not measured |
| Kept out of the channel | not measured | not measured | not measured | not measured | not measured |
