"""Concurrent tests: the invariant checker under load.

`sys.setswitchinterval` is lowered so the interpreter switches threads
constantly; this is how we make races show up quickly in Python, which has no
built-in race detector. On a free-threaded build (3.13t / 3.14t) threads run
truly in parallel and races appear even faster.
"""

import sys
import threading

import pytest

from lsi import make_index
from lsi.load import Load


@pytest.fixture(autouse=True)
def fast_switching():
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    yield
    sys.setswitchinterval(old)


@pytest.mark.parametrize("mode", ["cow", "global"])
def test_invariants_hold_under_load(mode):
    load = Load(make_index(mode), readers=6, writers=3, full_check_every=50)
    res = load.run(seconds=3)
    assert res.searches > 100 and res.writes > 100, "load too small to mean anything"
    assert res.ok, f"{res.checker.count} violations: {res.checker.violations[:5]}"


def test_checker_catches_naive_mode():
    """The checker must detect the unsynchronized version within seconds."""
    load = Load(make_index("naive"), readers=6, writers=3, stop_on_violation=True)
    res = load.run(seconds=10)
    assert not res.ok, "checker failed to catch naive mode"


def test_writer_dying_mid_update_leaves_cow_consistent():
    """'What happens if a thread dies at this line?' -> nothing is published."""
    idx = make_index("cow")
    idx.add(1, "alpha beta")
    before = idx.version

    def boom():
        raise RuntimeError("writer killed mid-build")

    idx._fault_hook = boom
    with pytest.raises(RuntimeError):
        idx.add(1, "gamma delta")
    idx._fault_hook = None

    assert idx.version == before                     # nothing published
    assert idx.search("alpha beta") == [1]           # old content intact
    assert idx.search("gamma") == []
    # and the writer lock was released, so other writers can continue:
    t = threading.Thread(target=idx.add, args=(2, "gamma"))
    t.start(); t.join(timeout=2)
    assert not t.is_alive(), "writer lock leaked -> deadlock"
    assert idx.search("gamma") == [2]


def test_writer_dying_mid_update_corrupts_global_lock_version():
    """Contrast: in-place mutation leaves a half-applied update behind."""
    from lsi.checker import consistency_errors
    idx = make_index("global")
    idx.add(1, "alpha beta")

    def boom():
        raise RuntimeError("writer killed mid-update")

    idx._fault_hook = boom
    with pytest.raises(RuntimeError):
        idx.add(1, "gamma delta")
    with idx.read() as v:
        assert consistency_errors(v.docs, v.postings) != []
