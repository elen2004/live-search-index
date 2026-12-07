"""The live search index, in three synchronization modes.

    CowIndex          copy-on-write snapshots (the real design)
    GlobalLockIndex   one mutex around everything (benchmark baseline)
    NaiveIndex        no synchronization at all (must be caught by the checker)

All three expose the same API:

    idx.add(doc_id, text)      insert or replace a document
    idx.delete(doc_id)         remove a document (no-op if absent)
    idx.search(query) -> list  ids of documents containing ALL query words
    idx.read()                 context manager yielding a consistent View
                               (for multi-step reads such as the checker's)

A View has: .version (int), .docs (Mapping[id -> frozenset of terms]),
.postings (Mapping[term -> set of ids]).
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass
from types import MappingProxyType
from typing import AbstractSet, Callable, Iterator, Mapping, Optional

from .text import END, START, index_terms, tokenize

EMPTY: frozenset[int] = frozenset()


# --------------------------------------------------------------------------
# Search over a view (shared by all modes)
# --------------------------------------------------------------------------

def search_view(view: "View", query: str) -> list[int]:
    """AND-query: ids whose terms include every word of `query`, sorted."""
    words = tokenize(query)
    if not words:
        return []
    lists = sorted((view.postings.get(w, EMPTY) for w in words), key=len)
    result = set(lists[0])
    for other in lists[1:]:
        result &= other
        if not result:
            break
    return sorted(result)


@dataclass(frozen=True, eq=False)  # identity equality: snapshots are compared by object
class View:
    version: int
    docs: Mapping[int, frozenset[str]]
    postings: Mapping[str, AbstractSet[int]]


# --------------------------------------------------------------------------
# Copy-on-write
# --------------------------------------------------------------------------

class CowIndex:
    """Readers take no lock; one writer at a time builds a new snapshot.

    Shared data and protection:
      * self._current : reference to the published immutable Snapshot.
        Read by readers without a lock (a reference read is atomic);
        replaced only by a writer holding self._wlock.
      * Snapshot contents : never mutated after publication
        (frozensets inside read-only mapping proxies).
      * self._wlock : serializes writers. It is the ONLY lock, so no
        lock-ordering cycle (deadlock) is possible.
    """

    name = "cow"

    def __init__(self) -> None:
        self._wlock = threading.Lock()
        self._current = View(0, MappingProxyType({}), MappingProxyType({}))
        self._fault_hook: Optional[Callable[[], None]] = None  # tests only
        self._track = None  # optional weakref.WeakSet of published snapshots (memory check)

    # ---- reads (lock-free) -------------------------------------------
    @contextmanager
    def read(self) -> Iterator[View]:
        yield self._current  # one atomic reference read = one consistent snapshot

    def search(self, query: str) -> list[int]:
        return search_view(self._current, query)

    @property
    def version(self) -> int:
        return self._current.version

    # ---- writes ------------------------------------------------------
    def add(self, doc_id: int, text: str) -> None:
        self.write_batch([("add", doc_id, text)])

    def delete(self, doc_id: int) -> None:
        self.write_batch([("delete", doc_id, "")])

    def write_batch(self, ops: list[tuple[str, int, str]]) -> None:
        """Apply several writes and publish them as ONE new snapshot."""
        with self._wlock:
            old = self._current
            # Shallow copies: unchanged posting sets are shared with `old`
            # (structural sharing); only touched terms get new frozensets.
            docs = dict(old.docs)
            postings = dict(old.postings)
            # Posting sets touched by this batch are copied ONCE into private
            # mutable sets, changed, and frozen again just before publishing.
            touched: dict[str, set[int]] = {}

            def private(term: str) -> set[int]:
                s = touched.get(term)
                if s is None:
                    s = touched[term] = set(postings.get(term, EMPTY))
                return s

            for op, doc_id, text in ops:
                new_terms = index_terms(text) if op == "add" else EMPTY
                old_terms = docs.get(doc_id, EMPTY)
                for t in old_terms - new_terms:
                    private(t).discard(doc_id)
                if self._fault_hook:
                    self._fault_hook()  # simulate a thread dying mid-build
                for t in new_terms - old_terms:
                    private(t).add(doc_id)
                if op == "add":
                    docs[doc_id] = new_terms
                else:
                    docs.pop(doc_id, None)
            for t, s in touched.items():
                if s:
                    postings[t] = frozenset(s)
                else:
                    postings.pop(t, None)
            # Linearization point: a single reference assignment.
            new = View(old.version + 1, MappingProxyType(docs), MappingProxyType(postings))
            if self._track is not None:
                self._track.add(new)
            self._current = new


# --------------------------------------------------------------------------
# Single global lock (baseline for the benchmark)
# --------------------------------------------------------------------------

class GlobalLockIndex:
    """Everything (reads and writes) under one mutex. Correct but serial.

    Note: a writer that dies mid-update leaves a half-applied change behind
    (the lock is released by `with`, but the data was mutated in place).
    CowIndex does not have this problem.
    """

    name = "global"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._docs: dict[int, frozenset[str]] = {}
        self._postings: dict[str, set[int]] = {}
        self._version = 0
        self._fault_hook: Optional[Callable[[], None]] = None

    @contextmanager
    def read(self) -> Iterator[View]:
        with self._lock:
            yield View(self._version, self._docs, self._postings)

    def search(self, query: str) -> list[int]:
        with self.read() as v:
            return search_view(v, query)

    @property
    def version(self) -> int:
        return self._version

    def add(self, doc_id: int, text: str) -> None:
        terms = index_terms(text)
        with self._lock:
            self._apply(doc_id, terms)
            self._docs[doc_id] = terms
            self._version += 1

    def delete(self, doc_id: int) -> None:
        with self._lock:
            self._apply(doc_id, EMPTY)
            self._docs.pop(doc_id, None)
            self._version += 1

    def write_batch(self, ops: list[tuple[str, int, str]]) -> None:
        for op, doc_id, text in ops:
            self.add(doc_id, text) if op == "add" else self.delete(doc_id)

    def _apply(self, doc_id: int, new_terms: frozenset[str]) -> None:
        old_terms = self._docs.get(doc_id, EMPTY)
        for t in old_terms - new_terms:
            s = self._postings[t]
            s.discard(doc_id)
            if not s:
                del self._postings[t]
        if self._fault_hook:
            self._fault_hook()
        for t in new_terms - old_terms:
            self._postings.setdefault(t, set()).add(doc_id)


# --------------------------------------------------------------------------
# Naive mode: NO synchronization. This is the bug the checker must catch.
# --------------------------------------------------------------------------

class NaiveIndex:
    """Mutates shared dicts in place with no lock, readers read live data.

    Bugs this deliberately contains:
      1. Torn reads: a reader can see a document under #start but not #end.
      2. Lost updates: `postings[t] = postings.get(t) | {id}` is a
         read-modify-write; two writers on the same term overwrite each other.
      3. Readers iterating a dict while a writer resizes it can crash.
    """

    name = "naive"

    def __init__(self) -> None:
        self._docs: dict[int, frozenset[str]] = {}
        self._postings: dict[str, frozenset[int]] = {}
        self._version = 0
        self._fault_hook: Optional[Callable[[], None]] = None

    @contextmanager
    def read(self) -> Iterator[View]:
        yield View(self._version, self._docs, self._postings)  # live, not a snapshot!

    def search(self, query: str) -> list[int]:
        return search_view(View(self._version, self._docs, self._postings), query)

    @property
    def version(self) -> int:
        return self._version

    def add(self, doc_id: int, text: str) -> None:
        terms = index_terms(text)
        self._apply(doc_id, terms)
        self._docs[doc_id] = terms
        self._version += 1  # also a racy read-modify-write

    def delete(self, doc_id: int) -> None:
        self._apply(doc_id, EMPTY)
        self._docs.pop(doc_id, None)
        self._version += 1

    def write_batch(self, ops: list[tuple[str, int, str]]) -> None:
        for op, doc_id, text in ops:
            self.add(doc_id, text) if op == "add" else self.delete(doc_id)

    def _apply(self, doc_id: int, new_terms: frozenset[str]) -> None:
        old_terms = self._docs.get(doc_id, EMPTY)
        removed = old_terms - new_terms
        added = new_terms - old_terms
        # #start first, #end last, so the tear between them is visible.
        for t in _ordered(removed, START, END):
            remaining = self._postings.get(t, EMPTY) - {doc_id}
            if remaining:
                self._postings[t] = remaining
            else:
                self._postings.pop(t, None)
        if self._fault_hook:
            self._fault_hook()
        for t in _ordered(added, START, END):
            self._postings[t] = self._postings.get(t, EMPTY) | {doc_id}


def _ordered(terms: AbstractSet[str], first: str, last: str) -> list[str]:
    middle = sorted(t for t in terms if t not in (first, last))
    return ([first] if first in terms else []) + middle + ([last] if last in terms else [])


MODES = {"cow": CowIndex, "global": GlobalLockIndex, "naive": NaiveIndex}


def make_index(mode: str):
    try:
        return MODES[mode]()
    except KeyError:
        raise ValueError(f"unknown mode {mode!r}; choose from {sorted(MODES)}") from None
