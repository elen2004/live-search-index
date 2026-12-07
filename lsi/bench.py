"""Benchmark: copy-on-write vs. a single global lock.

Every worker thread does a mix of searches and writes (updates of documents
it owns). We report throughput and, more importantly for a read-heavy search
service, search latency (p50 / p99) while writes are happening.
"""

from __future__ import annotations

import random
import statistics
import sys
import threading
import time

from .index import make_index
from .load import make_query, make_text


def gil_status() -> str:
    check = getattr(sys, "_is_gil_enabled", None)
    if check is None:
        return "GIL enabled (Python < 3.13)"
    return "GIL enabled" if check() else "free-threaded (no GIL)"


def run_cell(mode: str, threads: int, read_ratio: float, seconds: float,
             preload: int, seed: int = 42) -> dict:
    idx = make_index(mode)
    rng = random.Random(seed)
    idx.write_batch([("add", i, make_text(rng)) for i in range(preload)])

    stop = threading.Event()
    start_barrier = threading.Barrier(threads + 1)
    searches = [0] * threads
    writes = [0] * threads
    lat: list[list[float]] = [[] for _ in range(threads)]

    def worker(t: int) -> None:
        r = random.Random(seed + t)
        my_ids = list(range(t, preload, threads)) or [preload + t]
        my_lat = lat[t]
        start_barrier.wait()
        while not stop.is_set():
            if r.random() < read_ratio:
                q = make_query(r)
                t0 = time.perf_counter()
                idx.search(q)
                my_lat.append(time.perf_counter() - t0)
                searches[t] += 1
            else:
                idx.add(r.choice(my_ids), make_text(r))
                writes[t] += 1

    ts = [threading.Thread(target=worker, args=(t,), daemon=True) for t in range(threads)]
    for th in ts:
        th.start()
    start_barrier.wait()
    t0 = time.perf_counter()
    time.sleep(seconds)
    stop.set()
    for th in ts:
        th.join()
    elapsed = time.perf_counter() - t0

    all_lat = sorted(x for l in lat for x in l)

    def pct(p: float) -> float:
        if not all_lat:
            return float("nan")
        return all_lat[min(len(all_lat) - 1, int(p * len(all_lat)))] * 1e6

    return {
        "mode": mode, "threads": threads, "read_ratio": read_ratio,
        "ops_per_s": (sum(searches) + sum(writes)) / elapsed,
        "searches_per_s": sum(searches) / elapsed,
        "writes_per_s": sum(writes) / elapsed,
        "p50_us": pct(0.50), "p99_us": pct(0.99),
        "mean_us": statistics.fmean(all_lat) * 1e6 if all_lat else float("nan"),
    }


def run(seconds: float = 2.0, threads=(1, 2, 4, 8), ratios=(0.95, 0.5),
        preload: int = 5000, out: str | None = None) -> str:
    lines = [
        f"# Benchmark results",
        "",
        f"Python {sys.version.split()[0]}, {gil_status()}, "
        f"{preload} preloaded docs, {seconds:g}s per cell.",
        "",
        "| read % | threads | mode | ops/s | searches/s | writes/s | search p50 (µs) | search p99 (µs) |",
        "|---:|---:|---|---:|---:|---:|---:|---:|",
    ]
    print("\n".join(lines), flush=True)
    for ratio in ratios:
        for n in threads:
            for mode in ("global", "cow"):
                c = run_cell(mode, n, ratio, seconds, preload)
                line = (f"| {ratio*100:.0f} | {n} | {mode} | {c['ops_per_s']:,.0f} | "
                        f"{c['searches_per_s']:,.0f} | {c['writes_per_s']:,.0f} | "
                        f"{c['p50_us']:,.0f} | {c['p99_us']:,.0f} |")
                print(line, flush=True)
                lines.append(line)
    text = "\n".join(lines) + "\n"
    if out:
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
    return text
