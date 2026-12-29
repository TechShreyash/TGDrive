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
| 4 CPU, 8 GB, 2 bots | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 139 | 2 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, 4 bots | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 139 | 4 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, 8 bots | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 140 | 8 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, MongoDB on the same server | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 150 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, MongoDB 10 ms away | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, simulated distance to MongoDB | 4 | 8192 | 152 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, MongoDB 100 ms away | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, simulated distance to MongoDB | 4 | 8192 | 153 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, MongoDB 40 ms away | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, simulated distance to MongoDB | 4 | 8192 | 154 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, 1,000 items | 3 | 2026-12-29 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 114 | 0 | 4 | 960 | the same server, other cores |
| 4 CPU, 8 GB, 100,000 items | 3 | 2026-12-29 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 142 | 0 | 4 | 96000 | the same server, other cores |
| 4 CPU, 8 GB, 1,000,000 items | 3 | 2026-12-29 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 330 | 0 | 4 | 960000 | the same server, other cores |
| 4 CPU, 8 GB, line of 100 Mbps | 1 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server, line limited | 4 | 8192 | 144 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 1 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server, line limited | 4 | 8192 | 710 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, line of 500 Mbps | 1 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server, line limited | 4 | 8192 | 145 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 1 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server, line limited | 4 | 8192 | 694 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, long load | 1 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 121 | 11 | 4 | 24 | the same server, other cores |
| 1 CPU, 512 MB | 3 | 2026-12-28 | 7e88039b | App limited to 1 CPU, 512 MB, MongoDB on the same server | 1 | 512 | 138 | 11 | 2 | 24 | the same server, other cores |
| 1 CPU, 512 MB, restart | 1 | 2026-12-28 | 7e88039b | App limited to 1 CPU, 512 MB, MongoDB on the same server | 1 | 512 | 383 | 11 | 2 | 24 | the same server, other cores |
| 1 CPU, 1 GB | 3 | 2026-12-28 | 7e88039b | App limited to 1 CPU, 1 GB, MongoDB on the same server | 1 | 1024 | 140 | 11 | 2 | 24 | the same server, other cores |
| 2 CPU, 4 GB | 3 | 2026-12-28 | 7e88039b | App limited to 2 CPU, 4 GB, MongoDB on the same server | 2 | 4096 | 139 | 11 | 2 | 24 | the same server, other cores |
| 4 CPU, 8 GB | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 138 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, restart | 1 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 2696 | 11 | 4 | 24 | the same server, other cores |
| 8 CPU, 12 GB | 3 | 2026-12-28 | 7e88039b | App limited to 8 CPU, 12 GB, MongoDB on the same server | 8 | 12288 | 140 | 11 | 8 | 24 | the same server, other cores |
| 12 CPU, 16 GB | 3 | 2026-12-28 | 7e88039b | App limited to 12 CPU, 16 GB, MongoDB on the same server | 12 | 16384 | 141 | 11 | 12 | 24 | the same server, other cores |
| 4 CPU, 8 GB, Concurrent transfers 16 | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 143 | 11 | 16 | 24 | the same server, other cores |
| 4 CPU, 8 GB, Concurrent transfers 8 | 3 | 2026-12-28 | 7e88039b | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 142 | 11 | 8 | 24 | the same server, other cores |

### People browsing

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Requests/s | Downloads Mbps | Errors | CPU % | Memory MiB | Ping p95 ms | Load CPU % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, MongoDB on the same server | 100 people | 3 | 2441 | 3.2 | 26.8 | 46.4 | 153.3 | - | 0 | 12.3 | 154 | 16.4 | 7 |
| 4 CPU, 8 GB, MongoDB 10 ms away | 100 people | 3 | 2432 | 3.1 | 32.3 | 52.9 | 152.5 | - | 0 | 12.3 | 154 | 18.2 | 7 |
| 4 CPU, 8 GB, MongoDB 100 ms away | 100 people | 3 | 2359 | 3.4 | 124.5 | 159.5 | 148.9 | - | 0 | 12.8 | 156 | 22 | 7 |
| 4 CPU, 8 GB, MongoDB 40 ms away | 100 people | 3 | 2409 | 3 | 53.5 | 72.4 | 151.3 | - | 0 | 12.3 | 157 | 15.3 | 7 |
| 4 CPU, 8 GB, 1,000 items | 100 people | 3 | 2443 | 3.5 | 10.7 | 17.1 | 153.9 | - | 0 | 14.3 | 115 | 3.8 | 10 |
| 4 CPU, 8 GB, 100,000 items | 100 people | 3 | 2139 | 53.2 | 334.6 | 510.3 | 134.4 | - | 0 | 23.9 | 161 | 149 | 9 |
| 4 CPU, 8 GB, 1,000,000 items | 100 people | 3 | 1538 | 62.1 | 1045.8 | 10944.7 | 68.8 | - | 0 | 27 | 483 | 168 | 5 |
| 4 CPU, 8 GB, line of 100 Mbps | 25 people | 1 | 601 | 3.1 | 69.2 | 83.5 | 38.2 | - | 0 | 4.4 | 149 | 36.4 | 3 |
| 4 CPU, 8 GB, line of 100 Mbps | 25 people during 4 downloads | 1 | 510 | 44.6 | 905.8 | 2638.6 | 29 | 86.5 | 0 | 5 | 716 | 66.8 | 9 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 25 people during 4 downloads | 1 | 604 | 6.8 | 74.7 | 118.7 | 38.8 | 68.1 | 0 | 5.4 | 746 | 79.3 | 5 |
| 4 CPU, 8 GB, line of 500 Mbps | 25 people | 1 | 597 | 3 | 31.3 | 42.2 | 37.6 | - | 0 | 4.8 | 148 | 7 | 3 |
| 4 CPU, 8 GB, line of 500 Mbps | 25 people during 4 downloads | 1 | 567 | 20.3 | 42.6 | 984.5 | 35.5 | 468.9 | 0 | 7.2 | 702 | 21.1 | 14 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 25 people during 4 downloads | 1 | 614 | 3.6 | 30.2 | 44.7 | 38.5 | 311.8 | 0 | 12.7 | 791 | 15.2 | 14 |
| 1 CPU, 512 MB | 100 people | 3 | 2435 | 2.8 | 34 | 71.8 | 153 | - | 0 | 44.4 | 144 | 16.4 | 7 |
| 1 CPU, 512 MB | 300 people | 3 | 6441 | 67.7 | 313 | 529.4 | 404 | - | 0 | 91.8 | 149 | 91.3 | 13 |
| 1 CPU, 512 MB | 600 people | 3 | 7462 | 311.6 | 1013.9 | 11599.8 | 457.1 | - | 0 | 99.3 | 157 | 207 | 16 |
| 1 CPU, 512 MB | 1000 people | 3 | 8123 | 306.3 | 13326.6 | 15232.3 | 472.8 | - | 0 | 100 | 157 | 183.7 | 16 |
| 1 CPU, 1 GB | 100 people | 3 | 2439 | 2.8 | 27.3 | 74.4 | 153 | - | 0 | 46.4 | 144 | 12.4 | 7 |
| 1 CPU, 1 GB | 300 people | 3 | 6742 | 47.5 | 189.3 | 318.5 | 421.4 | - | 0 | 90.3 | 150 | 61 | 13 |
| 1 CPU, 1 GB | 600 people | 3 | 7792 | 350 | 962.5 | 10059.1 | 476 | - | 0 | 100 | 161 | 199.3 | 16 |
| 1 CPU, 1 GB | 1000 people | 3 | 8006 | 354.8 | 12995.2 | 15281.8 | 462.9 | - | 0 | 100 | 160 | 191 | 17 |
| 2 CPU, 4 GB | 100 people | 3 | 2435 | 3.1 | 27.2 | 48.2 | 152.8 | - | 0 | 25.5 | 143 | 15.7 | 6 |
| 2 CPU, 4 GB | 300 people | 3 | 6020 | 97.8 | 459.3 | 1460.4 | 373.1 | - | 0 | 49 | 150 | 124.7 | 13 |
| 2 CPU, 4 GB | 600 people | 3 | 7046 | 418.1 | 2878 | 10774.9 | 431.5 | - | 0 | 51.8 | 162 | 232.9 | 15 |
| 2 CPU, 4 GB | 1000 people | 3 | 7478 | 332 | 13127.5 | 15470.4 | 430.1 | - | 0 | 51.9 | 163 | 213.6 | 15 |
| 4 CPU, 8 GB | 100 people | 3 | 2439 | 3 | 27.7 | 44.4 | 153.3 | - | 0 | 12.5 | 143 | 16.7 | 7 |
| 4 CPU, 8 GB | 300 people | 3 | 6382 | 69.9 | 328.9 | 477.1 | 398.4 | - | 0 | 25 | 151 | 103.8 | 14 |
| 4 CPU, 8 GB | 600 people | 3 | 6875 | 388.2 | 1021.8 | 13491.9 | 419.5 | - | 0 | 25.9 | 157 | 205.7 | 15 |
| 4 CPU, 8 GB | 1000 people | 3 | 7368 | 329.1 | 15040.9 | 15319.2 | 424.3 | - | 0 | 25.9 | 159 | 208.6 | 15 |
| 8 CPU, 12 GB | 100 people | 3 | 2428 | 3.1 | 22.6 | 36.2 | 152.8 | - | 0 | 6 | 143 | 13.4 | 7 |
| 8 CPU, 12 GB | 300 people | 3 | 6340 | 99.9 | 319.4 | 443.7 | 394.9 | - | 0 | 12.2 | 149 | 95.7 | 14 |
| 8 CPU, 12 GB | 600 people | 3 | 6981 | 326.4 | 1626.3 | 14178.1 | 421.2 | - | 0 | 13 | 157 | 214.9 | 14 |
| 8 CPU, 12 GB | 1000 people | 3 | 7416 | 373 | 15070 | 15464.1 | 425.3 | - | 0 | 13.1 | 158 | 189 | 16 |
| 12 CPU, 16 GB | 100 people | 3 | 2439 | 3.1 | 23.9 | 43.2 | 153.5 | - | 0 | 4.2 | 144 | 10.4 | 7 |
| 12 CPU, 16 GB | 300 people | 3 | 6250 | 97.3 | 319.8 | 502.1 | 391.3 | - | 0 | 8.4 | 149 | 108.8 | 13 |
| 12 CPU, 16 GB | 600 people | 3 | 7016 | 311.7 | 1359.9 | 13150 | 424.6 | - | 0 | 8.7 | 156 | 192.2 | 15 |
| 12 CPU, 16 GB | 1000 people | 3 | 7313 | 351.3 | 15026.7 | 15397.5 | 421.6 | - | 0 | 8.7 | 158 | 192.5 | 15 |

### Drive pages

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, MongoDB on the same server | a folder with 100 items, first time | 3 | 20 | 8.4 | 10.7 | 11.2 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | a folder with 100 items, by size | 3 | 20 | 9.2 | 10.6 | 11.4 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | a folder with 100 items, opened before | 3 | 20 | 1.8 | 2 | 2.3 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | search for a common word | 3 | 20 | 4.8 | 5.8 | 6.1 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | search for a rare word | 3 | 20 | 2.2 | 2.7 | 3 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | recent files | 3 | 20 | 3.1 | 4 | 4.5 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | status | 3 | 20 | 1.5 | 2.1 | 2.2 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | a folder with 100 items, first time | 3 | 20 | 35 | 37 | 37.3 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | a folder with 100 items, by size | 3 | 20 | 35 | 36.7 | 37.1 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | a folder with 100 items, opened before | 3 | 20 | 2 | 2.4 | 2.6 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | search for a common word | 3 | 20 | 19.7 | 20.9 | 21.3 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | search for a rare word | 3 | 20 | 14.4 | 15.8 | 17.4 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | recent files | 3 | 20 | 15.3 | 16.3 | 16.7 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | status | 3 | 20 | 1.5 | 1.8 | 2.1 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | a folder with 100 items, first time | 3 | 20 | 255.5 | 259.8 | 266.8 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | a folder with 100 items, by size | 3 | 20 | 256.2 | 257.7 | 283.4 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | a folder with 100 items, opened before | 3 | 20 | 1.8 | 2.5 | 3 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | search for a common word | 3 | 20 | 142.6 | 143.5 | 144.1 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | search for a rare word | 3 | 20 | 104.8 | 105.8 | 106.3 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | recent files | 3 | 20 | 115.8 | 116.7 | 117.5 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | status | 3 | 20 | 1.4 | 1.7 | 2.2 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | a folder with 100 items, first time | 3 | 20 | 103.6 | 105 | 107.3 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | a folder with 100 items, by size | 3 | 20 | 103.7 | 105.2 | 105.5 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | a folder with 100 items, opened before | 3 | 20 | 1.6 | 2 | 2.5 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | search for a common word | 3 | 20 | 56.5 | 57.2 | 57.9 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | search for a rare word | 3 | 20 | 44.3 | 44.9 | 44.9 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | recent files | 3 | 20 | 47.8 | 48.3 | 48.9 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | status | 3 | 20 | 1.2 | 1.6 | 2.2 | 0 |
| 4 CPU, 8 GB, 1,000 items | a folder with 271 items, first time | 3 | 20 | 12.1 | 15.1 | 15.5 | 0 |
| 4 CPU, 8 GB, 1,000 items | a folder with 271 items, by size | 3 | 20 | 11.2 | 13.6 | 15.8 | 0 |
| 4 CPU, 8 GB, 1,000 items | a folder with 271 items, opened before | 3 | 20 | 1.8 | 2.6 | 3 | 0 |
| 4 CPU, 8 GB, 1,000 items | search for a common word | 3 | 20 | 9.6 | 11 | 14 | 0 |
| 4 CPU, 8 GB, 1,000 items | search for a rare word | 3 | 20 | 2.7 | 3.6 | 4 | 0 |
| 4 CPU, 8 GB, 1,000 items | recent files | 3 | 20 | 2.6 | 3.9 | 4.5 | 0 |
| 4 CPU, 8 GB, 1,000 items | status | 3 | 20 | 1 | 1.4 | 2.2 | 0 |
| 4 CPU, 8 GB, 100,000 items | a folder with 20153 items, first time | 3 | 20 | 28.4 | 35.6 | 36.6 | 0 |
| 4 CPU, 8 GB, 100,000 items | a folder with 20153 items, by size | 3 | 20 | 27.6 | 34.8 | 36.6 | 0 |
| 4 CPU, 8 GB, 100,000 items | a folder with 20153 items, opened before | 3 | 20 | 2.2 | 2.9 | 3.3 | 0 |
| 4 CPU, 8 GB, 100,000 items | search for a common word | 3 | 20 | 82.3 | 103.1 | 204.3 | 0 |
| 4 CPU, 8 GB, 100,000 items | search for a rare word | 3 | 20 | 3.6 | 4.7 | 5.3 | 0 |
| 4 CPU, 8 GB, 100,000 items | recent files | 3 | 20 | 2.6 | 3.7 | 4.3 | 0 |
| 4 CPU, 8 GB, 100,000 items | status | 3 | 20 | 1.1 | 1.4 | 2.4 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | a folder with 200200 items, first time | 3 | 20 | 130.3 | 159.9 | 172 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | a folder with 200200 items, by size | 3 | 20 | 130.1 | 171.3 | 183.7 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | a folder with 200200 items, opened before | 3 | 20 | 1.9 | 2.5 | 3 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | search for a common word | 3 | 20 | 120.7 | 165.9 | 495.4 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | search for a rare word | 3 | 20 | 3 | 4.7 | 4.9 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | recent files | 3 | 20 | 2.3 | 2.8 | 3.7 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | status | 3 | 20 | 1.1 | 1.8 | 2.3 | 0 |
| 1 CPU, 512 MB | a folder with 100 items, first time | 3 | 20 | 9.1 | 10.9 | 12.6 | 0 |
| 1 CPU, 512 MB | a folder with 100 items, by size | 3 | 20 | 7.8 | 9.1 | 11.5 | 0 |
| 1 CPU, 512 MB | a folder with 100 items, opened before | 3 | 20 | 1.4 | 1.7 | 1.8 | 0 |
| 1 CPU, 512 MB | search for a common word | 3 | 20 | 3.7 | 6.3 | 11.3 | 0 |
| 1 CPU, 512 MB | search for a rare word | 3 | 20 | 1.8 | 2 | 2.1 | 0 |
| 1 CPU, 512 MB | recent files | 3 | 20 | 2.4 | 2.9 | 4.5 | 0 |
| 1 CPU, 512 MB | status | 3 | 20 | 1.2 | 1.3 | 1.5 | 0 |
| 1 CPU, 1 GB | a folder with 100 items, first time | 3 | 20 | 8.1 | 9.8 | 11 | 0 |
| 1 CPU, 1 GB | a folder with 100 items, by size | 3 | 20 | 8 | 10.2 | 10.8 | 0 |
| 1 CPU, 1 GB | a folder with 100 items, opened before | 3 | 20 | 1.5 | 1.8 | 2.2 | 0 |
| 1 CPU, 1 GB | search for a common word | 3 | 20 | 3.4 | 4.7 | 5.4 | 0 |
| 1 CPU, 1 GB | search for a rare word | 3 | 20 | 1.9 | 2.2 | 2.8 | 0 |
| 1 CPU, 1 GB | recent files | 3 | 20 | 2.2 | 2.6 | 2.8 | 0 |
| 1 CPU, 1 GB | status | 3 | 20 | 1.1 | 1.2 | 1.3 | 0 |
| 2 CPU, 4 GB | a folder with 100 items, first time | 3 | 20 | 9.2 | 10.7 | 11.4 | 0 |
| 2 CPU, 4 GB | a folder with 100 items, by size | 3 | 20 | 9.1 | 11.6 | 12.4 | 0 |
| 2 CPU, 4 GB | a folder with 100 items, opened before | 3 | 20 | 2 | 2.5 | 3.2 | 0 |
| 2 CPU, 4 GB | search for a common word | 3 | 20 | 4.8 | 6.6 | 7.2 | 0 |
| 2 CPU, 4 GB | search for a rare word | 3 | 20 | 2.2 | 2.7 | 2.9 | 0 |
| 2 CPU, 4 GB | recent files | 3 | 20 | 2.8 | 3.5 | 3.6 | 0 |
| 2 CPU, 4 GB | status | 3 | 20 | 1.4 | 1.6 | 1.7 | 0 |
| 4 CPU, 8 GB | a folder with 100 items, first time | 3 | 20 | 9 | 11 | 12.9 | 0 |
| 4 CPU, 8 GB | a folder with 100 items, by size | 3 | 20 | 9.6 | 12 | 13.3 | 0 |
| 4 CPU, 8 GB | a folder with 100 items, opened before | 3 | 20 | 1.9 | 2.4 | 2.5 | 0 |
| 4 CPU, 8 GB | search for a common word | 3 | 20 | 5.3 | 6.6 | 6.8 | 0 |
| 4 CPU, 8 GB | search for a rare word | 3 | 20 | 2.1 | 2.8 | 3.3 | 0 |
| 4 CPU, 8 GB | recent files | 3 | 20 | 2.7 | 3.2 | 3.3 | 0 |
| 4 CPU, 8 GB | status | 3 | 20 | 1.2 | 1.5 | 1.7 | 0 |
| 8 CPU, 12 GB | a folder with 100 items, first time | 3 | 20 | 9.2 | 12.1 | 12.8 | 0 |
| 8 CPU, 12 GB | a folder with 100 items, by size | 3 | 20 | 8.6 | 10.2 | 11.3 | 0 |
| 8 CPU, 12 GB | a folder with 100 items, opened before | 3 | 20 | 1.9 | 2.5 | 2.7 | 0 |
| 8 CPU, 12 GB | search for a common word | 3 | 20 | 5 | 6.9 | 7.1 | 0 |
| 8 CPU, 12 GB | search for a rare word | 3 | 20 | 2.2 | 2.8 | 3 | 0 |
| 8 CPU, 12 GB | recent files | 3 | 20 | 2.8 | 3.7 | 4 | 0 |
| 8 CPU, 12 GB | status | 3 | 20 | 1.4 | 1.6 | 1.7 | 0 |
| 12 CPU, 16 GB | a folder with 100 items, first time | 3 | 20 | 9.6 | 11.8 | 15.6 | 0 |
| 12 CPU, 16 GB | a folder with 100 items, by size | 3 | 20 | 9.4 | 11.4 | 11.7 | 0 |
| 12 CPU, 16 GB | a folder with 100 items, opened before | 3 | 20 | 1.8 | 2.4 | 2.8 | 0 |
| 12 CPU, 16 GB | search for a common word | 3 | 20 | 5.1 | 6.6 | 7.1 | 0 |
| 12 CPU, 16 GB | search for a rare word | 3 | 20 | 2.1 | 2.8 | 3.2 | 0 |
| 12 CPU, 16 GB | recent files | 3 | 20 | 3.1 | 4.2 | 4.5 | 0 |
| 12 CPU, 16 GB | status | 3 | 20 | 1.4 | 1.8 | 2.1 | 0 |

### Changes

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, MongoDB on the same server | create a folder | 3 | 20 | 8.3 | 10.8 | 11.4 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | rename a folder | 3 | 20 | 9 | 11.3 | 12.4 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | trash a folder | 3 | 20 | 10.3 | 12.6 | 13.2 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | restore a folder | 3 | 20 | 11.7 | 14.1 | 15 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | create a folder | 3 | 20 | 52.5 | 54.9 | 55.4 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | rename a folder | 3 | 20 | 63.7 | 66.9 | 70.4 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | trash a folder | 3 | 20 | 75.8 | 78.7 | 79.2 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | restore a folder | 3 | 20 | 98.7 | 102.3 | 104.4 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | create a folder | 3 | 20 | 414.2 | 415.8 | 417.7 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | rename a folder | 3 | 20 | 516.3 | 518.3 | 521 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | trash a folder | 3 | 20 | 618.3 | 620.4 | 623.1 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | restore a folder | 3 | 20 | 823 | 825.4 | 827.5 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | create a folder | 3 | 20 | 174.1 | 176.5 | 192.1 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | rename a folder | 3 | 20 | 216 | 218 | 218.2 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | trash a folder | 3 | 20 | 258.4 | 260.5 | 261.6 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | restore a folder | 3 | 20 | 342.7 | 344.7 | 344.9 | 0 |
| 4 CPU, 8 GB, 1,000 items | create a folder | 3 | 20 | 10.6 | 13.3 | 14.2 | 0 |
| 4 CPU, 8 GB, 1,000 items | rename a folder | 3 | 20 | 11.5 | 15.3 | 15.7 | 0 |
| 4 CPU, 8 GB, 1,000 items | trash a folder | 3 | 20 | 12.4 | 16.7 | 17.5 | 0 |
| 4 CPU, 8 GB, 1,000 items | restore a folder | 3 | 20 | 14.2 | 19.1 | 20 | 0 |
| 4 CPU, 8 GB, 100,000 items | create a folder | 3 | 20 | 10.6 | 13.1 | 15.2 | 0 |
| 4 CPU, 8 GB, 100,000 items | rename a folder | 3 | 20 | 11.6 | 13.8 | 17.4 | 0 |
| 4 CPU, 8 GB, 100,000 items | trash a folder | 3 | 20 | 12.6 | 15.2 | 17.2 | 0 |
| 4 CPU, 8 GB, 100,000 items | restore a folder | 3 | 20 | 14.4 | 18.5 | 19.8 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | create a folder | 3 | 20 | 10.9 | 13.4 | 15 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | rename a folder | 3 | 20 | 11.9 | 15.7 | 17.3 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | trash a folder | 3 | 20 | 12.4 | 17.1 | 21.3 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | restore a folder | 3 | 20 | 14.7 | 21.2 | 22.7 | 0 |
| 1 CPU, 512 MB | create a folder | 3 | 20 | 7.7 | 10.5 | 11.4 | 0 |
| 1 CPU, 512 MB | rename a folder | 3 | 20 | 8.1 | 10 | 11.4 | 0 |
| 1 CPU, 512 MB | trash a folder | 3 | 20 | 8.9 | 10.7 | 11.4 | 0 |
| 1 CPU, 512 MB | restore a folder | 3 | 20 | 10.7 | 12.6 | 13.3 | 0 |
| 1 CPU, 1 GB | create a folder | 3 | 20 | 7.2 | 9.2 | 9.9 | 0 |
| 1 CPU, 1 GB | rename a folder | 3 | 20 | 7.6 | 9.4 | 10.5 | 0 |
| 1 CPU, 1 GB | trash a folder | 3 | 20 | 8.7 | 10.5 | 12.6 | 0 |
| 1 CPU, 1 GB | restore a folder | 3 | 20 | 9.8 | 13.4 | 14.4 | 0 |
| 2 CPU, 4 GB | create a folder | 3 | 20 | 8.7 | 10.8 | 11.9 | 0 |
| 2 CPU, 4 GB | rename a folder | 3 | 20 | 8.9 | 11.7 | 12.1 | 0 |
| 2 CPU, 4 GB | trash a folder | 3 | 20 | 9.8 | 12.8 | 21.1 | 0 |
| 2 CPU, 4 GB | restore a folder | 3 | 20 | 11.3 | 14.5 | 15.4 | 0 |
| 4 CPU, 8 GB | create a folder | 3 | 20 | 8.7 | 12 | 12.5 | 0 |
| 4 CPU, 8 GB | rename a folder | 3 | 20 | 9.5 | 12.3 | 13.9 | 0 |
| 4 CPU, 8 GB | trash a folder | 3 | 20 | 10.1 | 12.9 | 15 | 0 |
| 4 CPU, 8 GB | restore a folder | 3 | 20 | 11.7 | 15.6 | 16.2 | 0 |
| 8 CPU, 12 GB | create a folder | 3 | 20 | 8.1 | 10.5 | 11.1 | 0 |
| 8 CPU, 12 GB | rename a folder | 3 | 20 | 8.3 | 10.7 | 12.2 | 0 |
| 8 CPU, 12 GB | trash a folder | 3 | 20 | 9.6 | 12.7 | 18.8 | 0 |
| 8 CPU, 12 GB | restore a folder | 3 | 20 | 10.9 | 13.2 | 14.3 | 0 |
| 12 CPU, 16 GB | create a folder | 3 | 20 | 9.5 | 12 | 13.7 | 0 |
| 12 CPU, 16 GB | rename a folder | 3 | 20 | 10.1 | 13.2 | 17.8 | 0 |
| 12 CPU, 16 GB | trash a folder | 3 | 20 | 10.7 | 13.1 | 14.1 | 0 |
| 12 CPU, 16 GB | restore a folder | 3 | 20 | 13 | 15.7 | 17 | 0 |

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
| 4 CPU, 8 GB | 100 files of 100 KiB | 3 | 4.1 | 48.2 | 124 | 0 | 0 | 0 | 0 | 25.2 | 151 | 7 | 1 |
| 8 CPU, 12 GB | 100 files of 100 KiB | 1 | 5.4 | 47.9 | 125 | 0 | 0 | 0 | 0 | 15.2 | 152 | 11.6 | 1 |
| 12 CPU, 16 GB | 100 files of 100 KiB | 1 | 5.8 | 48 | 125 | 0 | 0 | 0 | 0 | 10.2 | 155 | 12.6 | 1 |
| 4 CPU, 8 GB, Concurrent transfers 16 | 100 files of 100 KiB | 3 | 5.3 | 42.3 | 142 | 0 | 0 | 0 | 0 | 30.5 | 2164 | 12.3 | 1 |
| 4 CPU, 8 GB, Concurrent transfers 8 | 100 files of 100 KiB | 3 | 4.8 | 42.2 | 142 | 0 | 0 | 0 | 0 | 26.7 | 2168 | 12.1 | 1 |

### Large upload

| Run | Load | Runs | To the server Mbps | Then to Telegram s | Whole way Mbps | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 1024 MiB | 3 | 977.2 | 63.8 | 118.3 | 22.6 | 1229 | 3.9 | 6 | 66 |
| 4 CPU, 8 GB, 2 bots | 1024 MiB | 3 | 1001.8 | 34.7 | 198.4 | 22.3 | 1235 | 4.4 | 9 | 85 |
| 4 CPU, 8 GB, 4 bots | 1024 MiB | 3 | 975.9 | 20.2 | 296.6 | 24.1 | 1253 | 4.7 | 13 | 60 |
| 4 CPU, 8 GB, 8 bots | 1024 MiB | 3 | 988.4 | 19.5 | 304.8 | 23 | 1248 | 4.7 | 13 | 58 |
| 4 CPU, 8 GB, line of 100 Mbps | 256 MiB | 1 | 834 | 25.3 | 77 | 17.2 | 443 | 7.9 | 5 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 256 MiB | 1 | 869.6 | 33.7 | 59.4 | 14.2 | 996 | 11.9 | 4 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps | 256 MiB | 1 | 860.2 | 10.7 | 162.8 | 17.4 | 441 | 6.7 | 9 | 6 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 256 MiB | 1 | 855.5 | 9.7 | 176.1 | 18.3 | 1021 | 8.7 | 8 | 0 |
| 1 CPU, 512 MB | 1024 MiB | 3 | 922.6 | 19.6 | 297.2 | 89.7 | 512 | 5.5 | 13 | 50 |
| 1 CPU, 1 GB | 1024 MiB | 3 | 875 | 19.8 | 289.7 | 91 | 1024 | 5.2 | 13 | 47 |
| 2 CPU, 4 GB | 1024 MiB | 3 | 945.4 | 19.2 | 303.3 | 49 | 1241 | 5.6 | 13 | 54 |
| 4 CPU, 8 GB | 1024 MiB | 3 | 940.2 | 18.2 | 314.6 | 22.8 | 1245 | 5 | 16 | 55 |
| 8 CPU, 12 GB | 1024 MiB | 3 | 935.7 | 19.6 | 298.3 | 11.7 | 1258 | 5.2 | 13 | 49 |
| 12 CPU, 16 GB | 1024 MiB | 3 | 939.7 | 19.7 | 296.4 | 7.7 | 1253 | 5.2 | 13 | 54 |

### Large download

| Run | Load | Runs | First byte ms | Mbps | Checksum | Broken | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 1024 MiB, cold | 3 | 557.5 | 143.6 | equal | 0 | 14.4 | 2300 | 3.5 | 3 | 35 |
| 4 CPU, 8 GB, 1 bot | 1024 MiB, warm | 3 | 9.5 | 5293.6 | equal | 0 | 15.4 | 2300 | 2.7 | 73 | 0 |
| 4 CPU, 8 GB, 2 bots | 1024 MiB, cold | 3 | 466.7 | 268 | equal | 0 | 24.3 | 2316 | 5.3 | 5 | 34 |
| 4 CPU, 8 GB, 2 bots | 1024 MiB, warm | 3 | 10.8 | 5319.1 | equal | 0 | 19.2 | 2317 | 3.1 | 73 | 0 |
| 4 CPU, 8 GB, 4 bots | 1024 MiB, cold | 3 | 447.5 | 460.8 | equal | 0 | 30.7 | 2397 | 18.6 | 8 | 0 |
| 4 CPU, 8 GB, 4 bots | 1024 MiB, warm | 3 | 10.4 | 5210.3 | equal | 0 | 30.2 | 2420 | 3.1 | 71 | 0 |
| 4 CPU, 8 GB, 8 bots | 1024 MiB, cold | 3 | 2065.8 | 479.6 | equal | 0 | 30.8 | 2371 | 31.1 | 8 | 0 |
| 4 CPU, 8 GB, 8 bots | 1024 MiB, warm | 3 | 10.5 | 5098.2 | equal | 0 | 29 | 2391 | 3 | 70 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps | 256 MiB, cold | 1 | 533.9 | 84.9 | equal | 0 | 8.1 | 746 | 26.3 | 5 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps | 256 MiB, warm | 1 | 11.7 | 95.4 | equal | 0 | 6.6 | 758 | 23.9 | 5 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 256 MiB, cold | 1 | 607.6 | 57.8 | equal | 0 | 7.3 | 745 | 6.5 | 4 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 256 MiB, warm | 1 | 18.8 | 69.6 | equal | 0 | 6 | 746 | 6 | 5 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps | 256 MiB, cold | 1 | 811.6 | 145.2 | equal | 0 | 17.6 | 802 | 32.1 | 5 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps | 256 MiB, warm | 1 | 11.5 | 477.4 | equal | 0 | 17.6 | 802 | 7.7 | 13 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 256 MiB, cold | 1 | 454.8 | 193.1 | equal | 0 | 18.6 | 790 | 9.5 | 9 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 256 MiB, warm | 1 | 40.1 | 340.9 | equal | 0 | 18.6 | 791 | 2 | 14 | 0 |
| 1 CPU, 512 MB | 1024 MiB, cold | 3 | 2051.4 | 367.5 | equal | 0 | 84.4 | 512 | 26.8 | 6 | 0 |
| 1 CPU, 512 MB | 1024 MiB, warm | 3 | 19.4 | 584.7 | equal | 0 | 83.6 | 512 | 19.1 | 10 | 0 |
| 1 CPU, 1 GB | 1024 MiB, cold | 3 | 2667.9 | 393.9 | equal | 0 | 97 | 1020 | 49.7 | 6 | 0 |
| 1 CPU, 1 GB | 1024 MiB, warm | 3 | 23.6 | 1006.2 | equal | 0 | 98 | 1024 | 67.1 | 16 | 0 |
| 2 CPU, 4 GB | 1024 MiB, cold | 3 | 2270.3 | 306 | equal | 0 | 54.6 | 1856 | 32.2 | 5 | 0 |
| 2 CPU, 4 GB | 1024 MiB, warm | 3 | 21.1 | 1536.6 | equal | 0 | 62.7 | 2104 | 26.9 | 24 | 0 |
| 4 CPU, 8 GB | 1024 MiB, cold | 3 | 592.1 | 494.9 | equal | 0 | 29.9 | 2300 | 40.1 | 8 | 0 |
| 4 CPU, 8 GB | 1024 MiB, warm | 3 | 10.2 | 5223.3 | equal | 0 | 29.7 | 2319 | 3 | 72 | 0 |
| 8 CPU, 12 GB | 1024 MiB, cold | 3 | 2244.8 | 427.3 | equal | 0 | 15 | 2455 | 38.6 | 7 | 0 |
| 8 CPU, 12 GB | 1024 MiB, warm | 3 | 12.1 | 5229.4 | equal | 0 | 14.7 | 2505 | 3.2 | 71 | 0 |
| 12 CPU, 16 GB | 1024 MiB, cold | 3 | 1341.4 | 476.9 | equal | 0 | 10.1 | 2423 | 43.8 | 8 | 0 |
| 12 CPU, 16 GB | 1024 MiB, warm | 3 | 13 | 5109.2 | equal | 0 | 10.1 | 2518 | 3.6 | 71 | 0 |

### Several files, upload

| Run | Load | Runs | On the server s | In Telegram s | Whole way Mbps | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 8 files of 128 MiB | 3 | 4.8 | 65.6 | 130.9 | 52.4 | 2252 | 6.1 | 7 | 49 |
| 4 CPU, 8 GB, 2 bots | 8 files of 128 MiB | 3 | 4.5 | 39.9 | 216.3 | 45.5 | 2442 | 10.1 | 10 | 53 |
| 4 CPU, 8 GB, 4 bots | 8 files of 128 MiB | 3 | 4.4 | 28.7 | 299.7 | 54.5 | 2755 | 24.8 | 13 | 86 |
| 4 CPU, 8 GB, 8 bots | 8 files of 128 MiB | 3 | 4.5 | 35.2 | 245.1 | 50.6 | 2685 | 12.6 | 11 | 60 |
| 4 CPU, 8 GB | 8 files of 128 MiB | 3 | 5.1 | 27.5 | 321.3 | 48.8 | 2811 | 24.1 | 15 | 0 |
| 4 CPU, 8 GB, Concurrent transfers 16 | 8 files of 128 MiB | 3 | 5.1 | 39.4 | 218.3 | 46.9 | 1272 | 9.1 | 10 | 67 |
| 4 CPU, 8 GB, Concurrent transfers 8 | 8 files of 128 MiB | 3 | 5.1 | 40.5 | 211.9 | 50.2 | 1280 | 6.9 | 10 | 69 |

### Several files, download

| Run | Load | Runs | Seconds | Total Mbps | Checksum | Broken | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 8 files of 128 MiB, cold | 3 | 61.7 | 139.3 | equal | 0 | 18.7 | 3020 | 6.7 | 3 | 45 |
| 4 CPU, 8 GB, 2 bots | 8 files of 128 MiB, cold | 3 | 30.4 | 283.1 | equal | 0 | 28.9 | 3338 | 19 | 6 | 0 |
| 4 CPU, 8 GB, 4 bots | 8 files of 128 MiB, cold | 3 | 23.1 | 371.7 | equal | 0 | 29.6 | 3214 | 33.5 | 7 | 0 |
| 4 CPU, 8 GB, 8 bots | 8 files of 128 MiB, cold | 3 | 26.5 | 327.5 | equal | 0 | 29.6 | 2847 | 49.7 | 6 | 0 |
| 4 CPU, 8 GB | 8 files of 128 MiB, cold | 3 | 24.9 | 345.7 | equal | 0 | 29 | 2844 | 62.3 | 7 | 0 |
| 4 CPU, 8 GB, Concurrent transfers 16 | 8 files of 128 MiB, cold | 3 | 27.2 | 318.6 | equal | 0 | 29.4 | 2152 | 51.4 | 6 | 0 |
| 4 CPU, 8 GB, Concurrent transfers 8 | 8 files of 128 MiB, cold | 3 | 29.3 | 312.5 | equal | 0 | 29 | 2156 | 52.6 | 6 | 0 |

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
| 4 CPU, 8 GB, 1 bot | cold cache | 3 | 20 | 127 | 164.4 | 317.7 | 0 |
| 4 CPU, 8 GB, 1 bot | warm cache | 3 | 20 | 2.3 | 6.1 | 6.9 | 0 |
| 4 CPU, 8 GB, 2 bots | cold cache | 3 | 20 | 117.9 | 206.2 | 238.1 | 0 |
| 4 CPU, 8 GB, 2 bots | warm cache | 3 | 20 | 2.3 | 6.8 | 10.5 | 0 |
| 4 CPU, 8 GB, 4 bots | cold cache | 3 | 20 | 111.8 | 126.8 | 226.8 | 0 |
| 4 CPU, 8 GB, 4 bots | warm cache | 3 | 20 | 2.1 | 6.3 | 9.2 | 0 |
| 4 CPU, 8 GB, 8 bots | cold cache | 3 | 20 | 114.8 | 190.1 | 232.3 | 0 |
| 4 CPU, 8 GB, 8 bots | warm cache | 3 | 20 | 2.2 | 5.8 | 7.9 | 0 |
| 1 CPU, 512 MB | cold cache | 3 | 20 | 122.4 | 315.6 | 553.5 | 0 |
| 1 CPU, 512 MB | warm cache | 3 | 20 | 6.2 | 14.4 | 20.2 | 0 |
| 1 CPU, 1 GB | cold cache | 3 | 20 | 123.8 | 480.8 | 626.7 | 0 |
| 1 CPU, 1 GB | warm cache | 3 | 20 | 1.9 | 10.6 | 12 | 0 |
| 2 CPU, 4 GB | cold cache | 3 | 20 | 116.9 | 335.2 | 453.2 | 0 |
| 2 CPU, 4 GB | warm cache | 3 | 20 | 2.5 | 7.5 | 9.4 | 0 |
| 4 CPU, 8 GB | cold cache | 3 | 20 | 119.1 | 350.1 | 460.8 | 0 |
| 4 CPU, 8 GB | warm cache | 3 | 20 | 2.4 | 6 | 11.6 | 0 |
| 8 CPU, 12 GB | cold cache | 3 | 20 | 114.3 | 392 | 588.8 | 0 |
| 8 CPU, 12 GB | warm cache | 3 | 20 | 2.6 | 6.6 | 8.6 | 0 |
| 12 CPU, 16 GB | cold cache | 3 | 20 | 114.9 | 193.6 | 294 | 0 |
| 12 CPU, 16 GB | warm cache | 3 | 20 | 2.4 | 5.5 | 8.4 | 0 |

### Viewers

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Stalls | Stalled s | Total Mbps | Errors | CPU % | Memory MiB | Ping p95 ms | Load CPU % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 10 at 6 Mbps, not cached | 3 | 40 | 5.2 | 310 | 400.8 | 0 | 0 | 83.3 | 0 | 15.5 | 723 | 3 | 2 |
| 4 CPU, 8 GB, 1 bot | 20 at 6 Mbps, not cached | 3 | 70 | 5.9 | 682.9 | 842.9 | 17 | 24.3 | 146.7 | 0 | 15.2 | 753 | 3.8 | 4 |
| 4 CPU, 8 GB, 1 bot | 40 at 6 Mbps, not cached | 3 | 86 | 8.7 | 1670.7 | 1852.5 | 43 | 372.4 | 144.3 | 0 | 16.3 | 944 | 4.6 | 4 |
| 4 CPU, 8 GB, 1 bot | 80 at 6 Mbps, not cached | 3 | 102 | 1235.4 | 3117.4 | 3289.4 | 22 | 292.7 | 138.1 | 0 | 18.4 | 1150 | 5.4 | 4 |
| 4 CPU, 8 GB, 2 bots | 10 at 6 Mbps, not cached | 3 | 40 | 7.1 | 181.7 | 284.9 | 0 | 0 | 86 | 0 | 16.6 | 1084 | 3.7 | 3 |
| 4 CPU, 8 GB, 2 bots | 20 at 6 Mbps, not cached | 3 | 80 | 9 | 375 | 444.8 | 0 | 0 | 166.4 | 0 | 20.8 | 1209 | 5.3 | 4 |
| 4 CPU, 8 GB, 2 bots | 40 at 6 Mbps, not cached | 3 | 137 | 9.8 | 762.5 | 873.5 | 33 | 33.4 | 288.8 | 0 | 24.9 | 1157 | 7.4 | 5 |
| 4 CPU, 8 GB, 2 bots | 80 at 6 Mbps, not cached | 3 | 201 | 31.4 | 1600 | 1756.3 | 82 | 462.1 | 384.2 | 0 | 26.5 | 1403 | 9.7 | 8 |
| 4 CPU, 8 GB, 4 bots | 10 at 6 Mbps, not cached | 3 | 40 | 6 | 189.4 | 367.6 | 0 | 0 | 86.6 | 0 | 17.9 | 1388 | 5.6 | 2 |
| 4 CPU, 8 GB, 4 bots | 20 at 6 Mbps, not cached | 3 | 80 | 20.5 | 310.5 | 352.4 | 0 | 0 | 172 | 0 | 17.6 | 1090 | 11.1 | 3 |
| 4 CPU, 8 GB, 4 bots | 40 at 6 Mbps, not cached | 3 | 160 | 49.9 | 565.9 | 741.6 | 0 | 0 | 333.3 | 0 | 27.6 | 1378 | 19.1 | 6 |
| 4 CPU, 8 GB, 4 bots | 80 at 6 Mbps, not cached | 3 | 262 | 71.1 | 1124.6 | 1249.9 | 65 | 155 | 534.8 | 0 | 28.5 | 1674 | 19.4 | 9 |
| 4 CPU, 8 GB, 8 bots | 10 at 6 Mbps, not cached | 3 | 40 | 7.8 | 183.5 | 263.5 | 0 | 0 | 87 | 0 | 19.1 | 1456 | 5.6 | 2 |
| 4 CPU, 8 GB, 8 bots | 20 at 6 Mbps, not cached | 3 | 80 | 24.6 | 422.6 | 585.1 | 0 | 0 | 170.3 | 0 | 17.5 | 1346 | 19.7 | 4 |
| 4 CPU, 8 GB, 8 bots | 40 at 6 Mbps, not cached | 3 | 160 | 81.2 | 740.3 | 814.8 | 0 | 0 | 336.2 | 0 | 26.4 | 1447 | 33.5 | 6 |
| 4 CPU, 8 GB, 8 bots | 80 at 6 Mbps, not cached | 3 | 264 | 223.8 | 1386.7 | 1567.1 | 69 | 128.4 | 541.1 | 0 | 27.9 | 1644 | 43.2 | 9 |
| 4 CPU, 8 GB, line of 100 Mbps | 5 at 6 Mbps, cached | 1 | 20 | 21 | 50.1 | 69.8 | 0 | 0 | 41.7 | 0 | 2.5 | 750 | 62.1 | 3 |
| 4 CPU, 8 GB, line of 100 Mbps | 10 at 6 Mbps, cached | 1 | 38 | 26.2 | 41.1 | 43.5 | 3 | 1.7 | 75.4 | 0 | 2.5 | 694 | 63.1 | 7 |
| 4 CPU, 8 GB, line of 100 Mbps | 15 at 6 Mbps, cached | 1 | 47 | 19.3 | 33 | 35.3 | 24 | 86.8 | 76.5 | 0 | 2.3 | 698 | 44.7 | 16 |
| 4 CPU, 8 GB, line of 100 Mbps | 20 at 6 Mbps, cached | 1 | 52 | 18.9 | 29.4 | 33 | 28 | 145.4 | 90.3 | 0 | 2.1 | 703 | 36.8 | 19 |
| 4 CPU, 8 GB, line of 100 Mbps | 40 at 6 Mbps, cached | 1 | 47 | 47 | 66.2 | 68.2 | 2 | 11.5 | 86.6 | 0 | 1.8 | 721 | 70.9 | 20 |
| 4 CPU, 8 GB, line of 500 Mbps | 40 at 6 Mbps, cached | 1 | 160 | 13.7 | 22.1 | 28.5 | 1 | 1.4 | 305.7 | 0 | 5.3 | 825 | 19.7 | 30 |
| 4 CPU, 8 GB, line of 500 Mbps | 60 at 6 Mbps, cached | 1 | 187 | 15.3 | 61.6 | 104.4 | 77 | 121.3 | 368.1 | 0 | 9.1 | 790 | 21.8 | 46 |
| 4 CPU, 8 GB, line of 500 Mbps | 80 at 6 Mbps, cached | 1 | 210 | 27.5 | 182.6 | 239.1 | 63 | 386.1 | 429.3 | 0 | 6 | 790 | 34 | 52 |
| 4 CPU, 8 GB, line of 500 Mbps | 100 at 6 Mbps, cached | 1 | 212 | 30.1 | 193.8 | 214.8 | 95 | 784.3 | 405.9 | 0 | 10.2 | 804 | 33.8 | 60 |
| 1 CPU, 512 MB | 40 at 6 Mbps, cached | 3 | 160 | 23.6 | 69.7 | 104.4 | 0 | 0 | 341 | 0 | 76.6 | 512 | 6.1 | 6 |
| 1 CPU, 512 MB | 80 at 6 Mbps, cached | 3 | 320 | 133.9 | 269 | 289.7 | 0 | 0 | 673.3 | 0 | 70.4 | 512 | 13 | 11 |
| 1 CPU, 512 MB | 120 at 6 Mbps, cached | 3 | 480 | 296.4 | 490.1 | 520.9 | 0 | 0 | 955.2 | 0 | 99.6 | 512 | 13.8 | 15 |
| 1 CPU, 512 MB | 160 at 6 Mbps, cached | 3 | 524 | 502.4 | 873.5 | 1004.3 | 160 | 180.8 | 1097 | 0 | 99.7 | 512 | 20.8 | 16 |
| 1 CPU, 512 MB | 200 at 6 Mbps, cached | 3 | 602 | 823.6 | 1262 | 1397.6 | 200 | 667.2 | 1162 | 0 | 99.7 | 512 | 12.7 | 18 |
| 1 CPU, 1 GB | 40 at 6 Mbps, cached | 3 | 160 | 11.9 | 37.4 | 51.4 | 0 | 0 | 354.5 | 0 | 94.8 | 1023 | 4.7 | 6 |
| 1 CPU, 1 GB | 80 at 6 Mbps, cached | 3 | 320 | 115.9 | 272.1 | 306.4 | 0 | 0 | 687.9 | 0 | 63.4 | 1024 | 16.7 | 10 |
| 1 CPU, 1 GB | 120 at 6 Mbps, cached | 3 | 480 | 212.8 | 394 | 426.4 | 1 | 0.4 | 984.5 | 0 | 87.3 | 1024 | 19.4 | 13 |
| 1 CPU, 1 GB | 160 at 6 Mbps, cached | 3 | 640 | 458.1 | 714 | 810.3 | 85 | 12.5 | 1249.5 | 0 | 99.7 | 1024 | 18.2 | 17 |
| 1 CPU, 1 GB | 200 at 6 Mbps, cached | 3 | 657 | 572.4 | 1014.9 | 1049.7 | 199 | 224.9 | 1370.3 | 0 | 99.7 | 1024 | 20.3 | 18 |
| 2 CPU, 4 GB | 80 at 6 Mbps, cached | 3 | 321 | 5.2 | 23.4 | 40.2 | 0 | 0 | 711.1 | 0 | 57.8 | 2104 | 3.9 | 11 |
| 2 CPU, 4 GB | 120 at 6 Mbps, cached | 3 | 480 | 10.9 | 117.9 | 178 | 0 | 0 | 1055.7 | 0 | 32.1 | 1957 | 6.9 | 15 |
| 2 CPU, 4 GB | 160 at 6 Mbps, cached | 3 | 640 | 38.5 | 236 | 286.3 | 0 | 0 | 1352.2 | 0 | 39.7 | 1978 | 5.3 | 18 |
| 2 CPU, 4 GB | 200 at 6 Mbps, cached | 3 | 800 | 112.7 | 499 | 580.1 | 0 | 0 | 1627.3 | 0 | 50.1 | 1994 | 8.2 | 20 |
| 2 CPU, 4 GB | 300 at 6 Mbps, cached | 3 | 984 | 448.7 | 1081.6 | 1268 | 273 | 346.8 | 2069.4 | 0 | 57.4 | 1937 | 11.2 | 26 |
| 4 CPU, 8 GB | 120 at 6 Mbps, cached | 3 | 480 | 8.1 | 27.2 | 41.2 | 0 | 0 | 1066.9 | 0 | 29.5 | 2320 | 4.7 | 16 |
| 4 CPU, 8 GB | 200 at 6 Mbps, cached | 3 | 800 | 88.9 | 231.5 | 262.3 | 0 | 0.1 | 1751.8 | 0 | 15.6 | 2323 | 29.4 | 23 |
| 4 CPU, 8 GB | 300 at 6 Mbps, cached | 3 | 1201 | 283.7 | 766.8 | 906 | 0 | 0 | 2459.5 | 0 | 23 | 2272 | 36.1 | 31 |
| 4 CPU, 8 GB | 400 at 6 Mbps, cached | 3 | 1600 | 668.9 | 1185.1 | 1420.1 | 131 | 18.4 | 2969.7 | 0 | 33.5 | 2214 | 33.9 | 34 |
| 4 CPU, 8 GB | 600 at 6 Mbps, cached | 3 | 1743 | 1023.7 | 4465.2 | 4772.7 | 1019 | 3739.4 | 2940 | 0 | 37.5 | 2308 | 19.7 | 37 |
| 4 CPU, 8 GB | 10 at 6 Mbps, not cached | 3 | 40 | 8.9 | 195.7 | 318.2 | 0 | 0 | 87.4 | 0 | 14 | 1470 | 4.9 | 2 |
| 4 CPU, 8 GB | 20 at 6 Mbps, not cached | 3 | 80 | 24.6 | 462.9 | 651.9 | 0 | 0 | 169.9 | 0 | 18.2 | 1124 | 16.7 | 3 |
| 4 CPU, 8 GB | 40 at 6 Mbps, not cached | 3 | 160 | 101.5 | 922.2 | 1126.1 | 0 | 0 | 331.8 | 0 | 26 | 1469 | 41.5 | 5 |
| 4 CPU, 8 GB | 80 at 6 Mbps, not cached | 3 | 258 | 447.9 | 1478.4 | 1632 | 78 | 120.9 | 531.5 | 0 | 29 | 1763 | 38.2 | 8 |
| 8 CPU, 12 GB | 120 at 6 Mbps, cached | 3 | 480 | 7.8 | 26.1 | 32 | 0 | 0 | 1068.1 | 0 | 14.7 | 2498 | 4.9 | 15 |
| 8 CPU, 12 GB | 200 at 6 Mbps, cached | 3 | 800 | 92.3 | 268.5 | 321.5 | 0 | 0 | 1741.9 | 0 | 8 | 2347 | 32.9 | 22 |
| 8 CPU, 12 GB | 300 at 6 Mbps, cached | 3 | 1201 | 290.4 | 716.6 | 860.3 | 0 | 0 | 2449.6 | 0 | 10.4 | 2316 | 33.1 | 30 |
| 8 CPU, 12 GB | 400 at 6 Mbps, cached | 3 | 1602 | 601.8 | 1160.8 | 1380.8 | 90 | 12.2 | 3040.7 | 0 | 15.4 | 2375 | 33.8 | 35 |
| 8 CPU, 12 GB | 600 at 6 Mbps, cached | 3 | 1678 | 1010.9 | 4433.8 | 4701.1 | 1001 | 3267.2 | 2898.9 | 0 | 16.2 | 2461 | 15.4 | 35 |
| 12 CPU, 16 GB | 120 at 6 Mbps, cached | 3 | 480 | 7.2 | 25.7 | 33.4 | 0 | 0 | 1066.6 | 0 | 10.3 | 2518 | 4.3 | 15 |
| 12 CPU, 16 GB | 200 at 6 Mbps, cached | 3 | 800 | 99.3 | 272 | 308.6 | 0 | 0 | 1756.7 | 0 | 5 | 2339 | 32.4 | 24 |
| 12 CPU, 16 GB | 300 at 6 Mbps, cached | 3 | 1200 | 282.2 | 752.9 | 897.9 | 0 | 0 | 2475.9 | 0 | 7.6 | 2289 | 36.5 | 30 |
| 12 CPU, 16 GB | 400 at 6 Mbps, cached | 3 | 1601 | 612.6 | 1130.5 | 1335.3 | 79 | 13.5 | 3024.4 | 0 | 9.8 | 2351 | 45.5 | 35 |
| 12 CPU, 16 GB | 600 at 6 Mbps, cached | 3 | 1785 | 1094.2 | 4401.1 | 4647.4 | 1066 | 2974.5 | 3066.8 | 0 | 12.5 | 2436 | 18.1 | 35 |

### Restart during uploads

| Run | Load | Runs | Ready again s | Lost | Twice | Wrong checksums | Broken | Errors |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 CPU, 512 MB, restart | 100 accepted files, 5 saved before | 1 | 6.1 | 0 | 0 | 0 | 0 | 0 |
| 4 CPU, 8 GB, restart | 100 accepted files, 7 saved before | 1 | 6.5 | 0 | 0 | 0 | 0 | 0 |

<!-- results:end -->

## How to read the results

- **Runs:** how often it was measured. With more than one run, each number is the average, but errors,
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

**Known mistakes of these runs.** All results on this page are of revision `7e88039b`. Later versions differ:

- **8 files at once:** the runs with 8 and 16 concurrent transfers sent them right after a start of
  TGDrive, all others later. After a start, that revision sent one file at a time and allowed one more every five
  seconds. So these runs show the start and [not the setting](../speed.md#many-files-at-once). The 100 small
  files were sent in the opposite order, so their difference says nothing about the setting either.
- **600 and 1,000 people:** the waits of about 15 seconds were new connections. That revision accepted
  one in each turn of its event loop, while people with an open connection went on.
- **100 people in the drive with 1,000,000 items:** each search read the whole path of up to 2,000 folders one
  by one. The folders of `grow` are nested 200 deep on average, more than in most real drives.

## Repeat the measurement

> [!WARNING]
> Use a separate test drive with its own bots, channel and database. The suite makes heavy load and
> uploads several gigabytes to Telegram. Never run it on a server that belongs to somebody else.

1. Install a [test drive with MongoDB on the same server](../setup-server.md#mongodb-on-the-same-server)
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
   row with their average.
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
3. Alternate until each setting has three runs, and use the average.

| Setting | Runs | Whole import s | Receiving s | Uploading s | Telegram waits |
| --- | --- | --- | --- | --- | --- |
| Temporary copies allowed | not measured | not measured | not measured | not measured | not measured |
| Kept out of the channel | not measured | not measured | not measured | not measured | not measured |
