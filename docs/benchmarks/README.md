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
| 4 CPU, 8 GB, 1 bot | 3 | 2026-12-31 | ddce83e3 | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 153 | 1 | 4 | 125 | the same server, other cores |
| 4 CPU, 8 GB, 2 bots | 3 | 2026-12-31 | ddce83e3 | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 148 | 2 | 4 | 125 | the same server, other cores |
| 4 CPU, 8 GB, 4 bots | 3 | 2026-12-31 | ddce83e3 | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 154 | 4 | 4 | 125 | the same server, other cores |
| 4 CPU, 8 GB, 8 bots | 3 | 2026-12-31 | ddce83e3 | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 155 | 8 | 4 | 125 | the same server, other cores |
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
| 1 CPU, 512 MB | 3 | 2026-12-31 | 93f170fb, ddce83e3 | App limited to 1 CPU, 512 MB, MongoDB on the same server | 1 | 512 | 145 | 11 | 2 | 74 | the same server, other cores |
| 1 CPU, 512 MB, restart | 1 | 2026-12-31 | ddce83e3 | App limited to 1 CPU, 512 MB, MongoDB on the same server | 1 | 512 | 366 | 11 | 2 | 125 | the same server, other cores |
| 1 CPU, 1 GB | 3 | 2026-12-31 | 93f170fb, ddce83e3 | App limited to 1 CPU, 1 GB, MongoDB on the same server | 1 | 1024 | 146 | 11 | 2 | 74 | the same server, other cores |
| 2 CPU, 4 GB | 3 | 2026-12-31 | 93f170fb, ddce83e3 | App limited to 2 CPU, 4 GB, MongoDB on the same server | 2 | 4096 | 148 | 11 | 2 | 74 | the same server, other cores |
| 4 CPU, 8 GB | 3 | 2026-12-31 | 93f170fb, ddce83e3 | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 146 | 11 | 4 | 74 | the same server, other cores |
| 4 CPU, 8 GB, restart | 1 | 2026-12-31 | ddce83e3 | App limited to 4 CPU, 8 GB, MongoDB on the same server | 4 | 8192 | 1975 | 11 | 4 | 125 | the same server, other cores |
| 8 CPU, 12 GB | 3 | 2026-12-31 | 93f170fb, ddce83e3 | App limited to 8 CPU, 12 GB, MongoDB on the same server | 8 | 12288 | 146 | 11 | 8 | 74 | the same server, other cores |
| 12 CPU, 16 GB | 3 | 2026-12-31 | 93f170fb, ddce83e3 | App limited to 12 CPU, 16 GB, MongoDB on the same server | 12 | 16384 | 148 | 11 | 12 | 74 | the same server, other cores |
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
| 4 CPU, 8 GB, 1 bot | 100 files of 100 KiB | 3 | 7.8 | 328 | 18 | 0 | 0 | 0 | 0 | 29.9 | 172 | 2.8 | 1 |
| 4 CPU, 8 GB, 2 bots | 100 files of 100 KiB | 3 | 7.8 | 178.6 | 34 | 0 | 0 | 0 | 0 | 30.1 | 164 | 5.2 | 1 |
| 4 CPU, 8 GB, 4 bots | 100 files of 100 KiB | 3 | 7.8 | 92.9 | 65 | 0 | 0 | 0 | 0 | 30 | 168 | 10 | 1 |
| 4 CPU, 8 GB, 8 bots | 100 files of 100 KiB | 3 | 7.8 | 48.7 | 123 | 0 | 0 | 0 | 0 | 30.3 | 171 | 20.1 | 2 |
| 4 CPU, 8 GB, MongoDB on the same server | 100 files of 100 KiB | 3 | 7.1 | 48.4 | 124 | 0 | 0 | 0 | 0 | 30 | 172 | 18.3 | 1 |
| 4 CPU, 8 GB, MongoDB 10 ms away | 100 files of 100 KiB | 3 | 7.3 | 48.4 | 124 | 0 | 0 | 0 | 0 | 29.7 | 170 | 22.2 | 1 |
| 4 CPU, 8 GB, MongoDB 100 ms away | 100 files of 100 KiB | 3 | 22.6 | 62.6 | 96 | 0 | 0 | 0 | 0 | 10.4 | 169 | 7.1 | 1 |
| 4 CPU, 8 GB, MongoDB 40 ms away | 100 files of 100 KiB | 3 | 10.1 | 48.4 | 124 | 0 | 0 | 0 | 0 | 20.9 | 170 | 11.5 | 1 |
| 1 CPU, 512 MB | 100 files of 100 KiB | 3 | 4.6 | 47.7 | 126 | 0 | 0 | 0 | 0 | 91.1 | 154 | 9.3 | 2 |
| 1 CPU, 1 GB | 100 files of 100 KiB | 3 | 5.7 | 48 | 125 | 0 | 0 | 0 | 0 | 96.3 | 156 | 13 | 2 |
| 2 CPU, 4 GB | 100 files of 100 KiB | 3 | 6.5 | 48.3 | 124 | 0 | 0 | 0 | 0 | 59.5 | 163 | 14.3 | 2 |
| 4 CPU, 8 GB | 100 files of 100 KiB | 3 | 6.4 | 48.3 | 124 | 0 | 0 | 0 | 0 | 30.4 | 161 | 20 | 2 |
| 8 CPU, 12 GB | 100 files of 100 KiB | 3 | 8.1 | 48.2 | 125 | 0 | 0 | 0 | 0 | 15.5 | 163 | 21 | 2 |
| 12 CPU, 16 GB | 100 files of 100 KiB | 3 | 7 | 48.1 | 125 | 0 | 0 | 0 | 0 | 9.8 | 161 | 20.4 | 2 |

### Large upload

| Run | Load | Runs | To the server Mbps | Then to Telegram s | Whole way Mbps | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 1024 MiB | 3 | 793 | 59.7 | 121.8 | 20.9 | 3332 | 4.6 | 7 | 27 |
| 4 CPU, 8 GB, 2 bots | 1024 MiB | 3 | 775.6 | 35.7 | 183.7 | 27.7 | 3334 | 5.6 | 10 | 65 |
| 4 CPU, 8 GB, 4 bots | 1024 MiB | 3 | 763.2 | 19 | 283.6 | 29.1 | 3174 | 7.7 | 15 | 40 |
| 4 CPU, 8 GB, 8 bots | 1024 MiB | 3 | 776.8 | 18.1 | 294.5 | 25 | 2972 | 6.8 | 15 | 53 |
| 4 CPU, 8 GB, line of 100 Mbps | 256 MiB | 3 | 812.2 | 24.6 | 78.9 | 17.6 | 458 | 8.4 | 5 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 256 MiB | 3 | 861.6 | 34.2 | 58.6 | 17.7 | 987 | 12 | 4 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps | 256 MiB | 3 | 792.4 | 11.1 | 156.2 | 16.3 | 455 | 9 | 9 | 27 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 256 MiB | 3 | 851.1 | 9.8 | 173.6 | 18.3 | 1010 | 8.3 | 8 | 0 |
| 1 CPU, 512 MB | 1024 MiB | 3 | 776.5 | 19.4 | 282.3 | 95.3 | 512 | 8.2 | 15 | 36 |
| 1 CPU, 1 GB | 1024 MiB | 3 | 727.1 | 19.4 | 275.8 | 94.9 | 1024 | 9.2 | 15 | 24 |
| 2 CPU, 4 GB | 1024 MiB | 3 | 797.4 | 18.1 | 297.2 | 48.9 | 2459 | 7.8 | 15 | 30 |
| 4 CPU, 8 GB | 1024 MiB | 3 | 857.1 | 18.2 | 303.3 | 27.4 | 2878 | 7.7 | 15 | 38 |
| 8 CPU, 12 GB | 1024 MiB | 3 | 731 | 17.9 | 289.8 | 13 | 2990 | 7.3 | 15 | 49 |
| 12 CPU, 16 GB | 1024 MiB | 3 | 737 | 18.2 | 287.8 | 9.2 | 3051 | 9 | 16 | 37 |
| 4 CPU, 8 GB, ten minutes | 1024 MiB | 3 | 919.7 | 20 | 292.6 | 23.3 | 1260 | 5.2 | 12 | 51 |

### Large download

| Run | Load | Runs | First byte ms | Mbps | Checksum | Broken | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 1024 MiB, cold | 3 | 204.6 | 146.2 | equal | 0 | 16.3 | 3631 | 4.9 | 4 | 29 |
| 4 CPU, 8 GB, 1 bot | 1024 MiB, warm | 3 | 7.8 | 4710.1 | equal | 0 | 12.5 | 3631 | 6 | 71 | 0 |
| 4 CPU, 8 GB, 2 bots | 1024 MiB, cold | 3 | 308.9 | 271.7 | equal | 0 | 26.2 | 3634 | 8.9 | 6 | 29 |
| 4 CPU, 8 GB, 2 bots | 1024 MiB, warm | 3 | 8 | 4520.3 | equal | 0 | 22.3 | 3634 | 4.9 | 71 | 0 |
| 4 CPU, 8 GB, 4 bots | 1024 MiB, cold | 3 | 438.1 | 442.5 | equal | 0 | 30.3 | 3344 | 21.6 | 8 | 0 |
| 4 CPU, 8 GB, 4 bots | 1024 MiB, warm | 3 | 7 | 4687.6 | equal | 0 | 29.4 | 3351 | 4.7 | 71 | 0 |
| 4 CPU, 8 GB, 8 bots | 1024 MiB, cold | 3 | 324.4 | 472.1 | equal | 0 | 30.1 | 3007 | 41.1 | 9 | 0 |
| 4 CPU, 8 GB, 8 bots | 1024 MiB, warm | 3 | 7.1 | 4505.3 | equal | 0 | 31 | 3048 | 5.3 | 70 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps | 256 MiB, cold | 3 | 699.8 | 90.1 | equal | 0 | 10.1 | 697 | 30.3 | 5 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps | 256 MiB, warm | 3 | 5.3 | 95.4 | equal | 0 | 7.3 | 700 | 24.3 | 6 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 256 MiB, cold | 3 | 225.5 | 64.4 | equal | 0 | 7.5 | 723 | 8.2 | 5 | 0 |
| 4 CPU, 8 GB, line of 100 Mbps, limit of 80 Mbps | 256 MiB, warm | 3 | 13.6 | 69 | equal | 0 | 6.4 | 723 | 5.8 | 5 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps | 256 MiB, cold | 3 | 692.3 | 244.7 | equal | 0 | 20.7 | 728 | 32.7 | 8 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps | 256 MiB, warm | 3 | 6.6 | 476.5 | equal | 0 | 21.2 | 730 | 9.6 | 15 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 256 MiB, cold | 3 | 307.7 | 215.5 | equal | 0 | 18.7 | 737 | 7.4 | 10 | 0 |
| 4 CPU, 8 GB, line of 500 Mbps, limit of 400 Mbps | 256 MiB, warm | 3 | 7.2 | 340.8 | equal | 0 | 18.2 | 737 | 1.6 | 15 | 0 |
| 1 CPU, 512 MB | 1024 MiB, cold | 3 | 597.2 | 395.5 | equal | 0 | 88.1 | 511 | 32.8 | 8 | 0 |
| 1 CPU, 512 MB | 1024 MiB, warm | 3 | 12.3 | 573.7 | equal | 0 | 85.5 | 512 | 24.5 | 11 | 0 |
| 1 CPU, 1 GB | 1024 MiB, cold | 3 | 849.9 | 405.1 | equal | 0 | 99.5 | 910 | 67.1 | 8 | 0 |
| 1 CPU, 1 GB | 1024 MiB, warm | 3 | 10.1 | 783.2 | equal | 0 | 99.4 | 1016 | 71.3 | 14 | 0 |
| 2 CPU, 4 GB | 1024 MiB, cold | 3 | 336.4 | 488.2 | equal | 0 | 58.9 | 2179 | 40.3 | 9 | 0 |
| 2 CPU, 4 GB | 1024 MiB, warm | 3 | 9 | 1421.3 | equal | 0 | 66.5 | 2473 | 36.9 | 23 | 0 |
| 4 CPU, 8 GB | 1024 MiB, cold | 3 | 454.6 | 483.3 | equal | 0 | 30 | 2818 | 46.2 | 9 | 0 |
| 4 CPU, 8 GB | 1024 MiB, warm | 3 | 8 | 4550.9 | equal | 0 | 29.4 | 2848 | 4.7 | 71 | 0 |
| 8 CPU, 12 GB | 1024 MiB, cold | 3 | 375.4 | 458.3 | equal | 0 | 15.3 | 3573 | 45.2 | 9 | 0 |
| 8 CPU, 12 GB | 1024 MiB, warm | 3 | 8.1 | 4269.3 | equal | 0 | 15 | 3641 | 4.2 | 68 | 0 |
| 12 CPU, 16 GB | 1024 MiB, cold | 3 | 488.1 | 425.2 | equal | 0 | 10.2 | 3796 | 55.5 | 9 | 0 |
| 12 CPU, 16 GB | 1024 MiB, warm | 3 | 8.5 | 3953.8 | equal | 0 | 9.9 | 3904 | 5.3 | 65 | 0 |
| 4 CPU, 8 GB, ten minutes | 1024 MiB, cold | 3 | 525.7 | 471.4 | equal | 0 | 29 | 2168 | 45.2 | 8 | 0 |
| 4 CPU, 8 GB, ten minutes | 1024 MiB, warm | 3 | 6.6 | 5147.8 | equal | 0 | 28.7 | 2184 | 4.4 | 71 | 0 |

### Several files, upload

| Run | Load | Runs | On the server s | In Telegram s | Whole way Mbps | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 8 files of 128 MiB | 3 | 6.9 | 68.3 | 125.8 | 46.4 | 1314 | 9 | 7 | 36 |
| 4 CPU, 8 GB, 2 bots | 8 files of 128 MiB | 3 | 7.1 | 40.4 | 214 | 51 | 1292 | 19 | 12 | 28 |
| 4 CPU, 8 GB, 4 bots | 8 files of 128 MiB | 3 | 6.7 | 26.3 | 326.9 | 52 | 1351 | 25.9 | 16 | 41 |
| 4 CPU, 8 GB, 8 bots | 8 files of 128 MiB | 3 | 6.6 | 25.2 | 342.3 | 54.5 | 1327 | 30.5 | 18 | 0 |
| 1 CPU, 512 MB | 8 files of 128 MiB | 3 | 11.9 | 47.9 | 179.8 | 98.4 | 512 | 10.8 | 10 | 34 |
| 1 CPU, 1 GB | 8 files of 128 MiB | 3 | 12.6 | 51.7 | 166.4 | 99.6 | 1023 | 12.2 | 9 | 21 |
| 2 CPU, 4 GB | 8 files of 128 MiB | 3 | 7.4 | 30.3 | 284.8 | 80.6 | 1280 | 17 | 14 | 39 |
| 4 CPU, 8 GB | 8 files of 128 MiB | 3 | 6.6 | 22.2 | 404.4 | 50.6 | 1289 | 69.3 | 22 | 0 |
| 8 CPU, 12 GB | 8 files of 128 MiB | 3 | 6.8 | 27.6 | 311.2 | 27.1 | 1338 | 30.2 | 17 | 0 |
| 12 CPU, 16 GB | 8 files of 128 MiB | 3 | 6.2 | 24.8 | 355.5 | 19.4 | 1331 | 31.1 | 19 | 4 |

### Several files, download

| Run | Load | Runs | Seconds | Total Mbps | Checksum | Broken | CPU % | Memory MiB | Ping p95 ms | Load CPU % | Telegram waits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 8 files of 128 MiB, cold | 3 | 60.5 | 142.1 | equal | 0 | 20.1 | 2264 | 8.6 | 4 | 15 |
| 4 CPU, 8 GB, 2 bots | 8 files of 128 MiB, cold | 3 | 40.5 | 221.4 | equal | 0 | 29.3 | 2260 | 26.5 | 5 | 0 |
| 4 CPU, 8 GB, 4 bots | 8 files of 128 MiB, cold | 3 | 27.2 | 316.9 | equal | 0 | 29.4 | 2038 | 43.8 | 7 | 0 |
| 4 CPU, 8 GB, 8 bots | 8 files of 128 MiB, cold | 3 | 28.8 | 298.6 | equal | 0 | 29.3 | 1922 | 65.3 | 6 | 0 |
| 1 CPU, 512 MB | 8 files of 128 MiB, cold | 3 | 31 | 278.3 | equal | 0 | 94 | 512 | 31.5 | 6 | 0 |
| 1 CPU, 1 GB | 8 files of 128 MiB, cold | 3 | 31.4 | 284.9 | equal | 0 | 99.9 | 909 | 64.9 | 6 | 0 |
| 2 CPU, 4 GB | 8 files of 128 MiB, cold | 3 | 24.1 | 357 | equal | 0 | 59.1 | 1395 | 52.1 | 7 | 0 |
| 4 CPU, 8 GB | 8 files of 128 MiB, cold | 3 | 22.3 | 389.5 | equal | 0 | 30 | 1746 | 74.1 | 8 | 0 |
| 8 CPU, 12 GB | 8 files of 128 MiB, cold | 3 | 33 | 263.2 | equal | 0 | 14.5 | 1925 | 98.1 | 6 | 0 |
| 12 CPU, 16 GB | 8 files of 128 MiB, cold | 3 | 30 | 291.4 | equal | 0 | 9.6 | 1926 | 97.4 | 6 | 0 |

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
| 4 CPU, 8 GB, 1 bot | cold cache | 3 | 20 | 115.9 | 153.7 | 170.8 | 0 |
| 4 CPU, 8 GB, 1 bot | warm cache | 3 | 20 | 2.3 | 3.4 | 5.8 | 0 |
| 4 CPU, 8 GB, 2 bots | cold cache | 3 | 20 | 124.2 | 163.2 | 259.1 | 0 |
| 4 CPU, 8 GB, 2 bots | warm cache | 3 | 20 | 2.2 | 3.7 | 5.2 | 0 |
| 4 CPU, 8 GB, 4 bots | cold cache | 3 | 20 | 113.5 | 132 | 145.5 | 0 |
| 4 CPU, 8 GB, 4 bots | warm cache | 3 | 20 | 2 | 3.2 | 5.2 | 0 |
| 4 CPU, 8 GB, 8 bots | cold cache | 3 | 20 | 117.8 | 181.9 | 242.1 | 0 |
| 4 CPU, 8 GB, 8 bots | warm cache | 3 | 20 | 2.4 | 4.3 | 6 | 0 |
| 1 CPU, 512 MB | cold cache | 3 | 20 | 131 | 273.4 | 364.9 | 0 |
| 1 CPU, 512 MB | warm cache | 3 | 20 | 7.2 | 8.2 | 10 | 0 |
| 1 CPU, 1 GB | cold cache | 3 | 20 | 153.1 | 392.3 | 856.9 | 0 |
| 1 CPU, 1 GB | warm cache | 3 | 20 | 4.2 | 8.9 | 12.8 | 0 |
| 2 CPU, 4 GB | cold cache | 3 | 20 | 116.7 | 445.2 | 511.6 | 0 |
| 2 CPU, 4 GB | warm cache | 3 | 20 | 2.5 | 3.7 | 5.9 | 0 |
| 4 CPU, 8 GB | cold cache | 3 | 20 | 121.2 | 271.1 | 370.9 | 0 |
| 4 CPU, 8 GB | warm cache | 3 | 20 | 2.6 | 3.7 | 6.2 | 0 |
| 8 CPU, 12 GB | cold cache | 3 | 20 | 118.5 | 258.9 | 508.5 | 0 |
| 8 CPU, 12 GB | warm cache | 3 | 20 | 2.6 | 3.9 | 6 | 0 |
| 12 CPU, 16 GB | cold cache | 3 | 20 | 121.4 | 252.7 | 556.5 | 0 |
| 12 CPU, 16 GB | warm cache | 3 | 20 | 3.1 | 7.5 | 11.5 | 0 |

### Viewers

| Run | Load | Runs | Requests | p50 ms | p95 ms | p99 ms | Stalls | Stalled s | Total Mbps | Errors | CPU % | Memory MiB | Ping p95 ms | Load CPU % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 CPU, 8 GB, 1 bot | 10 at 6 Mbps, not cached | 3 | 40 | 6.7 | 481.9 | 798.1 | 1 | 0.4 | 79.8 | 0 | 15.7 | 2469 | 4.6 | 3 |
| 4 CPU, 8 GB, 1 bot | 20 at 6 Mbps, not cached | 3 | 65 | 6.9 | 797.4 | 1018.9 | 18 | 38.7 | 133.5 | 0 | 15.3 | 1944 | 6.7 | 4 |
| 4 CPU, 8 GB, 1 bot | 40 at 6 Mbps, not cached | 3 | 86 | 12.2 | 1708.8 | 1937.1 | 43 | 378.7 | 142.8 | 0 | 17.1 | 2058 | 5.8 | 5 |
| 4 CPU, 8 GB, 1 bot | 80 at 6 Mbps, not cached | 3 | 117 | 1028.7 | 3534.3 | 3793.6 | 36 | 441.7 | 162.5 | 0 | 18.3 | 2234 | 7.1 | 4 |
| 4 CPU, 8 GB, 2 bots | 10 at 6 Mbps, not cached | 3 | 37 | 7.8 | 1699.3 | 1971.1 | 3 | 6.3 | 78.5 | 0 | 16.8 | 2488 | 6 | 2 |
| 4 CPU, 8 GB, 2 bots | 20 at 6 Mbps, not cached | 3 | 80 | 14.5 | 460.4 | 620.6 | 0 | 0 | 166.9 | 0 | 21.8 | 2035 | 7.3 | 4 |
| 4 CPU, 8 GB, 2 bots | 40 at 6 Mbps, not cached | 3 | 134 | 18.1 | 882.7 | 1031.9 | 33 | 51.7 | 272.2 | 0 | 25.9 | 2317 | 13.2 | 6 |
| 4 CPU, 8 GB, 2 bots | 80 at 6 Mbps, not cached | 3 | 185 | 49.3 | 1991.7 | 2494.9 | 84 | 561.6 | 337.6 | 0 | 27.9 | 2492 | 21.5 | 9 |
| 4 CPU, 8 GB, 4 bots | 10 at 6 Mbps, not cached | 3 | 40 | 8.7 | 207.7 | 317.9 | 0 | 0 | 87 | 0 | 16.5 | 2387 | 6.7 | 2 |
| 4 CPU, 8 GB, 4 bots | 20 at 6 Mbps, not cached | 3 | 80 | 37.1 | 345.2 | 431.9 | 0 | 0 | 170.9 | 0 | 20 | 2403 | 16 | 4 |
| 4 CPU, 8 GB, 4 bots | 40 at 6 Mbps, not cached | 3 | 160 | 66.9 | 656.6 | 784.8 | 1 | 0.7 | 330.5 | 0 | 28.6 | 2194 | 24.2 | 7 |
| 4 CPU, 8 GB, 4 bots | 80 at 6 Mbps, not cached | 3 | 240 | 85.1 | 1594.3 | 1682.2 | 78 | 313.7 | 491.6 | 0 | 28.6 | 2417 | 30.7 | 10 |
| 4 CPU, 8 GB, 8 bots | 10 at 6 Mbps, not cached | 3 | 40 | 9.2 | 211.7 | 370 | 0 | 0 | 87 | 0 | 19.6 | 2145 | 9.1 | 2 |
| 4 CPU, 8 GB, 8 bots | 20 at 6 Mbps, not cached | 3 | 80 | 41.4 | 496.1 | 562.3 | 0 | 0 | 170.6 | 0 | 18.5 | 2123 | 25.1 | 4 |
| 4 CPU, 8 GB, 8 bots | 40 at 6 Mbps, not cached | 3 | 160 | 151.3 | 774.4 | 859.3 | 3 | 1.1 | 328.3 | 0 | 27.2 | 1917 | 43.1 | 7 |
| 4 CPU, 8 GB, 8 bots | 80 at 6 Mbps, not cached | 3 | 243 | 650.1 | 1675.8 | 1756.1 | 80 | 242.4 | 493 | 0 | 29 | 2170 | 44.2 | 11 |
| 4 CPU, 8 GB, line of 100 Mbps | 5 at 6 Mbps, cached | 3 | 20 | 23.6 | 48.9 | 59.4 | 0 | 0 | 41.3 | 0 | 2.5 | 699 | 68.4 | 3 |
| 4 CPU, 8 GB, line of 100 Mbps | 10 at 6 Mbps, cached | 3 | 37 | 27.2 | 70.3 | 74.9 | 8 | 3.2 | 72.7 | 0 | 3.1 | 702 | 78.2 | 6 |
| 4 CPU, 8 GB, line of 100 Mbps | 15 at 6 Mbps, cached | 3 | 44 | 20.4 | 41.9 | 49.2 | 15 | 54.1 | 86.6 | 0 | 2.5 | 700 | 56.5 | 13 |
| 4 CPU, 8 GB, line of 100 Mbps | 20 at 6 Mbps, cached | 3 | 47 | 23.5 | 70.2 | 76.6 | 18 | 127.6 | 84.1 | 0 | 2.4 | 704 | 68.5 | 14 |
| 4 CPU, 8 GB, line of 100 Mbps | 40 at 6 Mbps, cached | 3 | 52 | 38.3 | 57.2 | 66.6 | 9 | 98.3 | 89.9 | 0 | 2.7 | 714 | 66.7 | 22 |
| 4 CPU, 8 GB, line of 500 Mbps | 40 at 6 Mbps, cached | 3 | 160 | 12.8 | 28.8 | 49.1 | 0 | 0.4 | 304.9 | 0 | 7.1 | 764 | 22.1 | 33 |
| 4 CPU, 8 GB, line of 500 Mbps | 60 at 6 Mbps, cached | 3 | 189 | 20.5 | 80.8 | 102.4 | 58 | 128.5 | 369 | 0 | 6.1 | 743 | 29.2 | 44 |
| 4 CPU, 8 GB, line of 500 Mbps | 80 at 6 Mbps, cached | 3 | 246 | 25.8 | 154.1 | 205.2 | 128 | 445.5 | 422.9 | 0 | 7.8 | 757 | 29.3 | 61 |
| 4 CPU, 8 GB, line of 500 Mbps | 100 at 6 Mbps, cached | 3 | 221 | 29.4 | 195.2 | 245.9 | 97 | 793.8 | 405 | 0 | 8.9 | 773 | 33.7 | 63 |
| 1 CPU, 512 MB | 40 at 6 Mbps, cached | 3 | 160 | 32.8 | 122.7 | 193.3 | 0 | 0 | 350.4 | 0 | 77.1 | 512 | 9.8 | 7 |
| 1 CPU, 512 MB | 80 at 6 Mbps, cached | 3 | 320 | 156 | 388.1 | 434.9 | 0 | 0.3 | 659.3 | 0 | 86.8 | 512 | 14.8 | 12 |
| 1 CPU, 512 MB | 120 at 6 Mbps, cached | 3 | 480 | 480.4 | 713.3 | 747.6 | 25 | 1.4 | 935.5 | 0 | 99.5 | 512 | 18.1 | 16 |
| 1 CPU, 512 MB | 160 at 6 Mbps, cached | 3 | 482 | 708.3 | 1044.1 | 1072.1 | 160 | 367.4 | 946.3 | 0 | 99.6 | 512 | 18.3 | 15 |
| 1 CPU, 512 MB | 200 at 6 Mbps, cached | 3 | 600 | 812.5 | 1378.6 | 1429.5 | 277 | 984.6 | 1110.5 | 0 | 99.6 | 512 | 16.1 | 19 |
| 1 CPU, 1 GB | 40 at 6 Mbps, cached | 3 | 160 | 34.6 | 156.1 | 233.9 | 0 | 0 | 351 | 0 | 95.9 | 1024 | 12.4 | 7 |
| 1 CPU, 1 GB | 80 at 6 Mbps, cached | 3 | 320 | 206.8 | 430.7 | 503.7 | 0 | 0 | 681.9 | 0 | 76.9 | 1024 | 37.2 | 12 |
| 1 CPU, 1 GB | 120 at 6 Mbps, cached | 3 | 458 | 400.3 | 575.7 | 596 | 40 | 26.8 | 931.6 | 0 | 95.8 | 1024 | 33.3 | 17 |
| 1 CPU, 1 GB | 160 at 6 Mbps, cached | 3 | 535 | 704.1 | 1138.1 | 1230.5 | 146 | 289.6 | 1039.1 | 0 | 99.3 | 1024 | 36.9 | 20 |
| 1 CPU, 1 GB | 200 at 6 Mbps, cached | 3 | 548 | 943.5 | 1396.8 | 1512.7 | 205 | 971.7 | 1036.5 | 0 | 98.9 | 1023 | 44.4 | 20 |
| 2 CPU, 4 GB | 80 at 6 Mbps, cached | 3 | 320 | 7.3 | 42.2 | 101.6 | 0 | 0 | 703.7 | 0 | 66.9 | 2491 | 5.6 | 12 |
| 2 CPU, 4 GB | 120 at 6 Mbps, cached | 3 | 480 | 19.9 | 248.1 | 303.2 | 0 | 0 | 1035.2 | 0 | 38.4 | 2503 | 11.9 | 16 |
| 2 CPU, 4 GB | 160 at 6 Mbps, cached | 3 | 640 | 78.3 | 326.5 | 431.9 | 1 | 0.1 | 1317.1 | 0 | 48.1 | 2434 | 10.2 | 19 |
| 2 CPU, 4 GB | 200 at 6 Mbps, cached | 3 | 800 | 137.1 | 576.5 | 715.3 | 0 | 0 | 1599.8 | 0 | 58.3 | 2457 | 14.1 | 22 |
| 2 CPU, 4 GB | 300 at 6 Mbps, cached | 3 | 956 | 482.4 | 1085.6 | 1218.2 | 298 | 441.7 | 1969.5 | 0 | 56 | 2489 | 16.8 | 28 |
| 4 CPU, 8 GB | 120 at 6 Mbps, cached | 3 | 480 | 10.6 | 54.7 | 84.4 | 0 | 0 | 1068.4 | 0 | 29.4 | 2852 | 8.4 | 18 |
| 4 CPU, 8 GB | 200 at 6 Mbps, cached | 3 | 800 | 108.6 | 288.9 | 308.1 | 0 | 0 | 1725 | 0 | 15.3 | 2852 | 38 | 25 |
| 4 CPU, 8 GB | 300 at 6 Mbps, cached | 3 | 1200 | 517.8 | 800.5 | 818.7 | 131 | 15.9 | 2367.4 | 0 | 29.9 | 2839 | 56.2 | 34 |
| 4 CPU, 8 GB | 400 at 6 Mbps, cached | 3 | 1201 | 949.7 | 1365.8 | 1472.5 | 601 | 1437.6 | 2252 | 0 | 28.9 | 2805 | 37.3 | 33 |
| 4 CPU, 8 GB | 600 at 6 Mbps, cached | 3 | 1215 | 2103.4 | 2845.6 | 2901.7 | 615 | 7643.2 | 1827.7 | 0 | 33.4 | 2911 | 23.9 | 31 |
| 4 CPU, 8 GB | 10 at 6 Mbps, not cached | 3 | 40 | 11 | 205.4 | 272.6 | 0 | 0 | 87.4 | 0 | 11.5 | 1953 | 10.7 | 3 |
| 4 CPU, 8 GB | 20 at 6 Mbps, not cached | 3 | 80 | 32.8 | 519.8 | 799.9 | 0 | 0.3 | 171.6 | 0 | 18.4 | 1724 | 21.4 | 3 |
| 4 CPU, 8 GB | 40 at 6 Mbps, not cached | 3 | 160 | 150.7 | 912.6 | 1297.3 | 0 | 0 | 326.5 | 0 | 28.9 | 1710 | 51 | 6 |
| 4 CPU, 8 GB | 80 at 6 Mbps, not cached | 3 | 244 | 570.8 | 1298.6 | 1536.3 | 80 | 186.4 | 496.8 | 0 | 28.1 | 1975 | 43.4 | 8 |
| 8 CPU, 12 GB | 120 at 6 Mbps, cached | 3 | 481 | 12.3 | 71.4 | 81.1 | 0 | 0 | 1063 | 0 | 15 | 3642 | 12 | 17 |
| 8 CPU, 12 GB | 200 at 6 Mbps, cached | 3 | 800 | 108.4 | 324.8 | 350.9 | 0 | 0 | 1757.8 | 0 | 7.9 | 3644 | 43.1 | 25 |
| 8 CPU, 12 GB | 300 at 6 Mbps, cached | 3 | 1194 | 487.5 | 828 | 869.3 | 100 | 49.6 | 2388.5 | 0 | 14 | 3509 | 69.1 | 33 |
| 8 CPU, 12 GB | 400 at 6 Mbps, cached | 3 | 1204 | 935.6 | 1319.8 | 1395 | 400 | 1182.1 | 2356.3 | 0 | 15.5 | 3549 | 45.4 | 32 |
| 8 CPU, 12 GB | 600 at 6 Mbps, cached | 3 | 1202 | 2100.4 | 2664.7 | 2838.3 | 602 | 7147 | 1876.3 | 0 | 15 | 3672 | 23.4 | 32 |
| 12 CPU, 16 GB | 120 at 6 Mbps, cached | 3 | 481 | 21.1 | 74.5 | 96.1 | 0 | 0 | 1066.6 | 0 | 9.9 | 3905 | 13 | 19 |
| 12 CPU, 16 GB | 200 at 6 Mbps, cached | 3 | 800 | 251.9 | 420.6 | 439.5 | 0 | 0 | 1721.4 | 0 | 5.9 | 3908 | 77.1 | 27 |
| 12 CPU, 16 GB | 300 at 6 Mbps, cached | 3 | 1010 | 734.6 | 1189.8 | 1224.3 | 268 | 397.1 | 2020.9 | 0 | 9.1 | 3886 | 56.4 | 34 |
| 12 CPU, 16 GB | 400 at 6 Mbps, cached | 3 | 1094 | 1165.5 | 1558.3 | 1642 | 476 | 1724.2 | 2124.7 | 0 | 9.1 | 3881 | 43.3 | 33 |
| 12 CPU, 16 GB | 600 at 6 Mbps, cached | 3 | 1144 | 2347.2 | 3176.6 | 3323.3 | 544 | 7075 | 1693.6 | 0 | 9.7 | 3974 | 26.7 | 30 |
| 4 CPU, 8 GB, ten minutes | 300 at 6 Mbps, cached | 3 | 32491 | 135.2 | 418.4 | 595.9 | 82 | 51.2 | 1812.2 | 0 | 29.1 | 2205 | 20 | 19 |

### Restart during uploads

| Run | Load | Runs | Ready again s | Lost | Twice | Wrong checksums | Broken | Errors |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 CPU, 512 MB, restart | 100 accepted files, 4 saved before | 1 | 7.1 | 0 | 0 | 0 | 0 | 0 |
| 1 CPU, 512 MB, restart | 100 accepted files, 10 saved before | 1 | 7.1 | 0 | 0 | 0 | 0 | 0 |
| 1 CPU, 512 MB, restart | 100 accepted files, 5 saved before | 1 | 6.3 | 0 | 0 | 0 | 0 | 0 |
| 4 CPU, 8 GB, restart | 100 accepted files, 6 saved before | 1 | 5.9 | 0 | 0 | 0 | 0 | 0 |
| 4 CPU, 8 GB, restart | 100 accepted files, 25 saved before | 1 | 6.7 | 0 | 0 | 0 | 0 | 0 |
| 4 CPU, 8 GB, restart | 100 accepted files, 24 saved before | 1 | 7.5 | 0 | 0 | 0 | 0 | 0 |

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

On 30 and 31 December 2026, with two revisions of the `dev` branch before v2.3 was released:
`93f170fb` (database, slow lines, large drives, browsing, long load and ten-minute runs) and
`ddce83e3` (server sizes, restarts and bot counts, after the slow-bot upload fix).

- **Server:** a rented cloud server with 12 virtual cores (AMD EPYC, two threads for each core), 24 GB of
  memory and a virtual disk of 500 GB. Telegram's data center (DC 5) answered a ping in 55 ms.
- **TGDrive** ran in Docker, limited to the size in the name of the run and to its own cores.
  MongoDB 8 had two other cores and 2 GB. The suite had two more cores and used `127.0.0.1`, so there
  is no internet between the people and the server. Only the size with 12 CPU shared its cores with both.
- **The drive** was empty at the start, with encryption on. It used 11 bots that also belong to a public
  demo on the same server. Nobody uploaded there at that time, as far as we know. Backups and the Main
  Bot were off.
- **Order:** every group took turns in three rounds. In the `ddce83e3` runs, the eight 128 MiB files
  ran before the single 1 GiB file, so TGDrive had already noticed any slow bot before the 1 GiB
  upload started.
- **300 viewers are close to the limit:** in three ten-minute tests, two had no stops and one had 246
  short stops. Look at the column **Runs** for every row's repeat count.
- **A distant database** and **a slow line** were made with Linux traffic control (`tc`) on the network of
  the containers.
- **The large drives** held only names and sizes, and ran without a connection to Telegram.
- **How far the runs differ:** uploads of one large file by up to 15 %, downloads by up to 27 %. With
  2 CPU, one download was half as fast as the other two. Groups of 300 people waited up to eight times
  longer in the first round than in the third. We do not know why. In the drive with 1,000,000 items, the
  slowest 5 % of 100 people waited 0.6 to 1.5 seconds.

**Known mistakes of these runs.** The results on this page come from revisions `93f170fb` and
`ddce83e3`:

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
