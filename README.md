# Live Search Index

A tiny in-process search engine (think Lucene / Elasticsearch) where documents
are added, updated and deleted **while** many threads search them.
Concurrency design: **copy-on-write snapshots**. Readers never lock or wait,
and a single writer mutex serializes writers.

Course: *Modélisation, conception, Développement collaboratif*, Master 1 (IMA-5), Project 7.

* Design, diagram, shared-data table, deadlock and failure analysis: [DESIGN.md](DESIGN.md)
* Benchmark results: [docs/benchmark_results.md](docs/benchmark_results.md)
* Functional and non-functional requirements with measured numbers: [REQUIREMENTS.md](REQUIREMENTS.md)
* "Learn on your own" log: [LEARN_ON_YOUR_OWN.md](LEARN_ON_YOUR_OWN.md)

## Quick start (under 5 minutes)

Requirements: Python 3.12 or newer, and `git`. There are no runtime
dependencies; `pytest` is only needed for the tests.

```bash
git clone https://github.com/elen2004/live-search-index
cd live-search-index
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows (PowerShell):
#   .venv\Scripts\Activate.ps1
pip install pytest

python -m lsi search "readers writers"      # 1. tiny example: prints [1, 3]
python -m lsi demo --seconds 10             # 2. live demo under load, checker passes
python -m lsi demo --mode naive --seconds 5 # 3. broken version, checker catches it
python -m pytest -v                         # 4. full test suite
```

## Commands

| Command | What it does |
|---|---|
| `python -m lsi demo --mode cow` | Readers and writers hammer the index; prints version, docs, searches/s, writes/s, violations every second. Exits 1 if any invariant breaks. |
| `python -m lsi demo --mode naive` | Same load against the unsynchronized version. The checker reports torn views, wrong results and lost updates. |
| `python -m lsi demo --mode global` | Same load against the single-global-lock version (correct, but serial). |
| `python -m lsi bench` | COW vs global lock: throughput and search p50/p99 at 95% / 50% reads, 1–8 threads. Add `--out docs/benchmark_results.md` to save. |
| `python -m lsi requirements` | Checks every functional requirement and measures every non-functional one on this machine (about 1–2 minutes); writes `REQUIREMENTS.md` with the machine description. |
| `python -m pytest -v` | Unit tests, invariants under load, naive mode is caught, thread-death tests. |

Useful flags for `demo`: `--readers 6 --writers 2 --seconds 300` (a long demo
that you stop with Ctrl-C), `--stop-on-violation`, `--switch-interval 1e-6`.

### Free-threaded Python (optional, recommended for the benchmark)

Python 3.13t/3.14t runs threads truly in parallel (no GIL). Install it from
python.org (choose "free-threaded" in the installer) or with
`uv python install 3.14t`, then run the same commands with that interpreter.
The demo prints whether the GIL is enabled.

## API

```python
from lsi import make_index

idx = make_index("cow")           # or "global", "naive"
idx.add(1, "the quick brown fox") # insert or replace
idx.delete(1)
idx.search("quick fox")           # -> sorted list of ids (AND query)
with idx.read() as view:          # one consistent snapshot for multi-step reads
    view.version, view.docs, view.postings
idx.write_batch([("add", 2, "a b"), ("delete", 3, "")])  # one new version
```

## Repository layout

```
lsi/
  requirements.py  measures all requirements -> REQUIREMENTS.md
  text.py      tokenizer + hidden #start/#end marker terms
  index.py     CowIndex (design), GlobalLockIndex (baseline), NaiveIndex (bug)
  checker.py   invariants I1–I5
  load.py      load generator: writer and reader threads
  bench.py     benchmark COW vs global lock
  __main__.py  CLI: demo / bench / search
tests/         pytest suite (run in CI)
docs/          benchmark results
.github/workflows/ci.yml
```

## Demo walkthrough (5 minutes)

1. `python -m lsi demo --seconds 120` and talk over it: the version grows,
   docs change, about 0 violations. Point at the diagram in DESIGN.md.
2. Ctrl-C. `python -m lsi demo --mode naive --seconds 5`: violations appear
   in the first second. Read one example of each kind out loud (I1 torn view,
   I3 wrong result, I5 lost update).
3. Show `docs/benchmark_results.md`: flat search p99 with COW, the price paid
   on writes.
4. Show the green CI run.

## Author

Elen Janoyan (solo project). Code, design, diagram, benchmark, CI and
documentation by the author.


