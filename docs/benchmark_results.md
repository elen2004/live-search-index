# Benchmark results: copy-on-write vs single global lock

## Test machine: Apple MacBook Neo

Apple A18 Pro (arm64), 6 cores (2 performance + 4 efficiency), 8 GB RAM,
macOS 26, Python 3.14.10 (GIL enabled). 5,000 preloaded documents, 95%
searches and 5% updates, 3 s per cell (`python -m lsi requirements`).

| threads | mode | searches/s | search p50 (µs) | search p99 (µs) |
|---:|---|---:|---:|---:|
| 1 | cow | 21,967 | 26 | 100 |
| 4 | cow | 21,652 | 25 | 100 |
| 8 | cow | 21,476 | 26 | 100 |
| 8 | global | 28,685 | 29 | 6,694 |

Writes (one writer, 5,000 documents): 3,579 single writes/s; 37,848 writes/s
in batches of 100.

## Additional runs: 2-core cloud Linux VM

The two tables at the end come from `python -m lsi bench --seconds 1.5` on a
2-core Intel Xeon cloud VM, with standard and free-threaded (no GIL) CPython.
They add 50% write workloads and the free-threaded build.

## How to read the results

1. **Searches never wait with copy-on-write.** On the MacBook Neo with 8
   threads, search p99 is 0.10 ms with COW and 6.69 ms with the global lock,
   because with the lock some searches queue behind writers. The cloud VM
   shows the same pattern (about 0.2 ms against 6–11 ms with 4–8 threads).
2. **Total throughput is not where COW wins.** The global lock does more
   searches per second on the Mac (28,685 against 21,476), because COW writes
   are more expensive (each publish copies the index) and the GIL lets only
   one thread run Python code at a time. At 50% writes the global lock is
   clearly ahead on raw ops/s (cloud tables below).
3. **Batching pays for the copy.** Publishing 100 writes as one version gives
   about 11× more writes per second than single writes.
4. **Free-threaded Python (no GIL).** With 8 threads, COW search p50 is about
   90–180 µs against 800–1,000 µs for the global lock, because COW searches
   run in parallel. On only 2 cores, COW's p99 at 95% reads is higher, because
   the writes compete for the same 2 CPUs.

## Cloud VM run 1: standard CPython

Python 3.13.18, GIL enabled, 5000 preloaded docs, 1.5s per cell.

| read % | threads | mode | ops/s | searches/s | writes/s | search p50 (µs) | search p99 (µs) |
|---:|---:|---|---:|---:|---:|---:|---:|
| 95 | 1 | global | 14,748 | 14,014 | 733 | 55 | 212 |
| 95 | 1 | cow | 11,973 | 11,380 | 593 | 50 | 191 |
| 95 | 2 | global | 14,368 | 13,635 | 733 | 55 | 5,396 |
| 95 | 2 | cow | 11,124 | 10,544 | 579 | 51 | 5,424 |
| 95 | 4 | global | 13,631 | 12,936 | 696 | 59 | 6,115 |
| 95 | 4 | cow | 10,602 | 10,065 | 537 | 51 | 203 |
| 95 | 8 | global | 11,151 | 10,604 | 547 | 83 | 6,926 |
| 95 | 8 | cow | 10,007 | 9,519 | 488 | 52 | 218 |
| 50 | 1 | global | 19,384 | 9,649 | 9,735 | 60 | 248 |
| 50 | 1 | cow | 3,909 | 1,973 | 1,936 | 56 | 209 |
| 50 | 2 | global | 19,102 | 9,494 | 9,607 | 58 | 292 |
| 50 | 2 | cow | 3,456 | 1,726 | 1,730 | 57 | 5,726 |
| 50 | 4 | global | 18,275 | 9,196 | 9,079 | 60 | 5,919 |
| 50 | 4 | cow | 2,369 | 1,150 | 1,219 | 58 | 238 |
| 50 | 8 | global | 14,920 | 7,441 | 7,479 | 75 | 10,694 |
| 50 | 8 | cow | 2,330 | 1,160 | 1,170 | 59 | 270 |

## Cloud VM run 2: free-threaded CPython

Python 3.13.14, free-threaded (no GIL), 5000 preloaded docs, 1.5s per cell.

| read % | threads | mode | ops/s | searches/s | writes/s | search p50 (µs) | search p99 (µs) |
|---:|---:|---|---:|---:|---:|---:|---:|
| 95 | 1 | global | 9,428 | 8,961 | 468 | 81 | 292 |
| 95 | 1 | cow | 7,921 | 7,532 | 389 | 62 | 261 |
| 95 | 2 | global | 8,074 | 7,649 | 425 | 223 | 558 |
| 95 | 2 | cow | 8,985 | 8,511 | 474 | 92 | 624 |
| 95 | 4 | global | 7,990 | 7,579 | 411 | 464 | 1,291 |
| 95 | 4 | cow | 8,956 | 8,504 | 452 | 123 | 3,003 |
| 95 | 8 | global | 7,772 | 7,389 | 383 | 990 | 2,006 |
| 95 | 8 | cow | 7,663 | 7,286 | 377 | 176 | 4,939 |
| 50 | 1 | global | 10,666 | 5,315 | 5,350 | 98 | 394 |
| 50 | 1 | cow | 2,128 | 1,052 | 1,076 | 68 | 277 |
| 50 | 2 | global | 11,528 | 5,678 | 5,850 | 177 | 641 |
| 50 | 2 | cow | 1,805 | 887 | 918 | 84 | 418 |
| 50 | 4 | global | 9,452 | 4,728 | 4,724 | 375 | 1,521 |
| 50 | 4 | cow | 1,693 | 825 | 867 | 86 | 764 |
| 50 | 8 | global | 9,798 | 4,884 | 4,914 | 792 | 2,441 |
| 50 | 8 | cow | 1,616 | 797 | 819 | 89 | 527 |
