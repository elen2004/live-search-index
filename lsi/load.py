"""Load generator: writer threads change documents while reader threads
search and run the invariant checker on what they see.

Each writer owns a disjoint id range (writer w uses ids w*1_000_000 + n) and
keeps a private model of what it wrote. That makes the expected final state
well defined (invariant I5) without any extra synchronization.
"""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, field

from .checker import Checker

VOCAB_SIZE = 500
VOCAB = [f"w{i}" for i in range(VOCAB_SIZE)]
# Zipf-like weights: a few very common words, a long tail of rare ones.
WEIGHTS = [1.0 / (i + 1) for i in range(VOCAB_SIZE)]


def make_text(rng: random.Random, lo: int = 5, hi: int = 15) -> str:
    return " ".join(rng.choices(VOCAB, WEIGHTS, k=rng.randint(lo, hi)))


def make_query(rng: random.Random) -> str:
    return " ".join(rng.choices(VOCAB[:60], WEIGHTS[:60], k=rng.randint(1, 3)))


@dataclass
class LoadResult:
    mode: str
    seconds: float
    searches: int
    writes: int
    final_version: int
    final_docs: int
    checker: Checker
    expected: dict[int, str] = field(repr=False, default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.checker.count == 0


class Load:
    """Runs readers and writers against `idx` until stop() or the deadline."""

    def __init__(self, idx, readers: int = 4, writers: int = 2,
                 max_docs_per_writer: int = 2000, check_every: int = 5,
                 full_check_every: int = 200, seed: int = 1,
                 stop_on_violation: bool = False) -> None:
        self.idx = idx
        self.n_readers = readers
        self.n_writers = writers
        self.max_docs = max_docs_per_writer
        self.check_every = check_every
        self.full_check_every = full_check_every
        self.seed = seed
        self.stop_on_violation = stop_on_violation
        self.checker = Checker()
        self.stop_event = threading.Event()
        # One slot per thread; only the owning thread writes its slot.
        self.search_counts = [0] * readers
        self.write_counts = [0] * writers
        self.models: list[dict[int, str]] = [{} for _ in range(writers)]
        self._threads: list[threading.Thread] = []
        self._errors: list[BaseException] = []

    # ---- thread bodies ----------------------------------------------------
    def _writer(self, w: int) -> None:
        rng = random.Random(self.seed * 1000 + w)
        model = self.models[w]
        next_id = w * 1_000_000
        try:
            while not self.stop_event.is_set():
                r = rng.random()
                if (r < 0.6 and len(model) < self.max_docs) or not model:
                    doc_id, next_id = next_id, next_id + 1
                    text = make_text(rng)
                    self.idx.add(doc_id, text)
                    model[doc_id] = text
                elif r < 0.85:
                    doc_id = rng.choice(list(model))
                    text = make_text(rng)
                    self.idx.add(doc_id, text)  # update = replace
                    model[doc_id] = text
                else:
                    doc_id = rng.choice(list(model))
                    self.idx.delete(doc_id)
                    del model[doc_id]
                self.write_counts[w] += 1
        except BaseException as e:  # a dying writer must be visible
            self._errors.append(e)
            self.checker.report(f"writer {w} crashed: {type(e).__name__}: {e}")

    def _reader(self, r: int) -> None:
        rng = random.Random(self.seed * 7919 + r)
        last_version = 0
        i = 0
        while not self.stop_event.is_set():
            i += 1
            q = make_query(rng)
            if i % self.check_every == 0:
                full = i % self.full_check_every == 0
                with self.idx.read() as view:
                    last_version = self.checker.check_view(
                        view, last_version, rng, full=full, query=q)
                if self.stop_on_violation and self.checker.count:
                    self.stop_event.set()
            else:
                try:
                    self.idx.search(q)
                except Exception as e:
                    self.checker.report(f"search crashed: {type(e).__name__}: {e}")
            self.search_counts[r] += 1

    # ---- control ----------------------------------------------------------
    def start(self) -> None:
        for w in range(self.n_writers):
            self._threads.append(threading.Thread(target=self._writer, args=(w,),
                                                  name=f"writer-{w}", daemon=True))
        for r in range(self.n_readers):
            self._threads.append(threading.Thread(target=self._reader, args=(r,),
                                                  name=f"reader-{r}", daemon=True))
        self._t0 = time.perf_counter()
        for t in self._threads:
            t.start()

    def stop(self) -> LoadResult:
        self.stop_event.set()
        for t in self._threads:
            t.join()
        elapsed = time.perf_counter() - self._t0
        expected: dict[int, str] = {}
        for m in self.models:
            expected.update(m)
        with self.idx.read() as view:
            self.checker.check_final(view, expected)
            final_version, final_docs = view.version, len(view.docs)
        return LoadResult(self.idx.name, elapsed, sum(self.search_counts),
                          sum(self.write_counts), final_version, final_docs,
                          self.checker, expected)

    def run(self, seconds: float) -> LoadResult:
        self.start()
        self.stop_event.wait(seconds)
        return self.stop()

    def snapshot_counts(self) -> tuple[int, int]:
        return sum(self.search_counts), sum(self.write_counts)
