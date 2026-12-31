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
| 4 CPU, 8 GB, 1 bot | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 152 | 1 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, 2 bots | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 151 | 2 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, 4 bots | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 150 | 4 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, 8 bots | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 151 | 8 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, MongoDB on the same server | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 155 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, MongoDB 10 ms away | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, simulated distance to MongoDB | 4 | 8192 | 153 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, MongoDB 100 ms away | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, simulated distance to MongoDB | 4 | 8192 | 154 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, MongoDB 40 ms away | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, simulated distance to MongoDB | 4 | 8192 | 154 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, 1,000 items | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 112 | 0 | 4 | 960 | the same server, other cores |
| 4 CPU, 8 GB, 100,000 items | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 112 | 0 | 4 | 96000 | the same server, other cores |
| 4 CPU, 8 GB, 1,000,000 items | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 112 | 0 | 4 | 960000 | the same server, other cores |
| 4 CPU, 8 GB, line of 100 Mbps | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server, line limited | 4 | 8192 | 158 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server, line limited | 4 | 8192 | 705 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, line of 500 Mbps | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server, line limited | 4 | 8192 | 156 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server, line limited | 4 | 8192 | 734 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, long load | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 154 | 11 | 4 | 24 | the same server, other cores |
| 1 CPU, 512 MB | 3 | 2026-12-30 | 93f170fb | App limited to 1 CPU, 512 MB, MongoDB on the same server | 1 | 512 | 145 | 11 | 2 | 24 | the same server, other cores |
| 1 CPU, 512 MB, restart | 3 | 2026-12-30 | 93f170fb | App limited to 1 CPU, 512 MB, MongoDB on the same server | 1 | 512 | 402 | 11 | 2 | 24 | the same server, other cores |
| 1 CPU, 1 GB | 3 | 2026-12-30 | 93f170fb | App limited to 1 CPU, 1 GB, MongoDB on the same server | 1 | 1024 | 146 | 11 | 2 | 24 | the same server, other cores |
| 2 CPU, 4 GB | 3 | 2026-12-30 | 93f170fb | App limited to 2 CPU, 4 GB, MongoDB on the same server | 2 | 4096 | 146 | 11 | 2 | 24 | the same server, other cores |
| 4 CPU, 8 GB | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 146 | 11 | 4 | 24 | the same server, other cores |
| 4 CPU, 8 GB, restart | 1 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 2277 | 11 | 4 | 24 | the same server, other cores |
| 8 CPU, 12 GB | 3 | 2026-12-30 | 93f170fb | App limited to 8 CPU, 12 GB, MongoDB on the same server | 8 | 12288 | 146 | 11 | 8 | 24 | the same server, other cores |
| 12 CPU, 16 GB | 3 | 2026-12-30 | 93f170fb | App limited to 12 CPU, 16 GB, MongoDB on the same server | 12 | 16384 | 147 | 11 | 12 | 24 | the same server, other cores |
| 4 CPU, 8 GB, ten minutes | 3 | 2026-12-30 | 93f170fb | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 154 | 11 | 4 | 24 | the same server, other cores |

### People browsing

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Requests/s | Downloads Mbps | Errors | CPU % | Memory MiB | Ping p95 ms | Load CPU % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, MongoDB on the same server | 100 people | 3 | 2412 | 3.9 | 58 | 107.3 | 151.8 | - | 0 | 15.4 | 160 | 27.5 | 8 |
| 4 CPU, 8 GB, MongoDB 10 ms away | 100 people | 3 | 2410 | 3.7 | 50.6 | 89.1 | 151.2 | - | 0 | 14.1 | 157 | 25.8 | 7 |
| 4 CPU, 8 GB, MongoDB 100 ms away | 100 people | 3 | 2340 | 4.6 | 131.9 | 196.1 | 146.7 | - | 0 | 14.5 | 159 | 27.1 | 7 |
| 4 CPU, 8 GB, MongoDB 40 ms away | 100 people | 3 | 2363 | 4.2 | 76 | 120.2 | 148.7 | - | 0 | 14.5 | 159 | 30.9 | 7 |
| 4 CPU, 8 GB, 1,000 items | 100 people | 3 | 2487 | 2.7 | 8.3 | 12.8 | 156.2 | - | 0 | 12.2 | 116 | 2.7 | 8 |
| 4 CPU, 8 GB, 100,000 items | 100 people | 3 | 2395 | 4.5 | 91.7 | 167.1 | 150.2 | - | 0 | 17.4 | 135 | 34.8 | 8 |
| 4 CPU, 8 GB, 1,000,000 items | 100 people | 3 | 2231 | 21.8 | 312.8 | 475 | 139.7 | - | 0 | 21.1 | 160 | 71.7 | 7 |
| 4 CPU, 8 GB, line of 100 Mbps | 25 people | 3 | 613 | 3.3 | 80.7 | 96.1 | 38.7 | - | 0 | 5.4 | 163 | 37.8 | 3 |
| 4 CPU, 8 GB, line of 100 Mbps | 25 people during 4 downloads | 3 | 512 | 39.4 | 129.2 | 3203 | 28.4 | 87.5 | 0 | 4.7 | 710 | 68.7 | 9 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 25 people during 4 downloads | 3 | 585 | 8.4 | 107.7 | 179.9 | 37.1 | 66 | 0 | 6.3 | 724 | 84 | 6 |
| 4 CPU, 8 GB, line of 500 Mbps | 25 people | 3 | 615 | 3 | 35.2 | 50 | 38.7 | - | 0 | 5.3 | 160 | 9.7 | 3 |
| 4 CPU, 8 GB, line of 500 Mbps | 25 people during 4 downloads | 3 | 558 | 20.4 | 67.1 | 1073.3 | 34.8 | 464.5 | 0 | 7.6 | 743 | 24.9 | 15 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 25 people during 4 downloads | 3 | 609 | 3.4 | 36 | 44.8 | 38.4 | 313.2 | 0 | 12.1 | 737 | 13.9 | 13 |
| 1 CPU, 512 MB | 100 people | 3 | 2406 | 3.6 | 52.5 | 107 | 151.1 | - | 0 | 56.4 | 154 | 23.6 | 8 |
| 1 CPU, 512 MB | 300 people | 3 | 5925 | 135.4 | 384.5 | 505.7 | 370.5 | - | 0 | 98.5 | 159 | 122.9 | 14 |
| 1 CPU, 512 MB | 600 people | 3 | 6290 | 830.6 | 1537.2 | 1795.2 | 383.3 | - | 0 | 100 | 177 | 397.6 | 15 |
| 1 CPU, 512 MB | 1000 people | 3 | 6161 | 1921.2 | 3473.2 | 3956.1 | 363.6 | - | 0 | 99.6 | 191 | 939.8 | 16 |
| 1 CPU, 1 GB | 100 people | 3 | 2440 | 3.2 | 38.2 | 83.5 | 153.6 | - | 0 | 49.7 | 153 | 21.7 | 7 |
| 1 CPU, 1 GB | 300 people | 3 | 6092 | 100.8 | 381.4 | 511.9 | 379.9 | - | 0 | 97.3 | 161 | 116.6 | 14 |
| 1 CPU, 1 GB | 600 people | 3 | 6489 | 762.9 | 1438.5 | 1742.3 | 397.9 | - | 0 | 99.4 | 183 | 371.6 | 15 |
| 1 CPU, 1 GB | 1000 people | 3 | 6655 | 1697 | 3134.6 | 3582.5 | 395.4 | - | 0 | 100 | 191 | 772.9 | 15 |
| 2 CPU, 4 GB | 100 people | 3 | 2404 | 4.4 | 58.8 | 108.3 | 151.4 | - | 0 | 31.1 | 154 | 29.1 | 8 |
| 2 CPU, 4 GB | 300 people | 3 | 5324 | 199.3 | 671.4 | 897.1 | 329.8 | - | 0 | 50.5 | 163 | 179.9 | 13 |
| 2 CPU, 4 GB | 600 people | 3 | 5465 | 1081.1 | 1949.6 | 2362.8 | 328.3 | - | 0 | 52.1 | 188 | 531.8 | 14 |
| 2 CPU, 4 GB | 1000 people | 3 | 5804 | 2052.7 | 3954.6 | 4821 | 342.5 | - | 0 | 51.4 | 200 | 859.8 | 14 |
| 4 CPU, 8 GB | 100 people | 3 | 2414 | 3.8 | 47.6 | 89.6 | 152 | - | 0 | 14.6 | 154 | 27.7 | 7 |
| 4 CPU, 8 GB | 300 people | 3 | 5493 | 181.3 | 526.5 | 711.2 | 342.9 | - | 0 | 25.5 | 163 | 160.6 | 13 |
| 4 CPU, 8 GB | 600 people | 3 | 5939 | 954.8 | 1692.5 | 1941.1 | 359.8 | - | 0 | 26.3 | 177 | 500.8 | 14 |
| 4 CPU, 8 GB | 1000 people | 3 | 6095 | 1958.4 | 3633.4 | 4279.1 | 351.4 | - | 0 | 25.9 | 194 | 946.1 | 14 |
| 8 CPU, 12 GB | 100 people | 3 | 2422 | 4.1 | 47.3 | 95.3 | 152 | - | 0 | 7.7 | 153 | 23.9 | 8 |
| 8 CPU, 12 GB | 300 people | 3 | 5125 | 244.3 | 641.8 | 853.7 | 317.3 | - | 0 | 13 | 162 | 195 | 13 |
| 8 CPU, 12 GB | 600 people | 3 | 5475 | 1076.7 | 1904.1 | 2278.7 | 331.1 | - | 0 | 13.4 | 186 | 391.8 | 13 |
| 8 CPU, 12 GB | 1000 people | 3 | 5525 | 2217.6 | 4117.4 | 4874.5 | 323.2 | - | 0 | 13.1 | 195 | 925.2 | 13 |
| 12 CPU, 16 GB | 100 people | 3 | 2413 | 3.8 | 47.3 | 92.3 | 151.5 | - | 0 | 4.7 | 156 | 22.2 | 7 |
| 12 CPU, 16 GB | 300 people | 3 | 5541 | 186.1 | 507.5 | 657.4 | 344 | - | 0 | 8.7 | 164 | 155.4 | 13 |
| 12 CPU, 16 GB | 600 people | 3 | 5468 | 1061.4 | 1940.3 | 2212.8 | 334.6 | - | 0 | 8.9 | 182 | 496.2 | 13 |
| 12 CPU, 16 GB | 1000 people | 3 | 5752 | 2105.1 | 3942.7 | 4533.8 | 340 | - | 0 | 8.7 | 194 | 1061.9 | 14 |
| 4 CPU, 8 GB, ten minutes | 100 people | 3 | 98353 | 3.4 | 37.3 | 69.5 | 163.6 | - | 0 | 16 | 162 | 22.1 | 7 |

### Drive pages

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, MongoDB on the same server | a folder with 100 items, first time | 3 | 20 | 10.2 | 12.5 | 15.5 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | a folder with 100 items, by size | 3 | 20 | 10.4 | 12.6 | 13.1 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | a folder with 100 items, opened before | 3 | 20 | 1.8 | 2.3 | 2.4 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | search for a common word | 3 | 20 | 5 | 6.1 | 6.4 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | search for a rare word | 3 | 20 | 2.2 | 2.5 | 2.8 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | recent files | 3 | 20 | 3.1 | 3.5 | 3.8 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | status | 3 | 20 | 1.5 | 1.7 | 1.9 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | a folder with 100 items, first time | 3 | 20 | 35.6 | 38.2 | 39.8 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | a folder with 100 items, by size | 3 | 20 | 35.5 | 37.6 | 37.8 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | a folder with 100 items, opened before | 3 | 20 | 1.8 | 2.5 | 2.8 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | search for a common word | 3 | 20 | 19.9 | 21 | 21.4 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | search for a rare word | 3 | 20 | 14.2 | 15.1 | 15.4 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | recent files | 3 | 20 | 15.2 | 15.7 | 16 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | status | 3 | 20 | 1.4 | 1.9 | 2.2 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | a folder with 100 items, first time | 3 | 20 | 227.8 | 231.5 | 240.3 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | a folder with 100 items, by size | 3 | 20 | 227.5 | 230 | 231.7 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | a folder with 100 items, opened before | 3 | 20 | 1.9 | 2.2 | 2.7 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | search for a common word | 3 | 20 | 119.7 | 120.9 | 190.7 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | search for a rare word | 3 | 20 | 105.4 | 105.9 | 107.6 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | recent files | 3 | 20 | 109.4 | 110.2 | 110.5 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | status | 3 | 20 | 1.5 | 2.2 | 2.7 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | a folder with 100 items, first time | 3 | 20 | 104.1 | 107.2 | 110.4 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | a folder with 100 items, by size | 3 | 20 | 104.5 | 106.5 | 109.2 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | a folder with 100 items, opened before | 3 | 20 | 1.9 | 2.5 | 3 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | search for a common word | 3 | 20 | 57.2 | 58.8 | 59.9 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | search for a rare word | 3 | 20 | 44.9 | 45.4 | 45.5 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | recent files | 3 | 20 | 48.6 | 49.2 | 53.3 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | status | 3 | 20 | 1.4 | 2.5 | 4.7 | 0 |
| 4 CPU, 8 GB, 1,000 items | a folder with 271 items, first time | 3 | 20 | 10.1 | 13.4 | 14.6 | 0 |
| 4 CPU, 8 GB, 1,000 items | a folder with 271 items, by size | 3 | 20 | 9.7 | 11.9 | 12.9 | 0 |
| 4 CPU, 8 GB, 1,000 items | a folder with 271 items, opened before | 3 | 20 | 1.6 | 1.9 | 2.2 | 0 |
| 4 CPU, 8 GB, 1,000 items | search for a common word | 3 | 20 | 6.6 | 8.4 | 11.6 | 0 |
| 4 CPU, 8 GB, 1,000 items | search for a rare word | 3 | 20 | 1.8 | 2.3 | 2.6 | 0 |
| 4 CPU, 8 GB, 1,000 items | recent files | 3 | 20 | 1.7 | 2 | 3.5 | 0 |
| 4 CPU, 8 GB, 1,000 items | status | 3 | 20 | 1 | 1.3 | 2.9 | 0 |
| 4 CPU, 8 GB, 100,000 items | a folder with 20153 items, first time | 3 | 20 | 22.7 | 30 | 32.2 | 0 |
| 4 CPU, 8 GB, 100,000 items | a folder with 20153 items, by size | 3 | 20 | 22.5 | 28.7 | 30.2 | 0 |
| 4 CPU, 8 GB, 100,000 items | a folder with 20153 items, opened before | 3 | 20 | 1.6 | 2.3 | 2.6 | 0 |
| 4 CPU, 8 GB, 100,000 items | search for a common word | 3 | 20 | 42.1 | 53.1 | 95.9 | 0 |
| 4 CPU, 8 GB, 100,000 items | search for a rare word | 3 | 20 | 2.1 | 2.8 | 3.9 | 0 |
| 4 CPU, 8 GB, 100,000 items | recent files | 3 | 20 | 1.8 | 3 | 4.1 | 0 |
| 4 CPU, 8 GB, 100,000 items | status | 3 | 20 | 1 | 1.3 | 3.4 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | a folder with 200200 items, first time | 3 | 20 | 109.8 | 130.5 | 150.9 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | a folder with 200200 items, by size | 3 | 20 | 113.5 | 133 | 142 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | a folder with 200200 items, opened before | 3 | 20 | 1.6 | 2.3 | 2.6 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | search for a common word | 3 | 20 | 56.3 | 74.5 | 316.4 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | search for a rare word | 3 | 20 | 2.1 | 3.1 | 3.9 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | recent files | 3 | 20 | 2.2 | 2.8 | 3.6 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | status | 3 | 20 | 1 | 1.3 | 3.5 | 0 |
| 1 CPU, 512 MB | a folder with 100 items, first time | 3 | 20 | 9.8 | 11.2 | 12.1 | 0 |
| 1 CPU, 512 MB | a folder with 100 items, by size | 3 | 20 | 10 | 12.4 | 13.1 | 0 |
| 1 CPU, 512 MB | a folder with 100 items, opened before | 3 | 20 | 1.5 | 1.8 | 1.9 | 0 |
| 1 CPU, 512 MB | search for a common word | 3 | 20 | 4.4 | 5.7 | 6.1 | 0 |
| 1 CPU, 512 MB | search for a rare word | 3 | 20 | 2.1 | 2.7 | 2.8 | 0 |
| 1 CPU, 512 MB | recent files | 3 | 20 | 3 | 3.7 | 4 | 0 |
| 1 CPU, 512 MB | status | 3 | 20 | 1.3 | 1.6 | 1.8 | 0 |
| 1 CPU, 1 GB | a folder with 100 items, first time | 3 | 20 | 9.3 | 11.5 | 12 | 0 |
| 1 CPU, 1 GB | a folder with 100 items, by size | 3 | 20 | 10.2 | 12 | 12.6 | 0 |
| 1 CPU, 1 GB | a folder with 100 items, opened before | 3 | 20 | 1.5 | 1.9 | 2.4 | 0 |
| 1 CPU, 1 GB | search for a common word | 3 | 20 | 4.3 | 5.2 | 5.7 | 0 |
| 1 CPU, 1 GB | search for a rare word | 3 | 20 | 1.9 | 2.2 | 2.4 | 0 |
| 1 CPU, 1 GB | recent files | 3 | 20 | 2.4 | 2.9 | 3.1 | 0 |
| 1 CPU, 1 GB | status | 3 | 20 | 1.4 | 1.5 | 1.6 | 0 |
| 2 CPU, 4 GB | a folder with 100 items, first time | 3 | 20 | 10.2 | 12.4 | 12.9 | 0 |
| 2 CPU, 4 GB | a folder with 100 items, by size | 3 | 20 | 10 | 12.2 | 12.6 | 0 |
| 2 CPU, 4 GB | a folder with 100 items, opened before | 3 | 20 | 2 | 2.6 | 3 | 0 |
| 2 CPU, 4 GB | search for a common word | 3 | 20 | 5.3 | 6.4 | 6.9 | 0 |
| 2 CPU, 4 GB | search for a rare word | 3 | 20 | 2.3 | 2.9 | 3.4 | 0 |
| 2 CPU, 4 GB | recent files | 3 | 20 | 3.2 | 3.8 | 4.1 | 0 |
| 2 CPU, 4 GB | status | 3 | 20 | 1.4 | 2 | 2.1 | 0 |
| 4 CPU, 8 GB | a folder with 100 items, first time | 3 | 20 | 10 | 11.5 | 12 | 0 |
| 4 CPU, 8 GB | a folder with 100 items, by size | 3 | 20 | 9.9 | 11.4 | 12.5 | 0 |
| 4 CPU, 8 GB | a folder with 100 items, opened before | 3 | 20 | 1.7 | 2.2 | 2.6 | 0 |
| 4 CPU, 8 GB | search for a common word | 3 | 20 | 5 | 6.3 | 6.7 | 0 |
| 4 CPU, 8 GB | search for a rare word | 3 | 20 | 2 | 2.6 | 2.9 | 0 |
| 4 CPU, 8 GB | recent files | 3 | 20 | 2.7 | 3.2 | 3.4 | 0 |
| 4 CPU, 8 GB | status | 3 | 20 | 1.2 | 1.5 | 1.7 | 0 |
| 8 CPU, 12 GB | a folder with 100 items, first time | 3 | 20 | 10.6 | 12.7 | 13.1 | 0 |
| 8 CPU, 12 GB | a folder with 100 items, by size | 3 | 20 | 10.3 | 12.1 | 12.6 | 0 |
| 8 CPU, 12 GB | a folder with 100 items, opened before | 3 | 20 | 1.7 | 2.4 | 2.7 | 0 |
| 8 CPU, 12 GB | search for a common word | 3 | 20 | 4.8 | 6.2 | 6.6 | 0 |
| 8 CPU, 12 GB | search for a rare word | 3 | 20 | 2.1 | 2.6 | 2.8 | 0 |
| 8 CPU, 12 GB | recent files | 3 | 20 | 3 | 3.5 | 3.9 | 0 |
| 8 CPU, 12 GB | status | 3 | 20 | 1.4 | 1.8 | 2 | 0 |
| 12 CPU, 16 GB | a folder with 100 items, first time | 3 | 20 | 10.5 | 13.1 | 14 | 0 |
| 12 CPU, 16 GB | a folder with 100 items, by size | 3 | 20 | 10.6 | 13.2 | 13.4 | 0 |
| 12 CPU, 16 GB | a folder with 100 items, opened before | 3 | 20 | 2.1 | 2.7 | 3 | 0 |
| 12 CPU, 16 GB | search for a common word | 3 | 20 | 5.7 | 7.7 | 8 | 0 |
| 12 CPU, 16 GB | search for a rare word | 3 | 20 | 2.8 | 3.7 | 4.1 | 0 |
| 12 CPU, 16 GB | recent files | 3 | 20 | 3.6 | 4.4 | 4.9 | 0 |
| 12 CPU, 16 GB | status | 3 | 20 | 1.7 | 1.9 | 2.2 | 0 |

### Changes

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, MongoDB on the same server | create a folder | 3 | 20 | 9.7 | 11.6 | 13.4 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | rename a folder | 3 | 20 | 10 | 12.7 | 14 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | trash a folder | 3 | 20 | 10.4 | 14.2 | 15.3 | 0 |
| 4 CPU, 8 GB, MongoDB on the same server | restore a folder | 3 | 20 | 12.3 | 14 | 15.8 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | create a folder | 3 | 20 | 53.6 | 56.3 | 56.5 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | rename a folder | 3 | 20 | 65.1 | 70.8 | 71.4 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | trash a folder | 3 | 20 | 77.2 | 80.1 | 83.3 | 0 |
| 4 CPU, 8 GB, MongoDB 10 ms away | restore a folder | 3 | 20 | 100.5 | 105.1 | 122.9 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | create a folder | 3 | 20 | 415.6 | 418.8 | 420.6 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | rename a folder | 3 | 20 | 517.3 | 519.5 | 521.5 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | trash a folder | 3 | 20 | 619.4 | 621.7 | 628.3 | 0 |
| 4 CPU, 8 GB, MongoDB 100 ms away | restore a folder | 3 | 20 | 824.3 | 826.7 | 833.8 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | create a folder | 3 | 20 | 175.5 | 177.5 | 182.8 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | rename a folder | 3 | 20 | 217.1 | 219.2 | 219.9 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | trash a folder | 3 | 20 | 259.1 | 261.1 | 261.9 | 0 |
| 4 CPU, 8 GB, MongoDB 40 ms away | restore a folder | 3 | 20 | 344 | 347.4 | 351.8 | 0 |
| 4 CPU, 8 GB, 1,000 items | create a folder | 3 | 20 | 8.2 | 11.1 | 13.7 | 0 |
| 4 CPU, 8 GB, 1,000 items | rename a folder | 3 | 20 | 8.2 | 10.1 | 10.8 | 0 |
| 4 CPU, 8 GB, 1,000 items | trash a folder | 3 | 20 | 9.4 | 11.8 | 14.5 | 0 |
| 4 CPU, 8 GB, 1,000 items | restore a folder | 3 | 20 | 11 | 13.8 | 15.4 | 0 |
| 4 CPU, 8 GB, 100,000 items | create a folder | 3 | 20 | 8 | 10.7 | 11.8 | 0 |
| 4 CPU, 8 GB, 100,000 items | rename a folder | 3 | 20 | 8.9 | 11.3 | 14.4 | 0 |
| 4 CPU, 8 GB, 100,000 items | trash a folder | 3 | 20 | 9.7 | 13.2 | 15.1 | 0 |
| 4 CPU, 8 GB, 100,000 items | restore a folder | 3 | 20 | 11.1 | 14.1 | 14.6 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | create a folder | 3 | 20 | 9.4 | 11.4 | 12.5 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | rename a folder | 3 | 20 | 9.2 | 12.2 | 12.8 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | trash a folder | 3 | 20 | 10.6 | 14.2 | 18.1 | 0 |
| 4 CPU, 8 GB, 1,000,000 items | restore a folder | 3 | 20 | 12.6 | 15.2 | 17.9 | 0 |
| 1 CPU, 512 MB | create a folder | 3 | 20 | 9 | 13.8 | 16 | 0 |
| 1 CPU, 512 MB | rename a folder | 3 | 20 | 9 | 14.8 | 16.1 | 0 |
| 1 CPU, 512 MB | trash a folder | 3 | 20 | 10 | 15.3 | 17.8 | 0 |
| 1 CPU, 512 MB | restore a folder | 3 | 20 | 11.6 | 17.7 | 18.7 | 0 |
| 1 CPU, 1 GB | create a folder | 3 | 20 | 9.2 | 14.7 | 15.9 | 0 |
| 1 CPU, 1 GB | rename a folder | 3 | 20 | 9.1 | 13.8 | 14.7 | 0 |
| 1 CPU, 1 GB | trash a folder | 3 | 20 | 10 | 15.3 | 16.9 | 0 |
| 1 CPU, 1 GB | restore a folder | 3 | 20 | 11.6 | 17.5 | 19 | 0 |
| 2 CPU, 4 GB | create a folder | 3 | 20 | 10.2 | 12.6 | 13.8 | 0 |
| 2 CPU, 4 GB | rename a folder | 3 | 20 | 10.4 | 12.8 | 13.3 | 0 |
| 2 CPU, 4 GB | trash a folder | 3 | 20 | 10.7 | 14.2 | 14.4 | 0 |
| 2 CPU, 4 GB | restore a folder | 3 | 20 | 12.7 | 16 | 17.9 | 0 |
| 4 CPU, 8 GB | create a folder | 3 | 20 | 8.9 | 11.4 | 11.7 | 0 |
| 4 CPU, 8 GB | rename a folder | 3 | 20 | 9 | 11.6 | 11.9 | 0 |
| 4 CPU, 8 GB | trash a folder | 3 | 20 | 9.8 | 11.9 | 14.3 | 0 |
| 4 CPU, 8 GB | restore a folder | 3 | 20 | 11.2 | 14.2 | 14.4 | 0 |
| 8 CPU, 12 GB | create a folder | 3 | 20 | 9.8 | 11.9 | 12.8 | 0 |
| 8 CPU, 12 GB | rename a folder | 3 | 20 | 9.6 | 11.7 | 12 | 0 |
| 8 CPU, 12 GB | trash a folder | 3 | 20 | 10.3 | 13.3 | 15.4 | 0 |
| 8 CPU, 12 GB | restore a folder | 3 | 20 | 12.4 | 15.4 | 15.9 | 0 |
| 12 CPU, 16 GB | create a folder | 3 | 20 | 10.9 | 12.9 | 14.4 | 0 |
| 12 CPU, 16 GB | rename a folder | 3 | 20 | 11.6 | 14 | 19 | 0 |
| 12 CPU, 16 GB | trash a folder | 3 | 20 | 11.7 | 15 | 15.7 | 0 |
| 12 CPU, 16 GB | restore a folder | 3 | 20 | 13.9 | 16.6 | 19.2 | 0 |

### Small uploads

| Run | Load | Runs | Accepted s | Saved s | Files/min | Lost | Twice | Wrong checksums | Errors | CPU % | Memory MiB | Ping p95 ms | Load CPU % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 100 files of 100 KiB | 3 | 7.2 | 326.5 | 18 | 0 | 0 | 0 | 0 | 30.2 | 167 | 2.4 | 1 |
| 4 CPU, 8 GB, 2 bots | 100 files of 100 KiB | 3 | 6.5 | 161.7 | 37 | 0 | 0 | 0 | 0 | 30.2 | 165 | 3.4 | 1 |
| 4 CPU, 8 GB, 4 bots | 100 files of 100 KiB | 3 | 7.2 | 99.3 | 60 | 0 | 0 | 0 | 0 | 30.1 | 165 | 8 | 1 |
| 4 CPU, 8 GB, 8 bots | 100 files of 100 KiB | 3 | 6.8 | 48.3 | 124 | 0 | 0 | 0 | 0 | 30 | 167 | 18.8 | 1 |
| 4 CPU, 8 GB, MongoDB on the same server | 100 files of 100 KiB | 3 | 7.1 | 48.4 | 124 | 0 | 0 | 0 | 0 | 30 | 172 | 18.3 | 1 |
| 4 CPU, 8 GB, MongoDB 10 ms away | 100 files of 100 KiB | 3 | 7.3 | 48.4 | 124 | 0 | 0 | 0 | 0 | 29.7 | 170 | 22.2 | 1 |
| 4 CPU, 8 GB, MongoDB 100 ms away | 100 files of 100 KiB | 3 | 22.6 | 62.6 | 96 | 0 | 0 | 0 | 0 | 10.4 | 169 | 7.1 | 1 |
| 4 CPU, 8 GB, MongoDB 40 ms away | 100 files of 100 KiB | 3 | 10.1 | 48.4 | 124 | 0 | 0 | 0 | 0 | 20.9 | 170 | 11.5 | 1 |
| 1 CPU, 512 MB | 100 files of 100 KiB | 3 | 3.5 | 47.7 | 126 | 0 | 0 | 0 | 0 | 78.4 | 155 | 4.9 | 1 |
| 1 CPU, 1 GB | 100 files of 100 KiB | 3 | 4.3 | 47.8 | 126 | 0 | 0 | 0 | 0 | 87.1 | 157 | 6.8 | 2 |
| 2 CPU, 4 GB | 100 files of 100 KiB | 3 | 5.7 | 48.1 | 125 | 0 | 0 | 0 | 0 | 59.9 | 157 | 10.6 | 1 |
| 4 CPU, 8 GB | 100 files of 100 KiB | 3 | 4.8 | 47.8 | 125 | 0 | 0 | 0 | 0 | 26.3 | 158 | 10.2 | 1 |
| 8 CPU, 12 GB | 100 files of 100 KiB | 3 | 5.5 | 47.8 | 126 | 0 | 0 | 0 | 0 | 14.8 | 161 | 11.9 | 1 |
| 12 CPU, 16 GB | 100 files of 100 KiB | 3 | 5.3 | 47.8 | 126 | 0 | 0 | 0 | 0 | 9.4 | 160 | 12 | 2 |

### Large upload

| Run | Load | Runs | To the server Mbps | Then to Telegram s | Whole way Mbps | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 1024 MiB | 3 | 844.9 | 63.1 | 117.3 | 21.8 | 1246 | 4.4 | 7 | 74 |
| 4 CPU, 8 GB, 2 bots | 1024 MiB | 3 | 808.9 | 34.6 | 190 | 22.9 | 1251 | 5.2 | 11 | 71 |
| 4 CPU, 8 GB, 4 bots | 1024 MiB | 3 | 826.8 | 20.8 | 275.6 | 23.5 | 1265 | 5.7 | 14 | 54 |
| 4 CPU, 8 GB, 8 bots | 1024 MiB | 3 | 845 | 23.2 | 269 | 23.3 | 1264 | 4.8 | 14 | 46 |
| 4 CPU, 8 GB, line of 100 Mbps | 256 MiB | 3 | 812.2 | 24.6 | 78.9 | 17.6 | 458 | 8.4 | 5 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 256 MiB | 3 | 861.6 | 34.2 | 58.6 | 17.7 | 987 | 12 | 4 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps | 256 MiB | 3 | 792.4 | 11.1 | 156.2 | 16.3 | 455 | 9 | 9 | 27 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 256 MiB | 3 | 851.1 | 9.8 | 173.6 | 18.3 | 1010 | 8.3 | 8 | 0 |
| 1 CPU, 512 MB | 1024 MiB | 3 | 892.7 | 25.3 | 262.4 | 88.1 | 512 | 6.5 | 14 | 53 |
| 1 CPU, 1 GB | 1024 MiB | 3 | 854.3 | 25 | 259.8 | 91.3 | 1024 | 6.4 | 14 | 50 |
| 2 CPU, 4 GB | 1024 MiB | 3 | 879.2 | 24.2 | 266.2 | 48.7 | 1253 | 6.6 | 14 | 47 |
| 4 CPU, 8 GB | 1024 MiB | 3 | 911.4 | 18 | 312.3 | 25.2 | 1262 | 6.5 | 16 | 54 |
| 8 CPU, 12 GB | 1024 MiB | 3 | 881.8 | 24.7 | 266.1 | 12.6 | 1266 | 5 | 14 | 49 |
| 12 CPU, 16 GB | 1024 MiB | 3 | 889.4 | 23 | 269.9 | 8 | 1265 | 5.1 | 14 | 48 |
| 4 CPU, 8 GB, ten minutes | 1024 MiB | 3 | 919.7 | 20 | 292.6 | 23.3 | 1260 | 5.2 | 12 | 51 |

### Large download

| Run | Load | Runs | First byte ms | Mbps | Checksum | Broken | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 1024 MiB, cold | 3 | 631.7 | 124.9 | equal | 0 | 12.7 | 2263 | 4 | 3 | 20 |
| 4 CPU, 8 GB, 1 bot | 1024 MiB, warm | 3 | 6 | 5183.8 | equal | 0 | 11.2 | 2264 | 6.1 | 72 | 0 |
| 4 CPU, 8 GB, 2 bots | 1024 MiB, cold | 3 | 407.5 | 263.1 | equal | 0 | 24.5 | 2261 | 6.2 | 5 | 39 |
| 4 CPU, 8 GB, 2 bots | 1024 MiB, warm | 3 | 6.3 | 5025 | equal | 0 | 21.5 | 2262 | 4 | 70 | 0 |
| 4 CPU, 8 GB, 4 bots | 1024 MiB, cold | 3 | 646.5 | 458.2 | equal | 0 | 30 | 2292 | 23.5 | 8 | 0 |
| 4 CPU, 8 GB, 4 bots | 1024 MiB, warm | 3 | 10.5 | 5159.3 | equal | 0 | 29.6 | 2293 | 4.6 | 72 | 0 |
| 4 CPU, 8 GB, 8 bots | 1024 MiB, cold | 3 | 354.4 | 386.5 | equal | 0 | 29.2 | 2259 | 31.6 | 7 | 0 |
| 4 CPU, 8 GB, 8 bots | 1024 MiB, warm | 3 | 7.3 | 5236.8 | equal | 0 | 29.6 | 2290 | 4.8 | 73 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps | 256 MiB, cold | 3 | 699.8 | 90.1 | equal | 0 | 10.1 | 697 | 30.3 | 5 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps | 256 MiB, warm | 3 | 5.3 | 95.4 | equal | 0 | 7.3 | 700 | 24.3 | 6 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 256 MiB, cold | 3 | 225.5 | 64.4 | equal | 0 | 7.5 | 723 | 8.2 | 5 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 256 MiB, warm | 3 | 13.6 | 69 | equal | 0 | 6.4 | 723 | 5.8 | 5 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps | 256 MiB, cold | 3 | 692.3 | 244.7 | equal | 0 | 20.7 | 728 | 32.7 | 8 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps | 256 MiB, warm | 3 | 6.6 | 476.5 | equal | 0 | 21.2 | 730 | 9.6 | 15 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 256 MiB, cold | 3 | 307.7 | 215.5 | equal | 0 | 18.7 | 737 | 7.4 | 10 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 256 MiB, warm | 3 | 7.2 | 340.8 | equal | 0 | 18.2 | 737 | 1.6 | 15 | 0 |
| 1 CPU, 512 MB | 1024 MiB, cold | 3 | 411.6 | 344.8 | equal | 0 | 87.1 | 512 | 24.7 | 6 | 0 |
| 1 CPU, 512 MB | 1024 MiB, warm | 3 | 11.1 | 568.7 | equal | 0 | 83 | 512 | 19.4 | 10 | 0 |
| 1 CPU, 1 GB | 1024 MiB, cold | 3 | 496.3 | 360 | equal | 0 | 96.4 | 935 | 60.2 | 6 | 0 |
| 1 CPU, 1 GB | 1024 MiB, warm | 3 | 13.5 | 938.1 | equal | 0 | 99.3 | 1023 | 84.2 | 15 | 0 |
| 2 CPU, 4 GB | 1024 MiB, cold | 3 | 744.4 | 400.7 | equal | 0 | 57.1 | 1621 | 39.8 | 7 | 0 |
| 2 CPU, 4 GB | 1024 MiB, warm | 3 | 11.6 | 1312.5 | equal | 0 | 62 | 1951 | 44.6 | 21 | 0 |
| 4 CPU, 8 GB | 1024 MiB, cold | 3 | 666.1 | 477.7 | equal | 0 | 29.9 | 2120 | 43.8 | 9 | 0 |
| 4 CPU, 8 GB | 1024 MiB, warm | 3 | 6 | 5130.8 | equal | 0 | 30.1 | 2145 | 3.9 | 73 | 0 |
| 8 CPU, 12 GB | 1024 MiB, cold | 3 | 438.3 | 402.1 | equal | 0 | 14.9 | 2290 | 41.3 | 7 | 0 |
| 8 CPU, 12 GB | 1024 MiB, warm | 3 | 6.9 | 4906.4 | equal | 0 | 14.8 | 2353 | 4.6 | 71 | 0 |
| 12 CPU, 16 GB | 1024 MiB, cold | 3 | 458.8 | 390.7 | equal | 0 | 10.1 | 2317 | 42.4 | 7 | 0 |
| 12 CPU, 16 GB | 1024 MiB, warm | 3 | 6.7 | 4810.7 | equal | 0 | 10.2 | 2403 | 4.5 | 69 | 0 |
| 4 CPU, 8 GB, ten minutes | 1024 MiB, cold | 3 | 525.7 | 471.4 | equal | 0 | 29 | 2168 | 45.2 | 8 | 0 |
| 4 CPU, 8 GB, ten minutes | 1024 MiB, warm | 3 | 6.6 | 5147.8 | equal | 0 | 28.7 | 2184 | 4.4 | 71 | 0 |

### Several files, upload

| Run | Load | Runs | On the server s | In Telegram s | Whole way Mbps | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 8 files of 128 MiB | 3 | 5.9 | 67.7 | 127 | 52 | 2122 | 8.6 | 7 | 47 |
| 4 CPU, 8 GB, 2 bots | 8 files of 128 MiB | 3 | 6.3 | 41.1 | 209.2 | 47.2 | 2463 | 14.3 | 10 | 64 |
| 4 CPU, 8 GB, 4 bots | 8 files of 128 MiB | 3 | 6.2 | 27.6 | 311.5 | 49.7 | 2645 | 27.6 | 14 | 73 |
| 4 CPU, 8 GB, 8 bots | 8 files of 128 MiB | 3 | 6.2 | 25 | 343.8 | 49.9 | 2576 | 29.1 | 15 | 0 |
| 4 CPU, 8 GB | 8 files of 128 MiB | 3 | 5 | 25.4 | 338.6 | 53.2 | 2218 | 26.7 | 16 | 0 |

### Several files, download

| Run | Load | Runs | Seconds | Total Mbps | Checksum | Broken | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 8 files of 128 MiB, cold | 3 | 80.1 | 113.5 | equal | 0 | 17.5 | 2885 | 7 | 3 | 26 |
| 4 CPU, 8 GB, 2 bots | 8 files of 128 MiB, cold | 3 | 31.7 | 271.3 | equal | 0 | 28.9 | 3086 | 22 | 6 | 0 |
| 4 CPU, 8 GB, 4 bots | 8 files of 128 MiB, cold | 3 | 23.7 | 362.9 | equal | 0 | 29.4 | 2834 | 35.2 | 7 | 0 |
| 4 CPU, 8 GB, 8 bots | 8 files of 128 MiB, cold | 3 | 25.9 | 337 | equal | 0 | 29.3 | 2585 | 55.2 | 6 | 0 |
| 4 CPU, 8 GB | 8 files of 128 MiB, cold | 3 | 26.3 | 329.2 | equal | 0 | 28.7 | 2277 | 59.8 | 6 | 0 |

### Long upload

| Run | Load | Runs | First 20 s Mbps | Last third Mbps | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, long load | for 240 s | 3 | 363.4 | 459.3 | 67.1 | 2443 | 43.5 | 25 | 27 |

### Long download

| Run | Load | Runs | First 20 s Mbps | Last third Mbps | Broken | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, long load | for 240 s | 3 | 439.5 | 396.7 | 0 | 30.8 | 2494 | 78.8 | 8 | 0 |

### Seeking, first byte

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Errors |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | cold cache | 3 | 20 | 181.4 | 246.4 | 375.7 | 0 |
| 4 CPU, 8 GB, 1 bot | warm cache | 3 | 20 | 2.6 | 4.1 | 5.5 | 0 |
| 4 CPU, 8 GB, 2 bots | cold cache | 3 | 20 | 120.9 | 222.1 | 380.3 | 0 |
| 4 CPU, 8 GB, 2 bots | warm cache | 3 | 20 | 1.9 | 3.1 | 4.7 | 0 |
| 4 CPU, 8 GB, 4 bots | cold cache | 3 | 20 | 114.6 | 158.2 | 186.3 | 0 |
| 4 CPU, 8 GB, 4 bots | warm cache | 3 | 20 | 1.9 | 3.3 | 5.1 | 0 |
| 4 CPU, 8 GB, 8 bots | cold cache | 3 | 20 | 116.1 | 503.7 | 536.2 | 0 |
| 4 CPU, 8 GB, 8 bots | warm cache | 3 | 20 | 2 | 2.9 | 5.5 | 0 |
| 1 CPU, 512 MB | cold cache | 3 | 20 | 122.2 | 370.6 | 793.4 | 0 |
| 1 CPU, 512 MB | warm cache | 3 | 20 | 6.2 | 9 | 9.5 | 0 |
| 1 CPU, 1 GB | cold cache | 3 | 20 | 118.1 | 456.3 | 542.7 | 0 |
| 1 CPU, 1 GB | warm cache | 3 | 20 | 3.2 | 7.2 | 11.6 | 0 |
| 2 CPU, 4 GB | cold cache | 3 | 20 | 115.1 | 412.9 | 471.2 | 0 |
| 2 CPU, 4 GB | warm cache | 3 | 20 | 2.8 | 5.2 | 7.9 | 0 |
| 4 CPU, 8 GB | cold cache | 3 | 20 | 112 | 320.9 | 451 | 0 |
| 4 CPU, 8 GB | warm cache | 3 | 20 | 2.2 | 3.8 | 5.3 | 0 |
| 8 CPU, 12 GB | cold cache | 3 | 20 | 117.5 | 326.2 | 439.1 | 0 |
| 8 CPU, 12 GB | warm cache | 3 | 20 | 2.4 | 3.7 | 5.3 | 0 |
| 12 CPU, 16 GB | cold cache | 3 | 20 | 171.3 | 878.9 | 1517.7 | 0 |
| 12 CPU, 16 GB | warm cache | 3 | 20 | 2 | 3.2 | 4.7 | 0 |

### Viewers

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Stalls | Stalled s | Total Mbps | Errors | CPU % | Memory MiB | Ping p95 ms | Load CPU % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 10 at 6 Mbps, not cached | 3 | 38 | 5.8 | 614.1 | 697.8 | 6 | 6.3 | 76.5 | 0 | 13.3 | 891 | 3.9 | 2 |
| 4 CPU, 8 GB, 1 bot | 20 at 6 Mbps, not cached | 3 | 55 | 7.1 | 1059.9 | 1243.6 | 20 | 105.4 | 108.8 | 0 | 13.8 | 773 | 5.4 | 3 |
| 4 CPU, 8 GB, 1 bot | 40 at 6 Mbps, not cached | 3 | 75 | 440.4 | 2226.4 | 2397.3 | 32 | 310.6 | 116.9 | 0 | 14.2 | 896 | 5.3 | 3 |
| 4 CPU, 8 GB, 1 bot | 80 at 6 Mbps, not cached | 3 | 93 | 2626.6 | 5688.5 | 6028.5 | 13 | 164 | 117.1 | 0 | 13.7 | 1029 | 7 | 4 |
| 4 CPU, 8 GB, 2 bots | 10 at 6 Mbps, not cached | 3 | 40 | 9.9 | 190.9 | 220.5 | 0 | 0 | 86.1 | 0 | 13.3 | 850 | 4.6 | 2 |
| 4 CPU, 8 GB, 2 bots | 20 at 6 Mbps, not cached | 3 | 80 | 13 | 356.3 | 438.8 | 0 | 0 | 165.1 | 0 | 20.6 | 745 | 6.2 | 4 |
| 4 CPU, 8 GB, 2 bots | 40 at 6 Mbps, not cached | 3 | 143 | 13.8 | 834.8 | 984.4 | 30 | 32.3 | 307.3 | 0 | 25.7 | 1059 | 9.5 | 6 |
| 4 CPU, 8 GB, 2 bots | 80 at 6 Mbps, not cached | 3 | 201 | 26.8 | 1630 | 1802.2 | 80 | 475.3 | 387.9 | 0 | 27.5 | 1324 | 14.7 | 8 |
| 4 CPU, 8 GB, 4 bots | 10 at 6 Mbps, not cached | 3 | 40 | 10.6 | 201.2 | 248.1 | 0 | 0 | 86.7 | 0 | 14.4 | 1146 | 5.7 | 2 |
| 4 CPU, 8 GB, 4 bots | 20 at 6 Mbps, not cached | 3 | 80 | 33 | 302.5 | 349.4 | 0 | 0 | 169.9 | 0 | 19 | 1133 | 12.7 | 3 |
| 4 CPU, 8 GB, 4 bots | 40 at 6 Mbps, not cached | 3 | 160 | 55.4 | 658.2 | 798.4 | 3 | 0.3 | 328 | 0 | 28.4 | 1262 | 24.1 | 6 |
| 4 CPU, 8 GB, 4 bots | 80 at 6 Mbps, not cached | 3 | 250 | 71.8 | 1301.9 | 1434.1 | 76 | 279.1 | 509.5 | 0 | 28.3 | 1558 | 27.7 | 9 |
| 4 CPU, 8 GB, 8 bots | 10 at 6 Mbps, not cached | 3 | 40 | 9.5 | 195 | 577.1 | 0 | 0 | 85.3 | 0 | 14.8 | 1295 | 5.7 | 2 |
| 4 CPU, 8 GB, 8 bots | 20 at 6 Mbps, not cached | 3 | 80 | 24.9 | 424.2 | 819.9 | 0 | 0 | 170.4 | 0 | 19.7 | 1180 | 18.2 | 4 |
| 4 CPU, 8 GB, 8 bots | 40 at 6 Mbps, not cached | 3 | 160 | 112 | 742.4 | 1141.7 | 1 | 0.5 | 330.2 | 0 | 27.1 | 1171 | 37.4 | 6 |
| 4 CPU, 8 GB, 8 bots | 80 at 6 Mbps, not cached | 3 | 252 | 520.9 | 1256.8 | 1399.6 | 77 | 139.4 | 520.6 | 0 | 28 | 1456 | 35.8 | 9 |
| 4 CPU, 8 GB, line of 100 Mbps | 5 at 6 Mbps, cached | 3 | 20 | 23.6 | 48.9 | 59.4 | 0 | 0 | 41.3 | 0 | 2.5 | 699 | 68.4 | 3 |
| 4 CPU, 8 GB, line of 100 Mbps | 10 at 6 Mbps, cached | 3 | 37 | 27.2 | 70.3 | 74.9 | 8 | 3.2 | 72.7 | 0 | 3.1 | 702 | 78.2 | 6 |
| 4 CPU, 8 GB, line of 100 Mbps | 15 at 6 Mbps, cached | 3 | 44 | 20.4 | 41.9 | 49.2 | 15 | 54.1 | 86.6 | 0 | 2.5 | 700 | 56.5 | 13 |
| 4 CPU, 8 GB, line of 100 Mbps | 20 at 6 Mbps, cached | 3 | 47 | 23.5 | 70.2 | 76.6 | 18 | 127.6 | 84.1 | 0 | 2.4 | 704 | 68.5 | 14 |
| 4 CPU, 8 GB, line of 100 Mbps | 40 at 6 Mbps, cached | 3 | 52 | 38.3 | 57.2 | 66.6 | 9 | 98.3 | 89.9 | 0 | 2.7 | 714 | 66.7 | 22 |
| 4 CPU, 8 GB, line of 500 Mbps | 40 at 6 Mbps, cached | 3 | 160 | 12.8 | 28.8 | 49.1 | 0 | 0.4 | 304.9 | 0 | 7.1 | 764 | 22.1 | 33 |
| 4 CPU, 8 GB, line of 500 Mbps | 60 at 6 Mbps, cached | 3 | 189 | 20.5 | 80.8 | 102.4 | 58 | 128.5 | 369 | 0 | 6.1 | 743 | 29.2 | 44 |
| 4 CPU, 8 GB, line of 500 Mbps | 80 at 6 Mbps, cached | 3 | 246 | 25.8 | 154.1 | 205.2 | 128 | 445.5 | 422.9 | 0 | 7.8 | 757 | 29.3 | 61 |
| 4 CPU, 8 GB, line of 500 Mbps | 100 at 6 Mbps, cached | 3 | 221 | 29.4 | 195.2 | 245.9 | 97 | 793.8 | 405 | 0 | 8.9 | 773 | 33.7 | 63 |
| 1 CPU, 512 MB | 40 at 6 Mbps, cached | 3 | 160 | 31.8 | 91.2 | 141.9 | 0 | 0 | 351.1 | 0 | 73.9 | 512 | 9.3 | 7 |
| 1 CPU, 512 MB | 80 at 6 Mbps, cached | 3 | 320 | 163.8 | 359.6 | 383.3 | 0 | 0 | 670.3 | 0 | 81.3 | 512 | 13.2 | 12 |
| 1 CPU, 512 MB | 120 at 6 Mbps, cached | 3 | 480 | 430.4 | 586.3 | 664.5 | 0 | 0 | 941.6 | 0 | 98.5 | 512 | 15.9 | 15 |
| 1 CPU, 512 MB | 160 at 6 Mbps, cached | 3 | 495 | 654.3 | 1012.8 | 1062.4 | 160 | 374.3 | 987 | 0 | 99.6 | 512 | 18.5 | 16 |
| 1 CPU, 512 MB | 200 at 6 Mbps, cached | 3 | 601 | 805.4 | 1359.8 | 1465.5 | 275 | 957.7 | 1113.3 | 0 | 99.5 | 512 | 16.5 | 18 |
| 1 CPU, 1 GB | 40 at 6 Mbps, cached | 3 | 160 | 24.7 | 123.1 | 189.4 | 0 | 0 | 351.5 | 0 | 91.2 | 1024 | 7.3 | 6 |
| 1 CPU, 1 GB | 80 at 6 Mbps, cached | 3 | 320 | 156.3 | 346 | 385.5 | 0 | 0.1 | 679.2 | 0 | 63 | 1024 | 26.2 | 11 |
| 1 CPU, 1 GB | 120 at 6 Mbps, cached | 3 | 480 | 280.5 | 444.4 | 486.8 | 0 | 0 | 980.3 | 0 | 95.8 | 1024 | 21.7 | 14 |
| 1 CPU, 1 GB | 160 at 6 Mbps, cached | 3 | 640 | 452.4 | 685.7 | 704.1 | 93 | 13.7 | 1233.2 | 0 | 99.6 | 1024 | 23.1 | 18 |
| 1 CPU, 1 GB | 200 at 6 Mbps, cached | 3 | 606 | 630.1 | 1000.1 | 1042.2 | 200 | 371.9 | 1213.9 | 0 | 98.6 | 1024 | 22.9 | 17 |
| 2 CPU, 4 GB | 80 at 6 Mbps, cached | 3 | 320 | 6.2 | 31.5 | 65.5 | 0 | 0 | 710.9 | 0 | 64.3 | 1981 | 4.3 | 11 |
| 2 CPU, 4 GB | 120 at 6 Mbps, cached | 3 | 480 | 18.4 | 177.2 | 239.3 | 0 | 0 | 1019.5 | 0 | 36 | 1925 | 8.3 | 15 |
| 2 CPU, 4 GB | 160 at 6 Mbps, cached | 3 | 640 | 16.5 | 418.4 | 476.7 | 0 | 0 | 1355 | 0 | 43.3 | 1905 | 9.9 | 17 |
| 2 CPU, 4 GB | 200 at 6 Mbps, cached | 3 | 801 | 55.5 | 583.7 | 694.6 | 0 | 0 | 1647.2 | 0 | 47.1 | 1914 | 16 | 20 |
| 2 CPU, 4 GB | 300 at 6 Mbps, cached | 3 | 1101 | 412 | 1356.8 | 1467.7 | 152 | 214 | 2163.1 | 0 | 58.3 | 1959 | 24.8 | 28 |
| 4 CPU, 8 GB | 120 at 6 Mbps, cached | 3 | 481 | 13.9 | 66.5 | 78.1 | 0 | 0 | 1066.7 | 0 | 30.1 | 2147 | 10.7 | 17 |
| 4 CPU, 8 GB | 200 at 6 Mbps, cached | 3 | 801 | 69.1 | 225.4 | 247.8 | 0 | 0 | 1750.4 | 0 | 14.9 | 2150 | 29 | 24 |
| 4 CPU, 8 GB | 300 at 6 Mbps, cached | 3 | 1201 | 509.1 | 764.3 | 794.2 | 1 | 1 | 2369.8 | 0 | 29.9 | 2171 | 26.4 | 31 |
| 4 CPU, 8 GB | 400 at 6 Mbps, cached | 3 | 1204 | 900.3 | 1293.7 | 1364 | 400 | 1181.6 | 2310.4 | 0 | 26.1 | 2177 | 22.9 | 30 |
| 4 CPU, 8 GB | 600 at 6 Mbps, cached | 3 | 1217 | 1957 | 2641.9 | 2726.7 | 615 | 6924 | 1946.5 | 0 | 29.9 | 2339 | 16.1 | 31 |
| 4 CPU, 8 GB | 10 at 6 Mbps, not cached | 3 | 40 | 15 | 243.5 | 306.4 | 0 | 0 | 87.1 | 0 | 12 | 1096 | 7 | 2 |
| 4 CPU, 8 GB | 20 at 6 Mbps, not cached | 3 | 80 | 25 | 492.2 | 700.5 | 0 | 0 | 171.3 | 0 | 18.8 | 809 | 20.3 | 4 |
| 4 CPU, 8 GB | 40 at 6 Mbps, not cached | 3 | 160 | 127 | 925.5 | 1301.3 | 0 | 0 | 332.5 | 0 | 27.2 | 1152 | 47.1 | 6 |
| 4 CPU, 8 GB | 80 at 6 Mbps, not cached | 3 | 244 | 583.5 | 1327 | 1548.3 | 80 | 201.8 | 492.9 | 0 | 28.5 | 1436 | 47.3 | 8 |
| 8 CPU, 12 GB | 120 at 6 Mbps, cached | 3 | 480 | 10.8 | 43 | 66.6 | 0 | 0 | 1067.4 | 0 | 14.8 | 2354 | 9 | 15 |
| 8 CPU, 12 GB | 200 at 6 Mbps, cached | 3 | 801 | 80 | 237.7 | 272.9 | 0 | 0 | 1761.9 | 0 | 7.9 | 2317 | 34.3 | 23 |
| 8 CPU, 12 GB | 300 at 6 Mbps, cached | 3 | 1200 | 363.1 | 653.8 | 686.6 | 43 | 5.6 | 2419.7 | 0 | 16.5 | 2341 | 38.9 | 31 |
| 8 CPU, 12 GB | 400 at 6 Mbps, cached | 3 | 1205 | 847.9 | 1240.5 | 1312.9 | 400 | 901.1 | 2380 | 0 | 15.7 | 2385 | 33.5 | 29 |
| 8 CPU, 12 GB | 600 at 6 Mbps, cached | 3 | 1227 | 1853 | 2350.1 | 2418.1 | 616 | 6157.6 | 2077.1 | 0 | 15.5 | 2489 | 19.5 | 31 |
| 12 CPU, 16 GB | 120 at 6 Mbps, cached | 3 | 480 | 10.2 | 36.8 | 46 | 0 | 0 | 1068 | 0 | 10.3 | 2404 | 6.3 | 16 |
| 12 CPU, 16 GB | 200 at 6 Mbps, cached | 3 | 800 | 122.1 | 304.4 | 334.6 | 0 | 0 | 1730.5 | 0 | 5.9 | 2352 | 42.6 | 25 |
| 12 CPU, 16 GB | 300 at 6 Mbps, cached | 3 | 1201 | 378.1 | 663.1 | 692.4 | 0 | 0.2 | 2436.1 | 0 | 9.3 | 2339 | 66.1 | 32 |
| 12 CPU, 16 GB | 400 at 6 Mbps, cached | 3 | 1204 | 905.2 | 1260.4 | 1312.1 | 401 | 943.8 | 2350.8 | 0 | 10 | 2399 | 47.7 | 31 |
| 12 CPU, 16 GB | 600 at 6 Mbps, cached | 3 | 1232 | 1884.7 | 2443.6 | 2499.9 | 617 | 6214.1 | 2064.2 | 0 | 11 | 2510 | 22.7 | 32 |
| 4 CPU, 8 GB, ten minutes | 300 at 6 Mbps, cached | 3 | 32491 | 135.2 | 418.4 | 595.9 | 82 | 51.2 | 1812.2 | 0 | 29.1 | 2205 | 20 | 19 |

### Restart during uploads

| Run | Load | Runs | Ready again s | Lost | Twice | Wrong checksums | Broken | Errors |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 CPU, 512 MB, restart | 100 accepted files, 5 saved before | 3 | 6.9 | 0 | 0 | 0 | 0 | 0 |
| 4 CPU, 8 GB, restart | 100 accepted files, 7 saved before | 1 | 6.9 | 0 | 0 | 0 | 0 | 0 |
| 4 CPU, 8 GB, restart | 100 accepted files, 20 saved before | 1 | 6.5 | 0 | 0 | 0 | 0 | 0 |
| 4 CPU, 8 GB, restart | 100 accepted files, 26 saved before | 1 | 7.3 | 0 | 0 | 0 | 0 | 0 |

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
- **Order:** the groups (sizes, browsing, bots) took turns, three times during
  four hours. The database runs and the large drives were each repeated three times in a row.
- **Measured once:** the slow lines, the restarts, the four minutes without a pause, and 100 small files
  for most sizes and numbers of bots. Look at the column **Runs**.
- **A distant database** and **a slow line** were made with Linux traffic control (`tc`) on the network of
  the containers.
- **The large drives** held only names and sizes, and ran without a connection to Telegram.
- **How far the runs differ:** uploads of one large file by up to 15 %, downloads by up to 27 %. With
  2 CPU, one download was half as fast as the other two. Groups of 300 people waited up to eight times
  longer in the first round than in the third. We do not know why. In the drive with 1,000,000 items, the
  slowest 5 % of 100 people waited 0.6 to 1.5 seconds.

**Known mistakes of these runs.** All results on this page are of revision `7e88039b`. Later versions differ:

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
