"""Measure every functional and non-functional requirement on THIS machine
and write the results to REQUIREMENTS.md.

    python -m lsi requirements            (about 2 minutes)
    python -m lsi requirements --quick    (about 30 seconds, rougher numbers)
"""

from __future__ import annotations

import os
import platform
import random
import subprocess
import sys
import threading
import time
import tracemalloc
import weakref
from dataclasses import dataclass

from . import bench
from .index import make_index
from .load import Load, make_text

PRELOAD = 5000  # documents in the index for the performance measurements


# --------------------------------------------------------------------------
# Machine description
# --------------------------------------------------------------------------

def _sysctl(name: str) -> str:
    try:
        return subprocess.run(["sysctl", "-n", name], capture_output=True,
                              text=True, timeout=5).stdout.strip()
    except Exception:
        return ""


def machine_info() -> dict:
    info = {
        "processor": platform.processor() or "unknown",
        "cores": str(os.cpu_count() or "?"),
        "arch": platform.machine(),
        "ram": "unknown",
        "os": f"{platform.system()} {platform.release()}",
        "python": f"Python {platform.python_version()} ({bench.gil_status()})",
    }
    if sys.platform == "darwin":
        brand = _sysctl("machdep.cpu.brand_string")
        if brand:
            info["processor"] = brand
        p, e = _sysctl("hw.perflevel0.physicalcpu"), _sysctl("hw.perflevel1.physicalcpu")
        if p and e:
            info["cores"] = f"{int(p) + int(e)} ({p} performance + {e} efficiency)"
        mem = _sysctl("hw.memsize")
        if mem.isdigit():
            info["ram"] = f"{int(mem) / 2**30:.0f} GB"
        mac = platform.mac_ver()[0]
        if mac:
            info["os"] = f"macOS {mac}"
    elif sys.platform.startswith("linux"):
        try:
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if line.startswith("model name"):
                        info["processor"] = line.split(":", 1)[1].strip()
                        break
            with open("/proc/meminfo") as f:
                kb = int(f.readline().split()[1])
                info["ram"] = f"{kb / 2**20:.0f} GB"
        except Exception:
            pass
    elif sys.platform == "win32":
        info["processor"] = platform.processor() or os.environ.get("PROCESSOR_IDENTIFIER", "unknown")
    return info


# --------------------------------------------------------------------------
# Functional requirements: each check returns (passed, evidence)
# --------------------------------------------------------------------------

def fr_add_and_search():
    idx = make_index("cow")
    idx.add(1, "The quick brown fox")
    idx.add(2, "the lazy dog")
    ok = idx.search("quick") == [1] and idx.search("the") == [1, 2]
    return ok, 'add 2 docs; search("quick") -> [1], search("the") -> [1, 2]'


def fr_and_query():
    idx = make_index("cow")
    idx.add(1, "red apple"); idx.add(2, "green apple"); idx.add(3, "RED car")
    ok = idx.search("red apple") == [1] and idx.search("Red") == [1, 3]
    return ok, 'search("red apple") -> [1]; search("Red") -> [1, 3] (case-insensitive)'


def fr_update():
    idx = make_index("cow")
    idx.add(1, "old text"); idx.add(1, "new text")
    ok = idx.search("old") == [] and idx.search("new") == [1]
    return ok, 'add(1,"old text") then add(1,"new text"): "old" -> [], "new" -> [1]'


def fr_delete():
    idx = make_index("cow")
    idx.add(1, "hello"); idx.delete(1); idx.delete(42)
    ok = idx.search("hello") == []
    return ok, "deleted doc is not returned; deleting a missing id is a no-op"


def fr_snapshot():
    idx = make_index("cow")
    idx.add(1, "apple")
    with idx.read() as old:
        idx.add(2, "apple"); idx.delete(1)
        ok = sorted(old.docs) == [1]
    ok = ok and idx.search("apple") == [2]
    return ok, "a reader's snapshot did not change while 2 writes happened"


def fr_batch():
    idx = make_index("cow")
    idx.write_batch([("add", 1, "a"), ("add", 2, "b"), ("delete", 1, "")])
    ok = idx.version == 1 and idx.search("b") == [2]
    return ok, "3 writes in one batch -> exactly 1 new version"


def fr_crash():
    idx = make_index("cow")
    idx.add(1, "alpha")
    before = idx.version

    def boom():
        raise RuntimeError("killed")

    idx._fault_hook = boom
    try:
        idx.add(1, "gamma")
    except RuntimeError:
        pass
    idx._fault_hook = None
    t = threading.Thread(target=idx.add, args=(2, "beta"))
    t.start(); t.join(2)
    ok = (idx.search("alpha") == [1] and idx.search("gamma") == []
          and not t.is_alive() and idx.search("beta") == [2] and idx.version == before + 1)
    return ok, "writer killed mid-update: nothing published, lock released, next writer works"


# --------------------------------------------------------------------------
# Non-functional measurements
# --------------------------------------------------------------------------

@dataclass
class NFR:
    id: str
    category: str
    text: str
    target: str
    measured: str
    passed: bool
    how: str


def measure_write_rates(seconds: float) -> tuple[float, float]:
    """writes/s for single writes vs. batches of 100 (one writer, PRELOAD docs)."""
    rng = random.Random(3)
    idx = make_index("cow")
    idx.write_batch([("add", i, make_text(rng)) for i in range(PRELOAD)])
    n, t0 = 0, time.perf_counter()
    while time.perf_counter() - t0 < seconds:
        idx.add(rng.randrange(PRELOAD), make_text(rng)); n += 1
    single = n / (time.perf_counter() - t0)
    n, t0 = 0, time.perf_counter()
    while time.perf_counter() - t0 < seconds:
        idx.write_batch([("add", rng.randrange(PRELOAD), make_text(rng)) for _ in range(100)])
        n += 100
    batched = n / (time.perf_counter() - t0)
    return single, batched


def measure_stress(seconds: float) -> tuple[int, int, int]:
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        res = Load(make_index("cow"), readers=6, writers=2).run(seconds)
    finally:
        sys.setswitchinterval(old)
    return res.checker.count, res.searches, res.writes


def measure_naive_detection(limit: float = 10.0) -> float | None:
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        load = Load(make_index("naive"), readers=6, writers=2)
        load.start()
        t0 = time.perf_counter()
        found = None
        while time.perf_counter() - t0 < limit:
            if load.checker.count:
                found = time.perf_counter() - t0
                break
            time.sleep(0.001)
        load.stop()
        return found
    finally:
        sys.setswitchinterval(old)


def measure_memory_per_doc() -> float:
    rng = random.Random(5)
    texts = [make_text(rng) for _ in range(PRELOAD)]
    tracemalloc.start()
    base = tracemalloc.get_traced_memory()[0]
    idx = make_index("cow")
    idx.write_batch([("add", i, t) for i, t in enumerate(texts)])
    used = tracemalloc.get_traced_memory()[0] - base
    tracemalloc.stop()
    del idx
    return used / PRELOAD


def measure_live_snapshots(seconds: float, readers: int = 6) -> tuple[int, int]:
    """Max number of snapshot versions alive at once, and versions published."""
    idx = make_index("cow")
    live = weakref.WeakSet()
    idx._track = live
    rng = random.Random(9)
    idx.write_batch([("add", i, make_text(rng)) for i in range(1000)])
    load = Load(idx, readers=readers, writers=2)
    load.start()
    peak, t0 = 0, time.perf_counter()
    while time.perf_counter() - t0 < seconds:
        peak = max(peak, len(live))
        time.sleep(0.002)
    res = load.stop()
    return peak, res.final_version


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def _fmt(x: float) -> str:
    return f"{x:,.0f}"


def run(out: str = "REQUIREMENTS.md", quick: bool = False) -> int:
    cell = 1.0 if quick else 3.0
    stress = 8.0 if quick else 30.0
    mem_secs = 3.0 if quick else 10.0

    info = machine_info()
    print("Machine:", info["processor"], "|", info["cores"], "cores |", info["arch"],
          "|", info["ram"], "|", info["python"], flush=True)

    # ---- functional --------------------------------------------------------
    print("\nFunctional requirements ...", flush=True)
    frs = [
        ("FR1", "Add a document by id; search returns the ids of documents containing the word.", fr_add_and_search),
        ("FR2", "A search with several words returns only documents containing all of them (AND), case-insensitive.", fr_and_query),
        ("FR3", "Adding a document with an existing id replaces its old text.", fr_update),
        ("FR4", "A deleted document is never returned again.", fr_delete),
        ("FR5", "A reader works on one consistent snapshot that does not change while it reads.", fr_snapshot),
        ("FR6", "Several writes can be published together as one new version (batch).", fr_batch),
        ("FR7", "If a writer dies in the middle of an update, nothing of that update becomes visible and other writers continue.", fr_crash),
    ]
    fr_rows = []
    for fid, text, fn in frs:
        ok, ev = fn()
        fr_rows.append((fid, text, ok, ev))
        print(f"  {fid}: {'PASS' if ok else 'FAIL'}", flush=True)

    # ---- performance & scalability (benchmark cells) -----------------------
    print("\nPerformance (benchmark cells, 95% searches / 5% writes) ...", flush=True)
    c1 = bench.run_cell("cow", 1, 0.95, cell, PRELOAD)
    c4 = bench.run_cell("cow", 4, 0.95, cell, PRELOAD)
    c8 = bench.run_cell("cow", 8, 0.95, cell, PRELOAD)
    g8 = bench.run_cell("global", 8, 0.95, cell, PRELOAD)
    for c in (c1, c4, c8, g8):
        print(f"  {c['mode']:6} {c['threads']} threads: {_fmt(c['searches_per_s'])} searches/s, "
              f"p50 {c['p50_us']:.0f} µs, p99 {c['p99_us']:.0f} µs", flush=True)

    print("Write throughput ...", flush=True)
    single, batched = measure_write_rates(1.0 if quick else 3.0)
    print(f"  single writes: {_fmt(single)}/s, batches of 100: {_fmt(batched)}/s", flush=True)

    print(f"Correctness stress test ({stress:g} s, 6 readers + 2 writers) ...", flush=True)
    violations, s_searches, s_writes = measure_stress(stress)
    print(f"  {violations} violations in {_fmt(s_searches)} searches / {_fmt(s_writes)} writes", flush=True)

    print("Naive-mode detection ...", flush=True)
    detect = measure_naive_detection()
    print(f"  first violation after {detect * 1000:.2f} ms" if detect is not None else "  NOT detected", flush=True)

    print("Memory ...", flush=True)
    per_doc = measure_memory_per_doc()
    peak_live, versions = measure_live_snapshots(mem_secs)
    print(f"  {per_doc:,.0f} bytes per document; at most {peak_live} snapshot versions alive "
          f"while {versions:,} were published", flush=True)

    ratio = g8["p99_us"] / c8["p99_us"] if c8["p99_us"] else float("inf")
    scale = c8["searches_per_s"] / c1["searches_per_s"] if c1["searches_per_s"] else 0.0
    batch_gain = batched / single if single else 0.0

    nfrs = [
        NFR("NFR1", "Performance", "Search throughput with 4 threads while writes happen (95% searches, 5,000 documents).",
            "≥ 5,000 searches/s", f"{_fmt(c4['searches_per_s'])} searches/s",
            c4["searches_per_s"] >= 5000, "`lsi.bench.run_cell('cow', 4, 0.95)`"),
        NFR("NFR2", "Performance (latency)", "99% of searches finish quickly even while writers are active (8 threads).",
            "p99 ≤ 2 ms", f"p99 = {c8['p99_us'] / 1000:.2f} ms (p50 = {c8['p50_us'] / 1000:.2f} ms)",
            c8["p99_us"] <= 2000, "latency of every search measured with `time.perf_counter()`"),
        NFR("NFR3", "Performance (readers never wait)", "Search p99 with copy-on-write is much lower than with one global lock (8 threads).",
            "≥ 3× lower", f"{ratio:.1f}× lower ({c8['p99_us'] / 1000:.2f} ms vs {g8['p99_us'] / 1000:.2f} ms)",
            ratio >= 3, "same workload run against `GlobalLockIndex`"),
        NFR("NFR4", "Performance (writes)", "Single-document writes with 5,000 documents in the index (one writer).",
            "≥ 300 writes/s", f"{_fmt(single)} writes/s", single >= 300,
            "each write copies the snapshot (cost of copy-on-write)"),
        NFR("NFR5", "Performance (batching)", "Batching 100 writes into one version is much faster per write than single writes.",
            "≥ 5× more writes/s", f"{batch_gain:.0f}× ({_fmt(batched)} writes/s)", batch_gain >= 5,
            "`write_batch()` with 100 operations"),
        NFR("NFR6", "Scalability", "Search throughput does not collapse when going from 1 to 8 threads.",
            "8 threads ≥ 0.7× of 1 thread", f"{scale:.2f}× ({_fmt(c1['searches_per_s'])} → {_fmt(c8['searches_per_s'])} searches/s)",
            scale >= 0.7, "standard Python has a GIL: only one thread runs Python code at a time, "
                          "so the goal is no slowdown, not speed-up"),
        NFR("NFR7", "Reliability (correctness)", f"No invariant violation under heavy concurrent load ({stress:g} s, 6 readers + 2 writers, thread switch every 1 µs).",
            "0 violations", f"{violations} violations in {_fmt(s_searches)} searches and {_fmt(s_writes)} writes",
            violations == 0, "invariant checker I1–I5"),
        NFR("NFR8", "Reliability (bug detection)", "The checker detects the unsynchronized (naive) version quickly.",
            "≤ 1 s", (f"{detect * 1000:.2f} ms" if detect >= 0.00001 else "< 0.01 ms") if detect is not None else "not detected in 10 s",
            detect is not None and detect <= 1.0, "time until the first violation in naive mode"),
        NFR("NFR9", "Memory (size)", "Memory used by the index per document (5,000 documents of 5–15 words).",
            "≤ 2 KB per document", f"{per_doc / 1024:.2f} KB per document", per_doc <= 2048,
            "`tracemalloc` before/after building the index"),
        NFR("NFR10", "Memory (old versions freed)", "Old snapshot versions are freed; only the ones still being read stay in memory (6 readers).",
            "≤ 8 versions alive (readers + 2)", f"max {peak_live} alive while {versions:,} were published",
            peak_live <= 8, "every published snapshot tracked with a `weakref.WeakSet`"),
    ]

    # ---- write the report ------------------------------------------------
    L = []
    L.append("# Requirements: Live Search Index\n")
    L.append("Generated by `python -m lsi requirements`"
             + (" --quick" if quick else "") + f" on {time.strftime('%Y-%m-%d %H:%M')}.\n")
    L.append("## Tested on\n")
    L.append("| | |\n|---|---|")
    L.append(f"| Processor | {info['processor']} |")
    L.append(f"| Cores | {info['cores']} |")
    L.append(f"| Architecture | {info['arch']} |")
    L.append(f"| RAM | {info['ram']} |")
    L.append(f"| OS | {info['os']} |")
    L.append(f"| Runtime | {info['python']} |\n")

    L.append("## Functional requirements (what the system does)\n")
    L.append("| ID | Requirement | Result | Evidence |\n|---|---|---|---|")
    for fid, text, ok, ev in fr_rows:
        L.append(f"| {fid} | {text} | {'✅ PASS' if ok else '❌ FAIL'} | {ev} |")
    L.append("| FR8 | A search never sees a half-written document (all-or-nothing visibility). | "
             f"{'✅ PASS' if violations == 0 else '❌ FAIL'} | invariant I1 checked during the stress test (NFR7) |")
    L.append("")

    L.append("## Non-functional requirements (how well it does it)\n")
    L.append("| ID | Category | Requirement | Target | Measured | Result |\n|---|---|---|---|---|---|")
    for n in nfrs:
        L.append(f"| {n.id} | {n.category} | {n.text} | {n.target} | {n.measured} | {'✅ PASS' if n.passed else '❌ FAIL'} |")
    L.append("")
    L.append("## How each number was measured\n")
    for n in nfrs:
        L.append(f"* **{n.id}:** {n.how}.")
    L.append("* Performance cells run for "
             f"{cell:g} s each with {PRELOAD:,} preloaded documents; every thread does 95% searches "
             "and 5% updates. Full tables: `python -m lsi bench` and `docs/benchmark_results.md`.")
    L.append("")
    L.append("Re-run everything with `python -m lsi requirements`. Numbers vary a little "
             "between runs and machines.\n")

    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    n_fail = sum(not ok for _, _, ok, _ in fr_rows) + sum(not n.passed for n in nfrs) + (violations != 0)
    print(f"\nWrote {out}: {len(fr_rows) + 1} functional and {len(nfrs)} non-functional requirements, "
          f"{n_fail} not met.")
    return 0
