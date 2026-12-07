# "Learn on your own" log

**Topic: Read-Copy-Update (RCU) and safe memory reclamation, and how real
search engines (Lucene) publish new versions of an index.**

Why this topic: the course covered mutexes, condition variables and
reader–writer locking. Copy-on-write publishing, as used by RCU, was learned
outside the course, and it is the core of this project's design.

## Sources

* Paul McKenney, *What is RCU, Fundamentally?* (LWN.net, 2007)
* Linux kernel documentation: `Documentation/RCU/whatisRCU.rst`
* Lucene / Elasticsearch docs on segments, near-real-time search and "refresh"
* PEP 703, *Making the Global Interpreter Lock Optional in CPython*: which
  operations stay thread-safe without the GIL

## Log

| What I read / tried | What I learned | What changed in my design / code |
|---|---|---|
| RCU basics (McKenney) | Readers read a pointer with no lock. A writer copies the data, updates the copy, and publishes it with one atomic pointer swap. Old versions are freed only after all readers that might use them are done (a "grace period"). | I chose COW publishing instead of a reader–writer lock: `CowIndex._current` is the RCU pointer, and `self._current = View(...)` is the publish. (DESIGN §3) |
| RCU rule: read the pointer once | A reader must dereference the pointer once and work on that copy. Reading it twice can mix two versions. | `search()` and `read()` read `_current` exactly once into a local variable. |
| Memory reclamation (grace periods, hazard pointers, epochs) | In C/C++ the hard part is knowing when the old version is unused. In Python, reference counting does this: the old snapshot is freed when the last reader drops it. | No reclamation code needed. This is documented as a deliberate language advantage. (DESIGN §7) |
| Lucene segments and refresh | Lucene never edits a searchable segment. It writes new immutable segments and periodically "refreshes" to publish a new searcher, so many changes cost one publish. | Added `write_batch()`: many writes become one new snapshot with one copy. Snapshots are made immutable (`MappingProxyType` + `frozenset`), and a test proves it. |
| Failure behaviour of RCU vs in-place updates | With copy-then-publish, a writer that fails before the publish leaves no trace. In-place updates can leave half-written data. | Added the `_fault_hook` and two tests: COW stays consistent when a writer dies mid-build, and the global-lock version is corrupted. (DESIGN §6) |
| PEP 703 / free-threaded Python | Without the GIL, built-in objects use per-object locks, and loading/storing a reference stays atomic. | Confirmed the lock-free read of `_current` is still safe. CI also runs on Python 3.13t, and the benchmark compares both builds. |
