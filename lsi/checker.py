"""Invariant checker.

Invariants (numbered as in DESIGN.md):

  I1  Atomic visibility: in every view, postings[#start] == postings[#end]
      == set(docs). A document is fully visible or not visible at all.
  I2  Index consistency: term t in docs[d]  <=>  d in postings[t].
  I3  Search correctness: search(q) equals a brute-force scan of the same view.
  I4  Monotonic versions: one reader never sees the version go backwards.
  I5  No lost updates: after the load stops, the index holds exactly the
      documents the writers believe they wrote (each writer owns its ids).

A reader that crashes while reading (e.g. "dictionary changed size during
iteration") is also recorded as a violation.
"""

from __future__ import annotations

import random
import threading
from typing import Mapping

from .index import EMPTY, View, search_view
from .text import END, START, index_terms, tokenize


class Checker:
    def __init__(self, max_kept: int = 50) -> None:
        self._lock = threading.Lock()
        self.violations: list[str] = []
        self.count = 0
        self.by_kind: dict[str, int] = {}
        self.first_of_kind: dict[str, str] = {}
        self._max_kept = max_kept

    def report(self, msg: str) -> None:
        with self._lock:
            self.count += 1
            kind = msg.split()[0] if msg[:1] == "I" else "crash"
            self.by_kind[kind] = self.by_kind.get(kind, 0) + 1
            self.first_of_kind.setdefault(kind, msg)
            if len(self.violations) < self._max_kept:
                self.violations.append(msg)

    # ---- per-read checks (run by reader threads during the load) ---------
    def check_view(self, view: View, last_version: int, rng: random.Random,
                   full: bool = False, query: str | None = None) -> int:
        """Check one view. Returns the view's version (for I4)."""
        try:
            version = view.version
            if version < last_version:
                self.report(f"I4 version went backwards: {last_version} -> {version}")

            starts = set(view.postings.get(START, EMPTY))
            ends = set(view.postings.get(END, EMPTY))
            ids = set(view.docs.keys())
            if not (starts == ends == ids):
                self.report(
                    f"I1 torn view at v{version}: |docs|={len(ids)} "
                    f"|#start|={len(starts)} |#end|={len(ends)} "
                    f"(e.g. {sorted(starts ^ ends)[:3] or sorted(ids ^ starts)[:3]})")

            if query is not None:
                got = search_view(view, query)
                words = tokenize(query)
                want = sorted(d for d, ts in list(view.docs.items()) if words <= ts)
                if got != want:
                    self.report(f"I3 search {query!r} at v{version}: "
                                f"{len(got)} results, brute force {len(want)}")

            if full:
                for msg in consistency_errors(view.docs, view.postings, limit=3):
                    self.report(f"I2 at v{version}: {msg}")
            return version
        except Exception as e:  # a crashing reader is a bug too
            self.report(f"reader crashed: {type(e).__name__}: {e}")
            return last_version

    # ---- final check (after all threads stopped) -------------------------
    def check_final(self, view: View, expected_texts: Mapping[int, str]) -> None:
        for msg in consistency_errors(view.docs, view.postings, limit=5):
            self.report(f"I2 final: {msg}")
        expected = {d: index_terms(t) for d, t in expected_texts.items()}
        actual = dict(view.docs)
        missing = expected.keys() - actual.keys()
        extra = actual.keys() - expected.keys()
        wrong = [d for d in expected.keys() & actual.keys() if expected[d] != actual[d]]
        if missing or extra or wrong:
            self.report(f"I5 final state differs from writers' models: "
                        f"{len(missing)} missing, {len(extra)} extra, {len(wrong)} wrong")
        for term in (START, END):
            got = set(view.postings.get(term, EMPTY))
            if got != set(expected):
                self.report(f"I5 lost updates on {term}: has {len(got)} ids, "
                            f"expected {len(expected)}")


def consistency_errors(docs, postings, limit: int = 3) -> list[str]:
    errs: list[str] = []
    docs = dict(docs)
    postings = dict(postings)
    for d, terms in docs.items():
        for t in terms:
            if d not in postings.get(t, EMPTY):
                errs.append(f"doc {d} has term {t!r} but is missing from its postings")
                if len(errs) >= limit:
                    return errs
    for t, ids in postings.items():
        if not ids:
            errs.append(f"empty postings list kept for {t!r}")
        for d in ids:
            if t not in docs.get(d, EMPTY):
                errs.append(f"postings[{t!r}] lists doc {d} which lacks that term")
                if len(errs) >= limit:
                    return errs
    return errs
