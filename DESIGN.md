# Design document — Live Search Index (Project 7)

A small, in-process version of Lucene / Elasticsearch: documents are added,
updated and deleted **while** many threads search them. The classic problem
inside is **readers–writers**, solved with **copy-on-write (COW) snapshots**.

---

## 1. System diagram

```mermaid
flowchart LR
    subgraph Clients["Threads (load generator / users)"]
        R1["Reader threads<br/>search(q), read()"]
        W1["Writer threads<br/>add(id,text), delete(id)"]
    end

    subgraph Index["CowIndex (lsi/index.py)"]
        WL["_wlock<br/>(threading.Lock)<br/>THE ONLY LOCK"]
        CUR(["_current<br/>reference to the<br/>published snapshot"])
        S1["Snapshot v(n)<br/>immutable:<br/>docs: id → frozenset(terms)<br/>postings: term → frozenset(ids)"]
        S2["Snapshot v(n+1)<br/>being built privately<br/>by the writer"]
    end

    CHK["Invariant checker<br/>(lsi/checker.py)<br/>I1–I5"]

    R1 -- "1 atomic reference read<br/>(no lock)" --> CUR
    CUR --> S1
    W1 -- "acquire" --> WL
    WL -. "copy v(n) shallowly,<br/>apply changes" .-> S2
    S2 -- "publish: _current = v(n+1)<br/>(1 atomic reference write)" --> CUR
    R1 -- "every k-th read:<br/>check the view" --> CHK
```

The diagram is in Mermaid, which GitHub renders directly. To print it, open
this file on GitHub and print the page.

**Interfaces** (identical for all three modes, so the load generator,
checker and benchmark run unchanged against each one):

| Call | Meaning | Blocks? (COW) |
|---|---|---|
| `add(id, text)` | insert or replace a document | waits for `_wlock` |
| `delete(id)` | remove a document | waits for `_wlock` |
| `write_batch(ops)` | several writes published as one version | waits for `_wlock` |
| `search(q)` | ids containing **all** words of `q` | never |
| `read()` | context manager → one consistent `View` | never |

---

## 2. Every piece of shared data and what protects it

| Shared data | Read by | Written by | Protected by |
|---|---|---|---|
| `CowIndex._current` (reference to the current snapshot) | all readers, writers | writers only | Writes happen only while holding `_wlock`. Reads take no lock; reading/writing one object reference is atomic in CPython, including free-threaded builds. |
| Snapshot contents (`docs`, `postings`, the frozensets inside) | readers holding that snapshot | **nobody** after publication | **Immutability**: `MappingProxyType` (read-only view) over dicts of `frozenset`s. The writer builds the new dicts privately and never touches them again after publishing. |
| The writer's new dicts while building | only that writer | only that writer | **Thread confinement**: not reachable by any other thread until published. |
| Posting sets shared between v(n) and v(n+1) (structural sharing) | readers of both versions | nobody | Immutable `frozenset`s, so sharing is safe. |
| `Checker` violation list and counters | main thread | reader threads | `Checker._lock` (a leaf lock, see §5). |
| Load-generator counters, writer models | main thread after `join()` | each owning thread only | One slot per thread (single writer per slot); read after `join()`. |

---

## 3. Synchronization choice and the rejected alternatives

**Chosen: copy-on-write snapshots + one writer mutex.**

* A reader does `snap = self._current` once and then works on `snap`.
  Everything it can see belongs to one published version, so it **cannot see
  a half-applied write**. It takes no lock and can never be blocked.
* A writer takes `_wlock`, makes a shallow copy of the current dicts, replaces
  only the posting sets it touches with new frozensets, and publishes with a
  single reference assignment: the **linearization point** of the write.
* Old snapshots are freed by Python's reference counting once the last reader
  drops them, so no extra reclamation scheme is needed (see §7).

**Rejected alternative 1 — reader–writer lock (`RWLock`).**
Python's standard library has no RW lock, so we would have to write one with a
`Condition`. That brings exactly the problems the course warns about: choosing
between reader preference (writers can starve) and writer preference (readers
stall behind every write); readers still contend on the lock's internal mutex;
and a long search would block all writers. COW gives readers *zero* waiting
and a consistent snapshot for free. The price is paid by writers: they copy.
A search service is overwhelmingly read-heavy, so this is the right trade.

**Rejected alternative 2 — a single global lock** (implemented as
`GlobalLockIndex` for the benchmark). It is correct, but every search waits for
every write and for every other search. It also has a worse failure mode: a
writer that dies mid-update leaves a half-applied change in place (see §6 and
`test_writer_dying_mid_update_corrupts_global_lock_version`).

**Cost of COW, honestly:** each publish copies the `docs` dict (O(#docs)) and
the `postings` dict (O(#terms)), plus every touched posting set. Very common
terms and the `#start`/`#end` markers contain every document, so a write is
O(#docs). Mitigations: `write_batch()` publishes many writes as one version
(one copy for the whole batch); persistent data structures (HAMTs) would make
each write O(log n). The benchmark (§8) shows the trade-off in numbers.

---

## 4. Why there are no data races (by design)

1. Readers only touch objects that are immutable after publication.
2. The only mutable shared variable, `_current`, is written only under
   `_wlock`, so writers never interleave. Readers read it with one atomic
   load.
3. A writer's in-progress data is confined to that writer until the single
   publishing assignment.

So no two threads ever write the same object, and no thread reads an object
that another thread may still be writing.

## 5. Why it cannot deadlock (by design)

* The index has **exactly one lock** (`_wlock`). A deadlock needs a cycle of at
  least two locks, or a thread re-acquiring a non-reentrant lock. Neither can
  happen: the code inside `_wlock` calls no other locking code and never calls
  back into the index.
* Readers take no lock at all, so they cannot participate in a cycle.
* The checker's `_lock` is a **leaf lock**: held only for a few list
  operations, never while holding or acquiring any other lock.
* `with` releases the lock even when an exception is raised, so a dying writer
  does not leave the lock held (tested).

## 6. "What happens if a thread dies at line X?"

| Where the thread dies | Effect |
|---|---|
| Reader, anywhere | Nothing. It held no lock and changed nothing. |
| Writer, **before** `self._current = ...` (while building) | `with _wlock` releases the lock; the half-built dicts are garbage; `_current` still points to the old, complete snapshot. **No partial update is ever visible.** Tested in `test_writer_dying_mid_update_leaves_cow_consistent` via `_fault_hook`. |
| Writer, **after** the assignment | The write is fully committed; only the `with` exit remains, which releases the lock. |
| Writer in `GlobalLockIndex` mid-update | Lock released, but the index is left **inconsistent** (in-place mutation). This is one more reason we rejected it. |
| Writer in the load generator | Its exception is caught, recorded as a checker violation, so the demo shows it instead of silently losing a writer. |

## 7. Memory reclamation (a classic follow-up question)

In C++ or Rust, the hard part of COW/RCU is knowing when an old snapshot can
be freed while a reader might still use it (hazard pointers, epoch-based
reclamation, `Arc`). In Python, each reader's local variable holds a
reference, and the snapshot is freed automatically when the last reference
disappears. Reference counting is thread-safe in CPython, including
free-threaded builds.

## 8. Benchmark (COW vs single global lock)

`python -m lsi bench`; results in [`docs/benchmark_results.md`](docs/benchmark_results.md).

What we measure: throughput, plus **search latency p50/p99 while writes
are happening**, at 95% and 50% reads, with 1–8 threads.

How to read the results (details and numbers in the results file):
* **Searches never wait in COW.** On the test machine (MacBook Neo, 8 threads),
  search p99 is 0.10 ms with COW and 6.69 ms with the global lock: 67× lower
  (see REQUIREMENTS.md, NFR3).
  On free-threaded Python, COW's typical (p50) search latency is several times
  lower than the global lock's, because searches run in parallel.
* **Writes pay for it.** COW writes are much slower because of the copy (§3).
  At 50% writes, the global lock wins on raw throughput. That is the expected
  price of the design, and the reason COW suits read-heavy workloads.
* **The GIL:** on standard CPython only one thread runs Python code at a time,
  so neither version can scale throughput with cores. Free-threaded builds
  (`python3.13t` / `python3.14t`) remove that limit for COW reads; the global
  lock still serializes everything.

## 9. Invariants and the checker

| # | Invariant | How it is checked |
|---|---|---|
| I1 | **Atomic visibility**: a document is fully visible or not at all | Each document carries two hidden marker terms. In any consistent view, `postings[#start] == postings[#end] == set(docs)`. |
| I2 | **Index consistency**: `t ∈ docs[d] ⇔ d ∈ postings[t]` | Full scan on sampled reads and at the end. |
| I3 | **Search correctness** | `search(q)` compared with a brute-force scan of the same view. |
| I4 | **Monotonic versions** per reader | Each reader remembers the last version it saw. |
| I5 | **No lost updates** | Writers own disjoint id ranges and keep private models; the final index must equal the union of the models. |
| — | No reader/writer crashes | Exceptions in threads are recorded as violations. |

**Python has no race detector like Go's `-race`.** We make races show up by
(1) setting `sys.setswitchinterval(1e-6)` so the interpreter switches threads
constantly, (2) running many readers and writers at once, and (3) running CI on
a free-threaded build too, where threads run truly in parallel.

## 10. Naive mode

`NaiveIndex` mutates the shared dicts in place with no lock, and its readers
read the live dicts. Running the demo with `--mode naive` shows, within about a
second:
* **I1 torn views:** a document appears under `#start` but not `#end`.
* **I3 wrong search results.**
* **I2 inconsistencies.**
* **I5 lost updates:** `postings[t] = postings.get(t) | {id}` is a
  read-modify-write, so two writers overwrite each other.

## 11. Limitations / future work

* Writes cost O(#docs) per publish. Fixes: batching (implemented), persistent
  hash-array-mapped tries.
* AND queries only; no ranking (TF-IDF/BM25), phrases or persistence.
* Single process by design (course requirement).
