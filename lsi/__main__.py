"""Command line entry point.

    python -m lsi demo  [--mode cow|global|naive] [--seconds N] ...
    python -m lsi bench [--seconds N] [--out docs/benchmark_results.md]
    python -m lsi search "some words"     (tiny interactive example)
"""

from __future__ import annotations

import argparse
import sys
import time

from . import bench, requirements
from .index import MODES, make_index
from .load import Load


def cmd_demo(a: argparse.Namespace) -> int:
    # A tiny switch interval makes the interpreter switch threads very often,
    # which exposes races quickly (Python has no built-in race detector).
    sys.setswitchinterval(a.switch_interval)
    idx = make_index(a.mode)
    load = Load(idx, readers=a.readers, writers=a.writers, seed=a.seed,
                stop_on_violation=a.stop_on_violation)
    print(f"mode={a.mode}  readers={a.readers}  writers={a.writers}  "
          f"{bench.gil_status()}  switchinterval={a.switch_interval:g}s")
    print(f"{'t':>4} {'version':>8} {'docs':>6} {'search/s':>9} {'write/s':>8} {'violations':>10}")
    load.start()
    prev_s, prev_w, t0 = 0, 0, time.perf_counter()
    try:
        for tick in range(1, int(a.seconds) + 1):
            if load.stop_event.wait(1.0):
                break
            s, w = load.snapshot_counts()
            with idx.read() as v:
                ver, ndocs = v.version, len(v.docs)
            print(f"{tick:>4} {ver:>8} {ndocs:>6} {s - prev_s:>9,} {w - prev_w:>8,} "
                  f"{load.checker.count:>10}", flush=True)
            prev_s, prev_w = s, w
    except KeyboardInterrupt:
        pass
    res = load.stop()
    print(f"\n{res.searches:,} searches, {res.writes:,} writes in {res.seconds:.1f}s; "
          f"final version {res.final_version}, {res.final_docs} docs")
    if res.ok:
        print("CHECKER: all invariants held (I1-I5).")
    else:
        kinds = ", ".join(f"{k}: {n}" for k, n in sorted(res.checker.by_kind.items()))
        print(f"CHECKER: {res.checker.count} violation(s)  [{kinds}]")
        print("First example of each kind:")
        for _, v in sorted(res.checker.first_of_kind.items()):
            print("  -", v)
    if a.expect_violations:
        return 0 if res.checker.count else 1
    return 0 if res.ok else 1


def cmd_bench(a: argparse.Namespace) -> int:
    bench.run(seconds=a.seconds, threads=tuple(a.threads), ratios=tuple(a.ratios),
              preload=a.preload, out=a.out)
    return 0


def cmd_requirements(a: argparse.Namespace) -> int:
    return requirements.run(out=a.out, quick=a.quick)


def cmd_search(a: argparse.Namespace) -> int:
    idx = make_index("cow")
    samples = {
        1: "Readers and writers share the index",
        2: "Copy on write gives readers a stable snapshot",
        3: "A global lock makes readers wait for writers",
    }
    for d, t in samples.items():
        idx.add(d, t)
    print("documents:", samples)
    print(f"search({a.query!r}) ->", idx.search(a.query))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m lsi", description="Live Search Index")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("demo", help="run under load with the invariant checker")
    d.add_argument("--mode", choices=sorted(MODES), default="cow")
    d.add_argument("--seconds", type=float, default=10)
    d.add_argument("--readers", type=int, default=6)
    d.add_argument("--writers", type=int, default=2)
    d.add_argument("--seed", type=int, default=1)
    d.add_argument("--switch-interval", type=float, default=1e-6)
    d.add_argument("--stop-on-violation", action="store_true")
    d.add_argument("--expect-violations", action="store_true",
                   help="exit 0 when violations ARE found (for CI on naive mode)")
    d.set_defaults(func=cmd_demo)

    b = sub.add_parser("bench", help="copy-on-write vs single global lock")
    b.add_argument("--seconds", type=float, default=2.0, help="per cell")
    b.add_argument("--threads", type=int, nargs="+", default=[1, 2, 4, 8])
    b.add_argument("--ratios", type=float, nargs="+", default=[0.95, 0.5])
    b.add_argument("--preload", type=int, default=5000)
    b.add_argument("--out", default=None)
    b.set_defaults(func=cmd_bench)

    q = sub.add_parser("requirements", help="measure all requirements, write REQUIREMENTS.md")
    q.add_argument("--out", default="REQUIREMENTS.md")
    q.add_argument("--quick", action="store_true")
    q.set_defaults(func=cmd_requirements)

    s = sub.add_parser("search", help="tiny example")
    s.add_argument("query")
    s.set_defaults(func=cmd_search)

    a = p.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
