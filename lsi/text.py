"""Tokenizer and reserved marker terms.

Every indexed document gets two extra terms, START and END. They let the
checker test atomic visibility cheaply: in any consistent view of the index,
postings[START] == postings[END] == set of all document ids. A reader that
sees a document under START but not under END has seen a half-written update.

The tokenizer only produces [a-z0-9]+, so the markers (which contain '#')
can never collide with real words.
"""

from __future__ import annotations

import re

START = "#start"
END = "#end"

_WORD = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> frozenset[str]:
    """Lower-case words of `text`, deduplicated."""
    return frozenset(_WORD.findall(text.lower()))


def index_terms(text: str) -> frozenset[str]:
    """Terms stored for a document: its words plus the two markers."""
    return tokenize(text) | {START, END}
