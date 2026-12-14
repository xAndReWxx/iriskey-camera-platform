# P1-T6 — SD card write speed on the Pi (2026-12-14)

Evidence type: **physical (Pi 4, real SD card)**. No camera used.

## Setup
- Card: `EZSD1`, made 10/2024, 29 GB, ~21 GB free (D15: SD card only).
- Target dir: `~/iriskey-data/sdbench` (ext4 root partition), removed after the test.
- Tools: `fio` (sequential write, `direct=1`, libaio, iodepth 4, end fsync) and `dd` (buffered, `conv=fdatasync`).
- Before/after: `throttled=0x0`, 43–48 °C.

## Results
| Test | Result |
|---|---|
| fio 1 GiB, bs 1 MiB, 3 runs | 19.8 / 18.8 / 19.0 MB/s |
| fio 1 GiB, bs 4 MiB, 3 runs | 18.9 / 18.8 / 18.9 MB/s |
| dd 1 GiB buffered + fdatasync, 3 runs | 20.2 / 21.2 / 19.9 MB/s |
| fio 4 GiB, bs 1 MiB (sustained) | 19.2 MB/s avg; 5 s windows 17.4–30.8 MB/s (fast only at the start) |
| Latency of one 1 MiB write (4 GiB run) | p50 160 ms, p99 251 ms, p99.9 354 ms, **max 517 ms** |

**Sustained write speed: ~19 MB/s.** Single writes can stall for ~0.5 s, so a writer
needs at least ~1 s of buffer in RAM.

## What this means for recording
Usable budget with ~30 % headroom: **~13 MB/s**.

| Stream | Data rate | Fits on SD? |
|---|---|---|
| Raw Y 1536×864 @ 120 fps (1.33 MB/frame) | ~159 MB/s | no (8× too much) |
| Raw Y 1536×864 @ ~78 fps (real rate today, ISSUE-015) | ~103 MB/s | no |
| Raw Y 1536×864 continuous | max ~10 fps | yes |
| Raw Y eye crop 400×300 @ 120 fps | ~14 MB/s | at the limit |
| H.264 hardware, 5–10 Mbit/s | ~0.6–1.25 MB/s | yes |
| Raw Y full rate into a RAM buffer, then written to SD | 1 GB RAM ≈ 6 s at 120 fps | yes, as a burst |

Free space: 21 GB ≈ 18 min of sustained writing at 19 MB/s.
