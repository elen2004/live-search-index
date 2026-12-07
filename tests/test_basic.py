"""Single-threaded behaviour: every mode must give the same answers."""

import pytest

from lsi import make_index, tokenize
from lsi.checker import consistency_errors

MODES = ["cow", "global", "naive"]


@pytest.mark.parametrize("mode", MODES)
def test_add_search_update_delete(mode):
    idx = make_index(mode)
    idx.add(1, "The quick brown fox")
    idx.add(2, "the lazy dog")
    idx.add(3, "Quick dog!")

    assert idx.search("quick") == [1, 3]
    assert idx.search("dog quick") == [3]
    assert idx.search("cat") == []
    assert idx.search("") == []

    idx.add(1, "a slow fox")          # update replaces old text
    assert idx.search("quick") == [3]
    assert idx.search("slow fox") == [1]

    idx.delete(3)
    idx.delete(99)                    # deleting a missing id is a no-op
    assert idx.search("dog") == [2]

    with idx.read() as v:
        assert sorted(v.docs) == [1, 2]
        assert consistency_errors(v.docs, v.postings) == []


@pytest.mark.parametrize("mode", MODES)
def test_version_increases(mode):
    idx = make_index(mode)
    v0 = idx.version
    idx.add(1, "x")
    idx.delete(1)
    assert idx.version == v0 + 2


def test_tokenize():
    assert tokenize("Hello, hello WORLD 42!") == {"hello", "world", "42"}
    assert tokenize("#start") == {"start"}   # markers can't be produced by users


def test_cow_batch_is_one_version():
    idx = make_index("cow")
    idx.write_batch([("add", 1, "a"), ("add", 2, "b"), ("delete", 1, "")])
    assert idx.version == 1
    assert idx.search("b") == [2]
    assert idx.search("a") == []


def test_cow_old_snapshot_is_unchanged():
    """A reader holding a snapshot is not affected by later writes."""
    idx = make_index("cow")
    idx.add(1, "apple")
    with idx.read() as old:
        idx.add(2, "apple")
        idx.delete(1)
        assert sorted(old.docs) == [1]
        assert set(old.postings["apple"]) == {1}
    assert idx.search("apple") == [2]


def test_cow_snapshot_is_read_only():
    idx = make_index("cow")
    idx.add(1, "x")
    with idx.read() as v:
        with pytest.raises(TypeError):
            v.docs[2] = frozenset()        # MappingProxyType refuses writes
        with pytest.raises(AttributeError):
            v.postings["x"].add(5)         # frozenset has no add()
